"""Scoped TrueNAS 25.10 JSON-RPC 2.0 integration."""
import asyncio
import base64
import hashlib
import ipaddress
from pathlib import Path
import httpx
from contextlib import asynccontextmanager
import json
import math
import re
import time
import os
import ssl
import secrets
from urllib.parse import urlsplit, urlunsplit

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException
from websockets.protocol import State


class _NoRedirectConnect(connect):
    """Never send the API key to a redirected WebSocket endpoint."""
    def process_redirect(self, exc):
        return exc


def _endpoint():
    url = os.getenv("TRUENAS_URL", "").strip()
    key = os.getenv("TRUENAS_API_KEY", "")
    if not url or not key:
        raise RuntimeError("TrueNAS is not configured.")
    try:
        parsed = urlsplit(url)
        valid = (
            parsed.scheme in ("https", "wss")
            and parsed.hostname
            and parsed.username is None
            and parsed.password is None
            and parsed.path in ("", "/", "/api/current")
            and not parsed.query and not parsed.fragment
        )
        _ = parsed.port
    except ValueError:
        valid = False
    if not valid:
        raise RuntimeError("TRUENAS_URL must be an HTTPS origin or WSS /api/current.")
    if os.getenv("TRUENAS_VERIFY_SSL", "true").lower() not in {"true", "1", "yes", "on"}:
        raise RuntimeError("TrueNAS requires verified TLS; configure a trusted certificate.")
    username = os.getenv("TRUENAS_USERNAME", "homelab-mcp").strip()
    if not username:
        raise RuntimeError("TrueNAS service account username is missing.")
    return urlunsplit(("wss", parsed.netloc, "/api/current", "", "")), username, key


# No public tool accepts a method name, arbitrary filters, or raw RPC arguments.
_READ_METHODS = frozenset({
    "system.info", "alert.list", "disk.query", "pool.query",
    "pool.dataset.query", "pool.snapshot.query", "sharing.nfs.query",
    "sharing.smb.query", "app.query", "app.image.query", "core.get_jobs", "interface.query",
    "vm.query", "service.query",
    "disk.temperatures", "pool.scrub.query", "pool.snapshottask.query",
    "replication.query", "cloudsync.query", "cloud_backup.query",
    "rsynctask.query", "reporting.get_data", "pool.import_find",
    "update.status", "vm.status", "nfs.client_count",
    "cronjob.query", "filesystem.stat", "app.container_console_choices", "app.available",
    "filesystem.listdir", "filesystem.getacl", "app.used_ports", "app.gpu_choices", "app.upgrade_summary", "app.ip_choices", "network.configuration.config", "route.system_routes",
})


async def _exchange(ws, request_id, method, params):
    await ws.send(json.dumps({
        "jsonrpc": "2.0", "id": request_id, "method": method, "params": params,
    }))
    for _ in range(100):
        response = json.loads(await ws.recv())
        if not isinstance(response, dict):
            raise RuntimeError("Unexpected TrueNAS JSON-RPC response.")
        if response.get("id") != request_id:
            continue
        if "error" in response:
            # Never include server error payloads, request parameters or credentials.
            raise RuntimeError(f"TrueNAS {method} failed; check API role and version.")
        if "result" not in response:
            raise RuntimeError("TrueNAS response did not contain a result.")
        return response["result"]
    raise RuntimeError("TrueNAS response limit exceeded.")



# One persistent socket per credential class. Serialize exchanges on each
# socket; a shared login gate prevents bursts of reconnections across both.
# No automatic replay of any RPC, including writes with ambiguous outcomes.
class _AuthGate:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.next_login = 0.0
        self.blocked_until = 0.0

    async def login(self, credentials):
        async with self.lock:
            now = time.monotonic()
            if now < self.blocked_until:
                raise RuntimeError("TrueNAS authentication cooling down; inspect credentials and retry later.")
            if self.next_login > now:
                await asyncio.sleep(self.next_login - now)
            self.next_login = time.monotonic() + 4
            uri, username, key = credentials
            ws = await _NoRedirectConnect(
                uri, ssl=ssl.create_default_context(), proxy=None,
                open_timeout=8, close_timeout=2, max_size=8 * 1024 * 1024,
                ping_interval=20, ping_timeout=20)
            try:
                auth = await _exchange(ws, 1, "auth.login_ex", [{
                    "mechanism": "API_KEY_PLAIN", "username": username,
                    "api_key": key, "login_options": {"user_info": False},
                }])
                if not isinstance(auth, dict) or auth.get("response_type") != "SUCCESS":
                    raise RuntimeError("TrueNAS API key authentication failed.")
                return ws
            except BaseException:
                # Upstream documents a ten-minute lockout; respect it even
                # when a sanitized auth failure cannot identify the cause.
                self.blocked_until = time.monotonic() + 600
                await ws.close()
                raise


class _Session:
    def __init__(self, gate):
        self.gate = gate
        self.lock = asyncio.Lock()
        self.ws = None
        self.credentials = None
        self.opened = 0.0
        self.request_id = 1

    async def close(self):
        ws, self.ws = self.ws, None
        self.credentials = None
        if ws is not None:
            await ws.close()

    async def call(self, method, params):
        self.request_id += 1
        return await _exchange(self.ws, self.request_id, method, params)

    @asynccontextmanager
    async def use(self, credentials):
        async with self.lock:
            try:
                if (self.ws is None or self.ws.state is not State.OPEN or
                        credentials != self.credentials or time.monotonic() - self.opened >= 3600):
                    await self.close()
                    self.ws = await self.gate.login(credentials)
                    self.credentials = credentials
                    self.opened = time.monotonic()
                    self.request_id = 1
                yield self
            except BaseException:
                # Cancellation, transport failure, malformed response or RPC
                # error: discard the socket rather than consume stale replies.
                await self.close()
                raise


_AUTH_GATE = _AuthGate()
_READ_SESSION = _Session(_AUTH_GATE)
_ADMIN_SESSION = _Session(_AUTH_GATE)


async def _read(method, params=None):
    if method not in _READ_METHODS:
        raise ValueError("TrueNAS RPC method is not allowed.")
    credentials = _endpoint()
    try:
        async with asyncio.timeout(30):
            async with _READ_SESSION.use(credentials) as session:
                result = await session.call(method, params or [])
                # Discovery starts a read-only scan job, not an import. Poll only
                # the job we just initiated, on the same authenticated session.
                if method == "pool.import_find":
                    if type(result) is not int or result < 1:
                        raise RuntimeError("Unexpected pool discovery job ID.")
                    for _ in range(21):
                        jobs = await session.call("core.get_jobs",
                            [[["id", "=", result]], {"limit": 1}])
                        if isinstance(jobs, list) and jobs:
                            job = jobs[0]
                            if not isinstance(job, dict) or job.get("id") != result:
                                raise RuntimeError("Unexpected pool discovery job.")
                            if job.get("state") == "SUCCESS":
                                return job.get("result")
                            if job.get("state") in ("FAILED", "ABORTED"):
                                raise RuntimeError("TrueNAS pool discovery did not complete successfully.")
                        await asyncio.sleep(1)
                    raise RuntimeError("TrueNAS pool discovery still pending; use the UI for longer scans.")
                return result
    except (TimeoutError, OSError, WebSocketException, ValueError):
        raise RuntimeError(
            "TrueNAS connection or response failed; check internal DNS, TLS, WebSockets and API availability."
        ) from None



# Stage 3: dedicated credentials, exact server-configured targets, no generic
# tool accepting RPC names or payloads. No destructive storage methods.
_WRITE_METHODS = frozenset({"pool.dataset.create", "pool.snapshot.create",
                            "app.start", "app.stop"})
_PROTECTED_APPS = frozenset({"homelab-mcp", "homelab-pctx", "tailscale", "semaphore",
                            "nginx", "nginx-proxy-manager", "authentik",
                            "portainer", "secure-mcp-tunnel", "mcp-tunnel"})


def _write_credentials():
    if os.getenv("TRUENAS_ADMIN_ENABLED") != "true":
        raise ValueError("TrueNAS administration is disabled.")
    uri, _, read_key = _endpoint()
    username = os.getenv("TRUENAS_ADMIN_USERNAME", "").strip()
    key = os.getenv("TRUENAS_ADMIN_API_KEY", "")
    if not username or not key or key == read_key:
        raise ValueError("Separate TrueNAS administration credentials required.")
    return uri, username, key


def _allowed_target(variable, target, confirmation):
    _write_credentials()
    allowed = {x.strip() for x in os.getenv(variable, "").split(",") if x.strip()}
    if target not in allowed:
        raise ValueError("Target is not explicitly enabled in backend configuration.")
    if confirmation != target:
        raise ValueError("Exact target confirmation required.")


def _dataset_name(name):
    if not isinstance(name, str) or len(name) > 240 or not re.fullmatch(
            r"[A-Za-z0-9_.:-]+(?:/[A-Za-z0-9_.:-]+)*", name):
        raise ValueError("Invalid dataset identifier.")
    if any(p in (".", "..") or p.startswith(".") for p in name.split("/")):
        raise ValueError("Invalid dataset identifier.")
    return name


async def _exact_dataset(name, required=True):
    rows = await _read("pool.dataset.query", [[["id", "=", name]],
        {"limit": 2, "extra": {"flat": True, "retrieve_user_props": False}}])
    if not isinstance(rows, list) or len(rows) > 1:
        raise RuntimeError("Unexpected dataset inventory response.")
    if not rows:
        if required:
            raise ValueError("Required dataset does not exist.")
        return None
    row = rows[0]
    if (not isinstance(row, dict) or row.get("id") != name or
            row.get("type") != "FILESYSTEM" or row.get("locked") is True or
            row.get("mountpoint") != "/mnt/" + name):
        raise ValueError("Dataset is not an accessible standard filesystem.")
    return row


async def _admin_rpc(method, params):
    if method not in _WRITE_METHODS:
        raise ValueError("TrueNAS write method is not allowed.")
    return await _admin_exchange(method, params)


async def _admin_exchange(method, params):
    credentials = _write_credentials()
    try:
        async with asyncio.timeout(35):
            async with _ADMIN_SESSION.use(credentials) as session:
                result = await session.call(method, params)
                if method not in ("app.start", "app.stop", "app.create"):
                    return result
                if type(result) is not int or result < 1:
                    raise RuntimeError("Unexpected application job identifier; verify state before retry.")
                for _ in range(17):
                    rows = await session.call("core.get_jobs",
                        [[["id", "=", result]], {"limit": 1}])
                    if isinstance(rows, list) and len(rows) == 1:
                        job = rows[0]
                        if not isinstance(job, dict) or job.get("id") != result or job.get("method") != method:
                            raise RuntimeError("Unexpected application job metadata.")
                        state = job.get("state")
                        if state in ("SUCCESS", "FAILED", "ABORTED"):
                            return {"job_id": result, "state": state}
                    await asyncio.sleep(1)
                return {"job_id": result, "state": "PENDING_OR_UNKNOWN"}
    except (TimeoutError, OSError, WebSocketException, ValueError):
        raise RuntimeError("Administration request outcome unknown; inspect live state before retry.") from None


async def _create_dataset(name, confirmation):
    name = _dataset_name(name)
    if "/" not in name:
        raise ValueError("Pool creation is not supported.")
    _allowed_target("TRUENAS_ADMIN_DATASETS", name, confirmation)
    existing = await _exact_dataset(name, required=False)
    if existing:
        return {"dataset": name, "state": "ALREADY_EXISTS", "changed": False}
    await _exact_dataset(name.rsplit("/", 1)[0])
    result = await _admin_rpc("pool.dataset.create", [{"name": name,
        "type": "FILESYSTEM", "create_ancestors": False}])
    if not isinstance(result, dict) or result.get("id") != name:
        raise RuntimeError("Unexpected create response; inspect inventory before retry.")
    await _exact_dataset(name)
    return {"dataset": name, "state": "CREATED", "changed": True}


async def _create_snapshot(dataset, name, confirmation):
    dataset = _dataset_name(dataset)
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}", name):
        raise ValueError("Invalid snapshot name.")
    if confirmation != dataset + "@" + name:
        raise ValueError("Exact snapshot confirmation required.")
    _allowed_target("TRUENAS_ADMIN_SNAPSHOT_DATASETS", dataset, dataset)
    await _exact_dataset(dataset)
    ident = dataset + "@" + name
    async def exists():
        rows = await _read("pool.snapshot.query", [[["id", "=", ident]], {"limit": 2}])
        if not isinstance(rows, list) or len(rows) > 1:
            raise RuntimeError("Unexpected snapshot inventory response.")
        if rows and (not isinstance(rows[0], dict) or rows[0].get("id") != ident):
            raise RuntimeError("Unexpected snapshot identifier.")
        return bool(rows)
    if await exists():
        return {"snapshot": ident, "state": "ALREADY_EXISTS", "changed": False}
    result = await _admin_rpc("pool.snapshot.create", [{"dataset": dataset,
        "name": name, "recursive": False}])
    if not isinstance(result, dict) or result.get("id") != ident or not await exists():
        raise RuntimeError("Snapshot creation unverified; inspect inventory before retry.")
    return {"snapshot": ident, "state": "CREATED", "changed": True}


async def _app_state(name):
    rows = await _read("app.query", [[["id", "=", name]], {"limit": 2,
        "extra": {"retrieve_config": False, "include_app_schema": False}}])
    if (not isinstance(rows, list) or len(rows) != 1 or
            not isinstance(rows[0], dict) or rows[0].get("id") != name):
        raise ValueError("Application not found in live inventory.")
    return rows[0].get("state")


async def _set_app_state(name, action, confirmation):
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name):
        raise ValueError("Invalid application name.")
    if name in _PROTECTED_APPS or any(word in name for word in ("mcp", "tunnel", "tailscale")):
        raise ValueError("Management and connectivity applications are protected.")
    if action not in ("start", "stop") or confirmation != action + ":" + name:
        raise ValueError("Exact action and application confirmation required.")
    _allowed_target("TRUENAS_ADMIN_APPS", name, name)
    expected = "RUNNING" if action == "start" else "STOPPED"
    before = await _app_state(name)
    if before == expected:
        return {"app": name, "state": before, "changed": False}
    if before not in ("RUNNING", "STOPPED"):
        raise ValueError("Application is not in a stable state; inspect before changing.")
    job = await _admin_rpc("app." + action, [name])
    after = await _app_state(name)
    return {"app": name, "job": job, "state": after,
            "verified": job.get("state") == "SUCCESS" and after == expected,
            "coverage": "Job and reported app state only; not endpoint health."}



# Stage 4 native filesystem metadata, disabled until explicit dataset scope.
# No file contents, arbitrary absolute paths, recursion or mount crossing.
async def _diagnostic_directory(dataset, relative_dir, *, max_depth=4):
    dataset = _dataset_name(dataset)
    permitted = {x.strip() for x in os.getenv("TRUENAS_DIAGNOSTIC_DATASETS", "").split(",") if x.strip()}
    if dataset not in permitted:
        raise ValueError("Dataset not enabled for directory and ACL inspection.")
    if not isinstance(relative_dir, str) or len(relative_dir) > 240:
        raise ValueError("Invalid relative directory.")
    parts = relative_dir.split("/") if relative_dir else []
    if len(parts) > max_depth or any(not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_. -]{0,79}", p)
                             or p in (".", "..") for p in parts):
        raise ValueError("Invalid relative directory.")
    await _dataset_root_stat(dataset)
    path = "/mnt/" + dataset
    for part in parts:
        path += "/" + part
        row = await _read("filesystem.stat", [path])
        if (not isinstance(row, dict) or row.get("realpath") != path or
                row.get("type") != "DIRECTORY" or row.get("is_mountpoint") is not False):
            raise ValueError("Child directory not verified or crosses a mountpoint.")
    return path


async def _directory_entries(dataset, relative_dir="", limit=50, offset=0):
    path = await _diagnostic_directory(dataset, relative_dir)
    count = _limit(limit)
    offset = max(0, min(int(offset), 10000))
    fields = ("name", "type", "size", "uid", "gid", "mode", "acl")
    rows = await _read("filesystem.listdir", [path, [], {"limit": count,
        "offset": offset, "order_by": ["name"], "select": list(fields)}])
    return {"dataset": dataset, "relative_dir": relative_dir,
            **_rows(rows, fields, count, offset),
            "coverage": "One directory, selected metadata; sizes are not recursive usage."}


_ACL_PERMS = ("BASIC", "READ", "WRITE", "EXECUTE", "READ_DATA", "WRITE_DATA",
              "APPEND_DATA", "READ_NAMED_ATTRS", "WRITE_NAMED_ATTRS",
              "DELETE_CHILD", "READ_ATTRIBUTES", "WRITE_ATTRIBUTES", "DELETE",
              "READ_ACL", "WRITE_ACL", "WRITE_OWNER", "SYNCHRONIZE")
_ACL_FLAGS = ("BASIC", "FILE_INHERIT", "DIRECTORY_INHERIT",
              "NO_PROPAGATE_INHERIT", "INHERIT_ONLY", "INHERITED")


async def _directory_acl(dataset, relative_dir="", *, max_depth=4):
    path = await _diagnostic_directory(dataset, relative_dir, max_depth=max_depth)
    row = await _read("filesystem.getacl", [path, True, False])
    if (not isinstance(row, dict) or row.get("path") != path or
            not isinstance(row.get("acl"), list)):
        raise RuntimeError("Unexpected ACL response.")
    entries = []
    for ace in row["acl"][:200]:
        out = _fields(ace, ("tag", "type", "id", "default"))
        for field, keys in (("perms", _ACL_PERMS), ("flags", _ACL_FLAGS)):
            if isinstance(ace.get(field), dict):
                out[field] = _fields(ace[field], keys)
        entries.append(out)
    return {"dataset": dataset, "relative_dir": relative_dir,
        **_fields(row, ("uid", "gid", "acltype")), "entries": entries,
        "truncated": len(row["acl"]) > 200,
        "coverage": "Reported directory ACL only; not effective access or recursive ACL audit."}



# Initial Git-backed deployment: one immutable, CI-reviewed source and one
# fixed app. Adding a revision or application requires reviewing MCP source.
_SEMAPHORE_REV = "f6bb37ba1eda27d2fa700bfabcd4ddc52e61f32a"
_SEMAPHORE_BLOB = "ed1c7643432311c32f0ae34abe9002f722f23df2"
_SEMAPHORE_ROOT = "USB_Storage_Space/appdata/semaphore"
_SEMAPHORE_LOCK = asyncio.Lock()
_SEMAPHORE_IMAGES = {"semaphore": "semaphoreui/semaphore:v2.20.23",
                     "postgres": "postgres:16.16-trixie"}
_SEMAPHORE_JOB = None
_SEMAPHORE_ATTEMPT = Path('/data/semaphore-create-attempt.json')


def _semaphore_secrets():
    # Restricted alphabets prevent YAML/Compose interpolation, shell and
    # newline injection. These are private runtime settings, never tool args.
    db = os.getenv("TRUENAS_SEMAPHORE_DB_SECRET", "")
    admin = os.getenv("TRUENAS_SEMAPHORE_ADMIN_SECRET", "")
    encryption = os.getenv("TRUENAS_SEMAPHORE_ENCRYPTION_SECRET", "")
    bind = os.getenv("TRUENAS_SEMAPHORE_BIND_ADDRESS", "")
    if (not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", db) or
            not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", admin) or db == admin):
        raise ValueError("Set distinct private database and admin secrets (32–128 URL-safe characters).")
    try:
        if not re.fullmatch(r"[A-Za-z0-9+/]{43}=", encryption):
            raise ValueError()
        if len(base64.b64decode(encryption, validate=True)) != 32:
            raise ValueError()
        ip = ipaddress.IPv4Address(bind)
        if not any(ip in ipaddress.IPv4Network(net) for net in
                   ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
            raise ValueError()
    except ValueError:
        raise ValueError("Set a private 32-byte base64 encryption key and RFC1918 IPv4 bind address.") from None
    return db, admin, encryption, str(ip)


async def _pinned_compose(revision, blob, path):
    # Internal call sites only: never expose these inputs through MCP.
    if (not re.fullmatch(r"[0-9a-f]{40}", revision) or
            not re.fullmatch(r"[0-9a-f]{40}", blob) or
            not re.fullmatch(r"stacks/[a-z0-9-]+/docker-compose\.yml", path)):
        raise ValueError("Expected a reviewed immutable Compose source.")
    source = "https://raw.githubusercontent.com/BrentClothier/Playbooks/" + revision + "/" + path
    data = bytearray()
    try:
        async with asyncio.timeout(15):
            async with httpx.AsyncClient(follow_redirects=False, trust_env=False,
                                         timeout=10) as client:
                async with client.stream("GET", source) as resp:
                    if resp.status_code != 200:
                        raise RuntimeError("Pinned Compose download failed.")
                    async for chunk in resp.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > 65536:
                            raise RuntimeError("Pinned Compose exceeds size limit.")
    except (TimeoutError, httpx.HTTPError):
        raise RuntimeError("Pinned Compose download unavailable.") from None
    # Verify the Git blob identity in addition to pinning the immutable commit.
    digest = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
    if digest != blob:
        raise RuntimeError("Pinned Compose content does not match approved Git blob.")
    return data.decode("utf-8")


async def _semaphore_template():
    return await _pinned_compose(_SEMAPHORE_REV, _SEMAPHORE_BLOB,
                                 "stacks/semaphore-truenas/docker-compose.yml")


def _render_semaphore(template, values):
    db, admin, encryption, bind = values
    substitutions = (
        ("${SEMAPHORE_DB_PASSWORD:?Set private database password}", db, 2),
        ("${SEMAPHORE_ADMIN_PASSWORD:?Set private administrator password}", admin, 1),
        ("${SEMAPHORE_ACCESS_KEY_ENCRYPTION:?Set private base64 key}", encryption, 1),
        ("${SEMAPHORE_BIND_ADDRESS:?Set approved private host address}", bind, 1),
    )
    for token, value, count in substitutions:
        if template.count(token) != count:
            raise RuntimeError("Reviewed Compose placeholder mismatch.")
        # Bind placeholder already occurs inside a quoted port mapping.
        template = template.replace(token, value if value == bind else json.dumps(value))
    if "${" in template:
        raise RuntimeError("Unresolved Compose interpolation.")
    return template


async def _semaphore_app():
    rows = await _read("app.query", [[["id", "=", "semaphore"]],
        {"limit": 2, "extra": {"retrieve_config": False, "include_app_schema": False}}])
    if not isinstance(rows, list) or len(rows) > 1 or (rows and (
            not isinstance(rows[0], dict) or rows[0].get("id") != "semaphore")):
        raise RuntimeError("Unexpected Semaphore inventory response.")
    return rows[0] if rows else None


async def _semaphore_preflight(bind):
    if await _semaphore_app() is not None:
        raise ValueError("Semaphore already exists; create-only deployment will not replace it.")
    for child in ("config", "database"):
        dataset = _SEMAPHORE_ROOT + "/" + child
        await _dataset_root_stat(dataset)
        rows = await _read("filesystem.listdir", ["/mnt/" + dataset, [],
            {"limit": 1, "select": ["name"]}])
        if not isinstance(rows, list) or rows:
            raise ValueError("Initial deployment requires empty config and database datasets.")
    tasks = await _read("pool.snapshottask.query", [[["dataset", "=", "USB_Storage_Space/appdata"]],
                  {"limit": 20}])
    if not isinstance(tasks, list) or not any(isinstance(t, dict) and
            t.get("enabled") is True and t.get("recursive") is True for t in tasks):
        raise ValueError("Enabled recursive appdata snapshots required.")
    interfaces = await _read("interface.query", [])
    if not isinstance(interfaces, list) or not any(
            alias.get("address") == bind
            for row in interfaces if isinstance(row, dict)
            for alias in ((row.get("state") or {}).get("aliases") or [])
            if isinstance(alias, dict)):
        raise ValueError("Bind address is not present in live TrueNAS interface inventory.")



def _record_semaphore_attempt():
    # Persistent nonsecret fence across restarts. Owner must inspect the app,
    # jobs and datasets before manually clearing a failed/unknown attempt.
    try:
        with _SEMAPHORE_ATTEMPT.open("x", encoding="utf-8") as f:
            json.dump({"revision": _SEMAPHORE_REV}, f)
            f.flush()
            os.fsync(f.fileno())
    except FileExistsError:
        raise ValueError("Prior Semaphore create attempt recorded; inspect live state before any retry.") from None
    except OSError:
        raise RuntimeError("Cannot persist the Semaphore create safety record; no deployment attempted.") from None


async def _deploy_semaphore(confirmation):
    global _SEMAPHORE_JOB
    _write_credentials()
    if os.getenv("TRUENAS_SEMAPHORE_DEPLOY_ENABLED") != "true":
        raise ValueError("Git-backed Semaphore deployment is disabled.")
    if confirmation != "create:semaphore:" + _SEMAPHORE_REV:
        raise ValueError("Confirm exact create action, app and approved Git revision.")
    values = _semaphore_secrets()
    async with _SEMAPHORE_LOCK:
        if _SEMAPHORE_JOB is not None or _SEMAPHORE_ATTEMPT.exists():
            raise ValueError("Previous create was attempted; inspect app and job status before any retry.")
        template = await _semaphore_template()
        rendered = _render_semaphore(template, values)
        await _semaphore_preflight(values[-1])
        # Mark before send: never replay after ambiguous response.
        _record_semaphore_attempt()
        _SEMAPHORE_JOB = {"state": "SUBMITTED_OR_UNKNOWN"}
        result = await _admin_exchange("app.create", [{"app_name": "semaphore",
            "custom_app": True, "custom_compose_config_string": rendered}])
        _SEMAPHORE_JOB = result
        return {"app": "semaphore", "revision": _SEMAPHORE_REV,
                "job": result, "coverage": "Creation job only; verify runtime and login separately."}


async def _semaphore_status():
    app = await _semaphore_app()
    job = _SEMAPHORE_JOB
    if isinstance(job, dict) and type(job.get("job_id")) is int:
        try:
            rows = await _read("core.get_jobs", [[["id", "=", job["job_id"]],
                ["method", "=", "app.create"]], {"limit": 1}])
            if (isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict)
                    and rows[0].get("id") == job["job_id"] and rows[0].get("method") == "app.create"):
                job = _fields(rows[0], ("id", "state"))
            else:
                job = {"job_id": job["job_id"], "state": "NOT_VISIBLE"}
        except RuntimeError:
            job = {"job_id": job["job_id"], "state": "NOT_VISIBLE"}
    out = {"app": "semaphore", "approved_revision": _SEMAPHORE_REV,
           "approved_blob": _SEMAPHORE_BLOB, "installed": app is not None,
           "last_create_job": job,
           "previous_attempt_recorded": _SEMAPHORE_ATTEMPT.exists(),
           "coverage": "Runtime and image-tag comparison only; not full Compose drift or functional health."}
    if app is None:
        return out
    out["app_state"] = _fields(app, ("id", "state", "custom_app"))
    containers = await _app_containers("semaphore", 20)
    found = {}
    for row in containers.get("items", []):
        if row.get("service_name") in _SEMAPHORE_IMAGES:
            found[row["service_name"]] = row
    out["services"] = {name: {
        "expected_image": image,
        "image_matches": (found[name].get("image", "").split("@")[0] == image)
                         if name in found else None,
        "state": found[name].get("state") if name in found else None}
        for name, image in _SEMAPHORE_IMAGES.items()}
    return out


def _safe_value(value):
    # Do not expose arbitrary dictionaries, application configs, or job arguments.
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value[:512]
    if isinstance(value, list):
        return [_safe_value(v) for v in value[:100] if not isinstance(v, (dict, list))]
    return None


def _fields(row, names):
    if not isinstance(row, dict):
        raise RuntimeError("Unexpected TrueNAS result shape.")
    return {key: _safe_value(row[key]) for key in names if key in row}


def _limit(limit):
    return max(1, min(int(limit), 200))


def _rows(result, fields, limit, offset=0, transform=None):
    if not isinstance(result, list):
        raise RuntimeError("Expected a TrueNAS list result.")
    count = _limit(limit)
    return {
        "items": [(transform(row) if transform else _fields(row, fields))
                  for row in result[:count]],
        "offset": offset, "limit": count,
        "possibly_more": len(result) >= count,
    }


async def _query(method, fields, limit=100, offset=0, extra=None, transform=None, filters=None, order_by=None):
    count = _limit(limit)
    offset = max(0, min(int(offset), 10000))
    opts = {"limit": count, "offset": offset}
    if order_by is not None:
        opts["order_by"] = order_by
    if extra is not None:
        opts["extra"] = extra
    result = await _read(method, [filters or [], opts])
    return _rows(result, fields, count, offset, transform)


async def _image_updates(limit=100, offset=0):
    result = await _query("app.image.query",
        ("id", "repo_tags", "repo_digests", "update_available", "created", "dangling"),
        limit, offset, filters=[["update_available", "=", True]],
        order_by=["id"])
    result["coverage"] = ("TrueNAS-reported local image update flags only; may include "
                          "unused images. Compare exact running container references. "
                          "Not upstream release discovery or a registry pull.")
    return result


def _properties(row, keys):
    out = {}
    for key in keys:
        if key in row:
            value = row[key]
            out[key] = (_fields(value, ("value", "rawvalue", "parsed", "source"))
                        if isinstance(value, dict) else _safe_value(value))
    return out


def _vdev(row, depth=0):
    fields = _fields(row, ("type", "path", "device", "disk", "guid", "status",
                           "read_errors", "write_errors", "checksum_errors"))
    children = row.get("children")
    if isinstance(children, list) and depth < 8:
        fields["children"] = [_vdev(v, depth + 1) for v in children[:100] if isinstance(v, dict)]
    return fields


def _pool(row):
    out = _fields(row, ("id", "name", "guid", "status", "healthy", "warning",
                        "size", "allocated", "free", "fragmentation", "path",
                        "status_code", "status_detail"))
    topology = row.get("topology")
    if isinstance(topology, dict):
        out["topology"] = {
            group: [_vdev(v) for v in topology[group][:100] if isinstance(v, dict)]
            for group in ("data", "cache", "log", "spare", "special", "dedup")
            if isinstance(topology.get(group), list)
        }
    if isinstance(row.get("scan"), dict):
        out["scan"] = _fields(row["scan"], ("function", "state", "start_time",
            "end_time", "errors", "percentage", "bytes_processed", "bytes_to_process"))
    return out


_DATASET_PROPERTIES = ("used", "available", "usedbydataset", "usedbysnapshots",
    "quota", "refquota", "acltype", "aclmode", "xattr", "compression",
    "recordsize", "readonly", "canmount", "origin")


def _dataset(row):
    out = _fields(row, ("id", "name", "type", "pool", "mountpoint",
                        "encrypted", "key_loaded", "locked"))
    out.update(_properties(row, _DATASET_PROPERTIES))
    return out


def _snapshot(row):
    out = _fields(row, ("id", "name", "pool", "dataset", "snapshot_name", "createtxg"))
    if isinstance(row.get("properties"), dict):
        out["properties"] = _properties(row["properties"], ("creation", "used", "referenced"))
    return out



# TrueNAS QueryOptions.limit is at most 10,000. Use smaller ordered
# pages and independent count checks, never an unbounded result frame.
_SNAPSHOT_SUMMARY_LIMIT = 20000
_SNAPSHOT_SUMMARY_PAGE = 5000
_SNAPSHOT_SUMMARY_TIMEOUT = 90


def _snapshot_number(row, key):
    props = row.get("properties")
    prop = props.get(key) if isinstance(props, dict) else None
    raw = prop.get("rawvalue") if isinstance(prop, dict) else None
    if type(raw) is int and raw >= 0:
        return raw
    if isinstance(raw, str) and re.fullmatch(r"[0-9]{1,20}", raw):
        return int(raw)
    return None


def _snapshot_summary_rows(rows, now, limit):
    if not isinstance(rows, list) or len(rows) > limit + 1:
        raise RuntimeError("Unexpected TrueNAS snapshot summary response.")
    complete = len(rows) <= limit
    pools, datasets, subtrees = {}, {}, {}
    seen = set()

    def empty():
        return {"count": 0, "age": {"under_14d": 0, "14_to_30d": 0,
                "30d_or_more": 0, "unknown": 0},
                "snapshot_used_bytes_sum": 0, "used_bytes_unknown": 0}

    total = empty()
    for row in rows[:limit]:
        ident = row.get("id") if isinstance(row, dict) else None
        if (not isinstance(ident, str) or len(ident) > 512
                or ident.count("@") != 1 or ident in seen):
            raise RuntimeError("Invalid or duplicate snapshot identifier.")
        dataset, snap = ident.split("@")
        parts = dataset.split("/")
        if not snap or not all(parts):
            raise RuntimeError("Invalid snapshot identifier.")
        seen.add(ident)
        creation = _snapshot_number(row, "creation")
        used = _snapshot_number(row, "used")
        if creation is None or creation <= 0 or creation > now:
            age = "unknown"
        elif now - creation < 14 * 86400:
            age = "under_14d"
        elif now - creation < 30 * 86400:
            age = "14_to_30d"
        else:
            age = "30d_or_more"
        for stats in (total, pools.setdefault(parts[0], empty()),
                      datasets.setdefault(dataset, empty()),
                      subtrees.setdefault("/".join(parts[:2]), empty())):
            stats["count"] += 1
            stats["age"][age] += 1
            if used is None:
                stats["used_bytes_unknown"] += 1
            else:
                stats["snapshot_used_bytes_sum"] += used

    def ranked(groups, key, cap):
        return [{key: name, **stats} for name, stats in
                sorted(groups.items(), key=lambda item: (-item[1]["count"], item[0]))[:cap]]

    return {"inventory_complete": complete, "scan_limit": limit,
            "total_snapshot_count": total["count"] if complete else None,
            "observed_snapshot_count": total["count"],
            "age": total["age"],
            "snapshot_used_bytes_sum": total["snapshot_used_bytes_sum"],
            "used_bytes_unknown": total["used_bytes_unknown"],
            "pool_count_observed": len(pools),
            "pools": ranked(pools, "pool", 100),
            "dataset_count_observed": len(datasets),
            "top_datasets": ranked(datasets, "dataset", 15),
            "subtree_count_observed": len(subtrees),
            "top_subtrees": ranked(subtrees, "subtree", 30),
            "coverage": "Observed snapshot properties only; a capped inventory is partial. "
                        "Sum of individual snapshot used values is not total reclaimable space "
                        "or dataset usedbysnapshots. Age does not establish expiration policy."}


async def _snapshot_inventory_count():
    result = await _read("pool.snapshot.query", [[], {
        "count": True, "extra": {"properties": []},
    }])
    if type(result) is not int or result < 0:
        raise RuntimeError("Unexpected snapshot count response.")
    return result


async def _snapshot_summary_inventory():
    before = await _snapshot_inventory_count()
    target = min(before, _SNAPSHOT_SUMMARY_LIMIT)
    rows = []
    last_id = None
    while len(rows) < target:
        size = min(_SNAPSHOT_SUMMARY_PAGE, target - len(rows))
        page = await _read("pool.snapshot.query", [[], {
            "limit": size, "offset": len(rows), "order_by": ["id"],
            "extra": {"properties": ["creation", "used"]},
        }])
        if not isinstance(page, list) or len(page) != size:
            raise RuntimeError("Snapshot inventory changed or page incomplete; no total verified.")
        for row in page:
            ident = row.get("id") if isinstance(row, dict) else None
            if not isinstance(ident, str) or (last_id is not None and ident <= last_id):
                raise RuntimeError("Snapshot inventory order or uniqueness changed; no total verified.")
            last_id = ident
        rows.extend(page)
    after = await _snapshot_inventory_count()
    if after != before:
        raise RuntimeError("Snapshot count changed during scan; no total verified.")
    return rows, before


async def _snapshot_summary():
    now = time.time()
    try:
        async with asyncio.timeout(_SNAPSHOT_SUMMARY_TIMEOUT):
            rows, reported_count = await _snapshot_summary_inventory()
    except TimeoutError:
        raise RuntimeError("Snapshot inventory scan exceeded its time budget.") from None
    out = _snapshot_summary_rows(rows, now, _SNAPSHOT_SUMMARY_LIMIT)
    out["inventory_complete"] = reported_count <= _SNAPSHOT_SUMMARY_LIMIT
    out["total_snapshot_count"] = reported_count if out["inventory_complete"] else None
    out["api_count_before_and_after"] = reported_count
    out["coverage"] += (" Ordered paginated scan with matching counts before and after; "
                        "not an atomic ZFS inventory. Equal-count concurrent changes may escape detection.")
    out["observed_at_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    try:
        alerts = await _read("alert.list")
        if not isinstance(alerts, list) or any(not isinstance(a, dict) for a in alerts):
            raise RuntimeError("Unexpected alert inventory.")
        matching = [a for a in alerts if a.get("source") == "SnapshotCount"]
        out["snapshot_alerts"] = {"available": True, "count": len(matching),
            "items": [_fields(a, ("klass", "level", "dismissed")) for a in matching[:20]]}
    except RuntimeError:
        out["snapshot_alerts"] = {"available": False, "count": None, "items": []}
    return out


_APP_FIELDS = ("id", "name", "state", "version", "human_version", "upgrade_available",
               "image_updates_available", "custom_app")



# Stage 1 diagnostic projections. Never return raw task objects, credentials,
# script fields, arbitrary logs, or opaque nested configuration.
_SCHEDULE = ("minute", "hour", "dom", "month", "dow", "begin", "end")
_TASK_FIELDS = ("id", "enabled", "dataset", "recursive", "lifetime_value",
                "lifetime_unit", "source_datasets", "target_dataset", "direction",
                "transport", "auto", "locked", "path", "keep_last",
                "pool", "pool_name", "threshold")
_JOB_FIELDS = ("id", "state", "time_started", "time_finished", "datetime",
               "last_run", "last_success", "last_snapshot")


def _task_projection(row):
    out = _fields(row, _TASK_FIELDS)
    for key in ("schedule", "restrict_schedule"):
        if isinstance(row.get(key), dict):
            out[key] = _fields(row[key], _SCHEDULE)
    for key in ("state", "job"):
        value = row.get(key)
        if isinstance(value, dict):
            out[key] = _fields(value, _JOB_FIELDS)
            if isinstance(value.get("progress"), dict):
                out[key]["progress"] = _fields(value["progress"], ("percent",))
        elif isinstance(value, str) or value is None:
            out[key] = _safe_value(value)
    return out


async def _task_group(method, limit, offset):
    try:
        return await _query(method, (), limit, offset, transform=_task_projection)
    except (RuntimeError, ValueError):
        return {"error": "Query unavailable; check role, API version and connectivity.",
                "items": None}


def _cron_projection(row):
    # Cron commands and free-form descriptions can contain secrets.
    out = _fields(row, ("id", "enabled", "stdout", "stderr"))
    if isinstance(row.get("schedule"), dict):
        out["schedule"] = _fields(row["schedule"], _SCHEDULE)
    return out


async def _dataset_root_stat(dataset):
    # Only an exact inventoried mounted ZFS dataset root, never an arbitrary path.
    if not isinstance(dataset, str) or len(dataset) > 240 or not re.fullmatch(
            r"[A-Za-z0-9_.:-]+(?:/[A-Za-z0-9_.:-]+)*", dataset):
        raise ValueError("Invalid dataset identifier.")
    if any(part in (".", "..") for part in dataset.split("/")):
        raise ValueError("Invalid dataset identifier.")
    rows = await _read("pool.dataset.query", [[["id", "=", dataset]],
        {"limit": 1, "extra": {"flat": True, "retrieve_user_props": False}}])
    path = "/mnt/" + dataset
    if (not isinstance(rows, list) or len(rows) != 1 or
            not isinstance(rows[0], dict) or rows[0].get("id") != dataset or
            rows[0].get("type") != "FILESYSTEM" or rows[0].get("locked") is True or
            rows[0].get("mountpoint") != path):
        raise ValueError("Dataset is not an inventoried accessible filesystem at its standard mountpoint.")
    stat = await _read("filesystem.stat", [path])
    if (not isinstance(stat, dict) or stat.get("realpath") != path or
            stat.get("type") != "DIRECTORY" or stat.get("is_mountpoint") is not True):
        raise RuntimeError("Dataset mountpoint could not be verified.")
    return {"dataset": dataset, "stat": _fields(stat, (
        "type", "uid", "gid", "mode", "acl", "is_mountpoint", "mount_id")),
        "coverage": "Dataset root only; not child file ownership, ACL entries or client access."}


async def _app_containers(app_name, limit=50):
    if not isinstance(app_name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", app_name):
        raise ValueError("Invalid application name.")
    rows = await _read("app.query", [[["id", "=", app_name]],
        {"limit": 1, "extra": {"retrieve_config": False, "include_app_schema": False}}])
    if (not isinstance(rows, list) or len(rows) != 1 or
            not isinstance(rows[0], dict) or rows[0].get("id") != app_name):
        raise ValueError("Application not found in live inventory.")
    containers = await _read("app.container_console_choices", [app_name])
    if not isinstance(containers, dict):
        raise RuntimeError("Unexpected application container response.")
    return {"app": app_name, **_rows(list(containers.values()),
        ("id", "service_name", "image", "state"), limit),
        "coverage": "Container inventory and state, not health checks, logs or resource statistics."}


def _latest_sample(sample, legend):
    if isinstance(sample, list):
        if (not isinstance(legend, list) or len(sample) != len(legend) or
                len(legend) > 64 or any(not isinstance(k, str) for k in legend) or
                len(set(legend)) != len(legend)):
            return None
        sample = dict(zip(legend, sample))
    return _numeric_map(sample) or None


def _numeric_map(row):
    if not isinstance(row, dict):
        return {}
    return {str(k)[:80]: v for k, v in list(row.items())[:64]
            if v is None or (type(v) in (int, float) and math.isfinite(v))}


_SYSTEM_GRAPHS = ("cpu", "cputemp", "load", "memory", "arcsize", "arcrate",
                  "arcactualrate", "processes", "uptime")
_DEVICE_GRAPHS = ("disk", "interface", "disktemp")
_UPS_GRAPHS = ("upscharge", "upsruntime", "upsload", "upsvoltage",
               "upscurrent", "upsfrequency", "upstemperature")


async def _metric_graphs(graphs, hours):
    end = int(time.time())
    hours = max(1, min(int(hours), 24))
    rows = await _read("reporting.get_data", [graphs,
        {"start": end - hours * 3600, "end": end, "aggregate": True}])
    if not isinstance(rows, list):
        raise RuntimeError("Unexpected TrueNAS reporting result.")
    items = []
    for row in rows[:len(graphs)]:
        out = _fields(row, ("name", "identifier", "start", "end", "legend"))
        agg = row.get("aggregations")
        if isinstance(agg, dict):
            out["aggregations"] = {key: _numeric_map(agg.get(key))
                                   for key in ("min", "mean", "max")}
        data = row.get("data")
        if isinstance(data, list):
            out["sample_count"] = len(data)
            out["latest_sample"] = _latest_sample(data[-1], row.get("legend")) if data else None
        items.append(out)
    return {"hours_requested": hours, "items": items,
            "coverage": "Reported min/mean/max and latest returned sample; empty or null is unknown."}


async def _reporting_metric(metric, identifier, hours):
    if metric in _SYSTEM_GRAPHS:
        if identifier is not None:
            raise ValueError("System-wide metrics do not accept an identifier.")
    elif metric in _DEVICE_GRAPHS:
        if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", identifier):
            raise ValueError("A valid device identifier is required.")
        method = "interface.query" if metric == "interface" else "disk.query"
        rows = await _read(method, [[], {"limit": 200}])
        if not isinstance(rows, list) or not any(isinstance(r, dict) and identifier in
            (r.get("name"), r.get("devname"), r.get("id")) for r in rows):
            raise ValueError("Identifier is not in the live device inventory.")
    else:
        raise ValueError("Unsupported reporting metric.")
    return await _metric_graphs([{"name": metric, "identifier": identifier}], hours)


def _update_projection(row):
    out = _fields(row, ("code",))
    status = row.get("status")
    if isinstance(status, dict):
        current = status.get("current_version")
        new = status.get("new_version")
        out["current_version"] = _fields(current, ("train", "profile", "matches_profile")) if isinstance(current, dict) else None
        out["new_version"] = _fields(new, ("version",)) if isinstance(new, dict) else None
    if isinstance(row.get("error"), dict):
        out["error"] = _fields(row["error"], ("errname",))
    if isinstance(row.get("update_download_progress"), dict):
        out["update_download_progress"] = _fields(row["update_download_progress"], ("percent",))
    return out


async def _temperatures():
    rows = await _read("disk.query", [[], {"limit": 200}])
    if not isinstance(rows, list):
        raise RuntimeError("Unexpected disk inventory.")
    names = list(dict.fromkeys(row["name"] for row in rows if isinstance(row, dict)
        and isinstance(row.get("name"), str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", row["name"])))
    temps = await _read("disk.temperatures", [names, False]) if names else {}
    if not isinstance(temps, dict):
        raise RuntimeError("Unexpected disk temperature result.")
    return {"items": [{"name": name, "celsius": _numeric_map(temps).get(name)
                       if type(temps.get(name)) in (int, float) else None}
                      for name in names], "coverage": "Current reported temperatures only; null is unknown."}




async def _app_host_resources():
    # Missing/denied/malformed RPC is unknown rather than free or no GPU.
    ports = None
    gpus = None
    try:
        raw = await _read("app.used_ports", [])
        if (isinstance(raw, list) and len(raw) <= 4096 and
                all(type(p) is int and 1 <= p <= 65535 for p in raw)):
            ports = sorted(set(raw))
    except RuntimeError:
        pass
    try:
        raw = await _read("app.gpu_choices", [])
        if (isinstance(raw, dict) and len(raw) <= 32 and
                all(isinstance(x, dict) and "error" in x and
                    (x["error"] is None or isinstance(x["error"], str))
                    for x in raw.values())):
            gpus = [{"vendor": _safe_value(x.get("vendor")),
                     "description": _safe_value(x.get("description")),
                     "usable_reported": x["error"] is None}
                    for x in raw.values()]
    except RuntimeError:
        pass
    return {"app_used_ports": ports, "gpu_choices": gpus,
            "coverage": "App-reported port use and GPU choices only; not all host listeners, device permissions or hardware transcoding tests."}


async def _plex_migration_preflight():
    # Fixed paths and application identity; no write, no file names or contents.
    source = "USB_Storage_Space/subvol-105-disk-1"
    media = {}
    for name in ("movies", "TVShows"):
        try:
            await _diagnostic_directory(source, "data/" + name)
            media[name] = True
        except (RuntimeError, ValueError):
            media[name] = None
    apps = await _read("app.query", [[["id", "=", "plex"]],
        {"limit": 2, "extra": {"retrieve_config": False, "include_app_schema": False}}])
    if (not isinstance(apps, list) or len(apps) > 1 or
            (apps and (not isinstance(apps[0], dict) or apps[0].get("id") != "plex"))):
        raise RuntimeError("Unexpected Plex inventory response.")
    host = await _app_host_resources()
    ports = host["app_used_ports"]
    gpus = host["gpu_choices"]
    datasets = await _read("pool.dataset.query", [[["id", "=", "USB_Storage_Space/appdata/plex"]],
        {"limit": 2, "extra": {"flat": True, "retrieve_user_props": False}}])
    if (not isinstance(datasets, list) or len(datasets) > 1 or
            (datasets and (not isinstance(datasets[0], dict) or
                           datasets[0].get("id") != "USB_Storage_Space/appdata/plex"))):
        raise RuntimeError("Unexpected Plex dataset inventory response.")
    return {"app_installed": bool(apps), "media_directories_verified": media,
            "candidate_config_dataset_exists": bool(datasets),
            "port_32400_reported_in_use": 32400 in ports if ports is not None else None,
            "intel_gpu_reported_usable": any(
                isinstance(x["vendor"], str) and x["vendor"].casefold() == "intel"
                and x["usable_reported"] for x in gpus) if gpus is not None else None,
            "source_config_verified": False, "ready_to_deploy": False,
            "coverage": "Destination-only preflight; requires separately verified legacy config, consistent backup, exact mounts/permissions, reviewed image and definition, independent host port checks and cutover authorization."}


# Fixed catalog creation; no caller-provided values or arbitrary RPCs.
_QBIT_VERSION = "1.4.24"
_QBIT_CONFIG = "USB_Storage_Space/appdata/qbittorrent"
_QBIT_ROOT = "USB_Storage_Space/subvol-105-disk-1"
_QBIT_ATTEMPT = Path("/data/qbittorrent-create-attempt.json")
_QBIT_LOCK = asyncio.Lock()


async def _installed_app(name, required=True):
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name):
        raise ValueError("Invalid application name.")
    rows = await _read("app.query", [[["id", "=", name]], {"limit": 2,
        "extra": {"retrieve_config": False, "include_app_schema": False}}])
    if not isinstance(rows, list) or len(rows) > 1 or (rows and (
            not isinstance(rows[0], dict) or rows[0].get("id") != name)):
        raise RuntimeError("Unexpected application inventory.")
    if not rows and required:
        raise ValueError("Application not found.")
    return rows[0] if rows else None


def _mount_projection(row):
    if not isinstance(row, dict):
        raise RuntimeError("Malformed mount inventory.")
    kind = row.get("type", row.get("type_"))
    mode = row.get("mode")
    def safe_path(value):
        return (value if isinstance(value, str) and len(value) <= 512 and
                re.fullmatch(r"/[A-Za-z0-9_. /-]+", value) and
                all(p not in (".", "..") for p in value.split("/")) else None)
    source = row.get("source")
    return {"source": safe_path(source) if kind == "bind" and
                isinstance(source, str) and source.startswith("/mnt/") else None,
            "destination": safe_path(row.get("destination")),
            "type": kind if kind in ("bind", "volume", "tmpfs") else None,
            "mode": mode if mode in ("ro", "rw") else None}


async def _app_mounts(name):
    app = await _installed_app(name)
    raw = app.get("active_workloads")
    if not isinstance(raw, dict):
        return {"app": name, "containers": None, "volumes": None,
                "coverage": "Workload inventory unavailable."}
    def mounts(rows):
        return [_mount_projection(m) for m in rows] if isinstance(rows, list) and len(rows) <= 200 else None
    details = raw.get("container_details")
    projected = None
    if isinstance(details, list) and len(details) <= 100:
        projected = [{"service": _safe_value(c.get("service_name")),
                      "mounts": mounts(c.get("volume_mounts"))}
                     for c in details if isinstance(c, dict)]
    return {"app": name, "state": app.get("state"), "containers": projected,
            "volumes": mounts(raw.get("volumes")),
            "coverage": "Reported runtime mounts only; not effective access, filesystem backing or GPU device inventory. No raw configs, credentials or network mount options."}


async def _upgrade_preview(name, version):
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", version):
        raise ValueError("Exact numeric catalog version required; no latest.")
    app = await _installed_app(name)
    if app.get("custom_app") is not False:
        raise ValueError("Only catalog apps support this preview.")
    if app.get("version") == version:
        return {"app": name, "installed_version": version, "target_version": version,
                "already_installed": True, "write_authorized": False}
    raw = await _read("app.upgrade_summary", [name, {"app_version": version}])
    if not isinstance(raw, dict) or raw.get("upgrade_version") != version:
        raise RuntimeError("Target upgrade version not verified.")
    versions = raw.get("available_versions_for_upgrade")
    if not isinstance(versions, list) or len(versions) > 200:
        raise RuntimeError("Unexpected upgrade version inventory.")
    return {"app": name, "installed_version": app.get("version"),
            "target_version": version, "target_human_version": _safe_value(raw.get("upgrade_human_version")),
            "target_offered": any(isinstance(v, dict) and v.get("version") == version for v in versions),
            "write_authorized": False,
            "coverage": "Preview only. Require release notes, consistent backups and separate upgrade authorization."}


def _qbit_bind():
    try:
        addr = ipaddress.IPv4Address(os.getenv("TRUENAS_QBITTORRENT_BIND_ADDRESS", "").strip())
    except ValueError:
        raise ValueError("Configure a private IPv4 bind address.") from None
    if not any(addr in ipaddress.IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("Configure a private IPv4 bind address.")
    return str(addr)


def _qbit_values(bind):
    def host(path):
        return {"type": "host_path", "host_path_config": {"path": path, "acl_enable": False}}
    def port(number):
        return {"bind_mode": "published", "port_number": number, "host_ips": [bind]}
    return {"TZ": "America/Los_Angeles", "run_as": {"user": 1000, "group": 1000},
            "qbittorrent": {"additional_envs": []},
            "network": {"host_network": False, "web_port": port(30024), "bt_port": port(51413),
                        "use_https_probe": False, "networks": []},
            "storage": {"config": host("/mnt/" + _QBIT_CONFIG),
                        "downloads": {**host("/mnt/" + _QBIT_ROOT + "/data/download"),
                                      "mount_path": "/downloads"}, "additional_storage": []},
            "resources": {"limits": {"cpus": 2, "memory": 4096}}, "labels": []}


def _qbit_owned(stat):
    return (isinstance(stat, dict) and stat.get("uid") == 1000 and stat.get("gid") == 1000
            and stat.get("acl") is False and type(stat.get("mode")) is int
            and stat["mode"] & 0o700 == 0o700)


async def _app_bind_choices():
    # This is the catalog's IP choice source, not all configured or DHCP IPs.
    # Preserve unknown when unsupported or malformed; never substitute wildcards.
    try:
        raw = await _read("app.ip_choices", [])
    except RuntimeError:
        return None
    if not isinstance(raw, dict) or len(raw) > 256:
        return None
    try:
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in raw.items()):
            return None
        return sorted({str(ipaddress.ip_address(k)) for k in raw})
    except ValueError:
        return None


async def _qbit_preflight():
    app = await _installed_app("qbittorrent", required=False)
    catalog = await _read("app.available", [[["name", "=", "qbittorrent"]], {"limit": 20}])
    catalog_ok = isinstance(catalog, list) and any(isinstance(c, dict) and
        c.get("name") == "qbittorrent" and c.get("train") == "community" and
        c.get("latest_version") == _QBIT_VERSION and c.get("healthy") is True for c in catalog)
    config_ok = False
    try:
        stat = (await _dataset_root_stat(_QBIT_CONFIG))["stat"]
        rows = await _read("filesystem.listdir", ["/mnt/" + _QBIT_CONFIG, [], {"limit": 1, "select": ["name"]}])
        config_ok = _qbit_owned(stat) and isinstance(rows, list) and not rows
    except (RuntimeError, ValueError):
        pass
    downloads_ok = False
    try:
        path = await _diagnostic_directory(_QBIT_ROOT, "data/download")
        stat = await _read("filesystem.stat", [path])
        downloads_ok = (_qbit_owned(stat) and stat.get("realpath") == path
                        and stat.get("type") == "DIRECTORY")
    except (RuntimeError, ValueError):
        pass
    ports = (await _app_host_resources())["app_used_ports"]
    ports_ok = isinstance(ports, list) and not any(p in ports for p in (30024, 51413))
    bind_ok = False
    bind = None
    try:
        bind = _qbit_bind()
        rows = await _read("interface.query", [])
        bind_ok = isinstance(rows, list) and any(a.get("address") == bind
            for r in rows if isinstance(r, dict) for a in ((r.get("state") or {}).get("aliases") or [])
            if isinstance(a, dict))
    except (RuntimeError, ValueError):
        pass
    choices = await _app_bind_choices()
    catalog_bind_ok = isinstance(choices, list) and bind is not None and bind in choices
    tasks = await _read("pool.snapshottask.query", [[["dataset", "=", "USB_Storage_Space/appdata"]], {"limit": 20}])
    snapshot_ok = isinstance(tasks, list) and any(isinstance(t, dict) and
        t.get("enabled") is True and t.get("recursive") is True for t in tasks)
    replication = await _read("replication.query", [])
    replication_ok = isinstance(replication, list) and any(isinstance(t, dict) and
        t.get("enabled") is True and t.get("recursive") is True and
        t.get("direction") == "PUSH" and t.get("transport") == "LOCAL" and
        "USB_Storage_Space/appdata" in (t.get("source_datasets") or []) and
        t.get("target_dataset") == "Backup/appdata" for t in replication)
    checks = {"app_absent": app is None, "catalog_version_verified": catalog_ok,
              "empty_owned_config": config_ok, "download_root_owned": downloads_ok,
              "app_ports_available": ports_ok, "bind_address_present": bind_ok,
              "bind_address_catalog_allowed": catalog_bind_ok,
              "recursive_snapshots_enabled": snapshot_ok, "independent_replication_configured": replication_ok,
              "no_prior_create_attempt": not _QBIT_ATTEMPT.exists()}
    return {"app": "qbittorrent", "version": _QBIT_VERSION, "checks": checks,
            "preflight_passed": all(checks.values()),
            "catalog_bind_choices": choices,
            "coverage": "Fresh config only. Require exact private IP in live interface and catalog choices; DHCP may not qualify. Never fall back to wildcard. Owner must verify host port conflicts, effective permissions, existing data preservation and LAN firewall. No migration, router changes or VPN."}


async def _deploy_qbit(confirmation):
    _write_credentials()
    if os.getenv("TRUENAS_QBITTORRENT_DEPLOY_ENABLED") != "true":
        raise ValueError("Catalog qBittorrent creation disabled.")
    if confirmation != "create-fresh:qbittorrent:community:" + _QBIT_VERSION:
        raise ValueError("Exact fresh-install confirmation required.")
    async with _QBIT_LOCK:
        if _QBIT_ATTEMPT.exists():
            raise ValueError("Prior create attempt; owner must inspect before retry.")
        if not (await _qbit_preflight())["preflight_passed"]:
            raise ValueError("qBittorrent preflight incomplete.")
        values = _qbit_values(_qbit_bind())
        try:
            with _QBIT_ATTEMPT.open("x", encoding="utf-8") as f:
                json.dump({"version": _QBIT_VERSION}, f)
                f.flush()
                os.fsync(f.fileno())
        except OSError:
            raise RuntimeError("Cannot persist create fence; no app submitted.") from None
        job = await _admin_exchange("app.create", [{"app_name": "qbittorrent",
            "catalog_app": "qbittorrent", "train": "community", "version": _QBIT_VERSION,
            "custom_app": False, "values": values}])
        return {"app": "qbittorrent", "version": _QBIT_VERSION, "job": job,
                "coverage": "Creation job only. Verify mounts, login, authentication and data access separately."}



# Reviewed catalog profiles. Never accept caller-supplied app values or paths.
_ABS_VERSION = "1.6.27"
_ABS_ROOT = "USB_Storage_Space/appdata/audiobookshelf"
_ABS_CHILDREN = ("config", "metadata", "podcasts")
_ABS_ATTEMPT = Path("/data/audiobookshelf-create-attempt.json")
_ABS_LOCK = asyncio.Lock()
_ABS_CONFIRM = "create-migrated:audiobookshelf:community:1.6.27"
_CATALOG_PROFILES = ("qbittorrent-fresh", "audiobookshelf-migration", "mealie-migration")


def _catalog_bind():
    try:
        addr = ipaddress.IPv4Address(os.getenv("TRUENAS_CATALOG_BIND_ADDRESS", "").strip())
    except ValueError:
        raise ValueError("Configure a private catalog IPv4 bind address.") from None
    if not any(addr in ipaddress.IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("Configure a private catalog IPv4 bind address.")
    return str(addr)


def _abs_values(bind):
    def host(path):
        return {"type": "host_path", "host_path_config": {"path": path, "acl_enable": False}}
    return {"TZ": "America/Los_Angeles", "run_as": {"user": 1000, "group": 1000},
            "audiobookshelf": {"additional_envs": []},
            "network": {"web_port": {"bind_mode": "published", "port_number": 30067,
                                      "host_ips": [bind]},
                        "opds_port": {"bind_mode": "", "port_number": 30256, "host_ips": []},
                        "networks": []},
            "storage": {"config": host("/mnt/" + _ABS_ROOT + "/config"),
                        "metadata": host("/mnt/" + _ABS_ROOT + "/metadata"),
                        "additional_storage": [
                            {**host("/mnt/" + _ABS_ROOT + "/podcasts"),
                             "mount_path": "/podcasts", "read_only": False},
                            {**host("/mnt/" + _QBIT_ROOT + "/data/audiobooks"),
                             "mount_path": "/mnt/shared/audiobooks", "read_only": True}]},
            "resources": {"limits": {"cpus": 2, "memory": 4096}}, "labels": []}


async def _abs_preflight():
    app = await _installed_app("audiobookshelf", required=False)
    catalog = await _read("app.available", [[["name", "=", "audiobookshelf"]], {"limit": 20}])
    catalog_ok = isinstance(catalog, list) and any(isinstance(c, dict) and
        c.get("name") == "audiobookshelf" and c.get("train") == "community" and
        c.get("latest_version") == _ABS_VERSION and c.get("latest_app_version") == "2.38.0"
        and c.get("healthy") is True for c in catalog)
    storage_ok = {}
    for child in _ABS_CHILDREN:
        try:
            storage_ok[child] = _qbit_owned((await _dataset_root_stat(_ABS_ROOT + "/" + child))["stat"])
        except (RuntimeError, ValueError):
            storage_ok[child] = False
    db_ok = False
    try:
        path = "/mnt/" + _ABS_ROOT + "/config/absdatabase.sqlite"
        stat = await _read("filesystem.stat", [path])
        db_ok = (isinstance(stat, dict) and stat.get("realpath") == path
                 and stat.get("type") == "FILE" and stat.get("uid") == 1000
                 and stat.get("gid") == 1000 and type(stat.get("size")) is int
                 and stat["size"] > 0 and type(stat.get("mode")) is int
                 and stat["mode"] & 0o600 == 0o600)
    except (RuntimeError, ValueError):
        pass
    snapshots_ok = False
    try:
        txgs = []
        for ds in (_ABS_ROOT, *(_ABS_ROOT + "/" + c for c in _ABS_CHILDREN)):
            name = ds + "@pre-install"
            rows = await _read("pool.snapshot.query", [[["id", "=", name]], {"limit": 2}])
            if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
                break
            row = rows[0]
            if row.get("id") != name or not row.get("createtxg"):
                break
            txgs.append(str(row["createtxg"]))
        snapshots_ok = len(txgs) == 4 and len(set(txgs)) == 1
    except (RuntimeError, ValueError):
        pass
    archive_ok = False
    try:
        await _dataset_root_stat("Backup/system")
        directory = "/mnt/Backup/system/audiobookshelf-migration"
        parent = await _read("filesystem.stat", [directory])
        path = directory + "/audiobookshelf.tar"
        stat = await _read("filesystem.stat", [path])
        archive_ok = (isinstance(parent, dict) and parent.get("realpath") == directory
                      and parent.get("type") == "DIRECTORY" and parent.get("is_mountpoint") is False
                      and parent.get("uid") == 0 and type(parent.get("mode")) is int
                      and parent["mode"] & 0o077 == 0
                      and isinstance(stat, dict) and stat.get("realpath") == path
                      and stat.get("type") == "FILE" and stat.get("uid") == 0
                      and type(stat.get("mode")) is int and stat["mode"] & 0o077 == 0
                      and type(stat.get("size")) is int and stat["size"] > 0)
    except (RuntimeError, ValueError):
        pass
    library_ok = False
    try:
        path = await _diagnostic_directory(_QBIT_ROOT, "data/audiobooks")
        stat = await _read("filesystem.stat", [path])
        library_ok = (isinstance(stat, dict) and stat.get("realpath") == path
                      and stat.get("type") == "DIRECTORY" and type(stat.get("mode")) is int
                      and (stat["mode"] & (0o500 if stat.get("uid") == 1000 else
                          0o050 if stat.get("gid") == 1000 else 0o005)) ==
                          (0o500 if stat.get("uid") == 1000 else
                          0o050 if stat.get("gid") == 1000 else 0o005))
    except (RuntimeError, ValueError):
        pass
    ports = (await _app_host_resources())["app_used_ports"]
    bind = None
    bind_ok = False
    try:
        bind = _catalog_bind()
        rows = await _read("interface.query", [])
        bind_ok = isinstance(rows, list) and any(a.get("address") == bind
            for r in rows if isinstance(r, dict) for a in ((r.get("state") or {}).get("aliases") or [])
            if isinstance(a, dict))
    except (RuntimeError, ValueError):
        pass
    choices = await _app_bind_choices()
    tasks = await _read("pool.snapshottask.query", [[["dataset", "=", "USB_Storage_Space/appdata"]], {"limit": 20}])
    replication = await _read("replication.query", [])
    checks = {"app_absent": app is None, "catalog_version_verified": catalog_ok,
              "restored_dataset_roots_owned": all(storage_ok.values()),
              "restored_database_present": db_ok, "matching_rollback_snapshots": snapshots_ok,
              "independent_archive_present": archive_ok, "library_root_readable_by_mode": library_ok,
              "app_port_available": isinstance(ports, list) and 30067 not in ports,
              "bind_address_present": bind_ok, "bind_address_catalog_allowed": isinstance(choices, list)
                  and bind is not None and bind in choices,
              "recursive_snapshots_enabled": isinstance(tasks, list) and any(isinstance(t, dict)
                  and t.get("enabled") is True and t.get("recursive") is True for t in tasks),
              "independent_replication_configured": isinstance(replication, list) and any(isinstance(t, dict)
                  and t.get("enabled") is True and t.get("recursive") is True and t.get("direction") == "PUSH"
                  and t.get("transport") == "LOCAL" and "USB_Storage_Space/appdata" in (t.get("source_datasets") or [])
                  and t.get("target_dataset") == "Backup/appdata" for t in replication),
              "no_prior_create_attempt": not _ABS_ATTEMPT.exists()}
    return {"app": "audiobookshelf", "version": _ABS_VERSION, "checks": checks,
            "preflight_passed": all(checks.values()), "storage_roots": storage_ok,
            "catalog_bind_choices": choices,
            "coverage": "Destination metadata only. Owner must independently confirm source stopped, archive checksum, compatible source version, SQLite integrity using target image, effective media access and host port/firewall. Does not read database or archive contents."}



# Mealie starts without a published web port until restore and authentication
# have been verified. The original SQLite archive is never mounted writable.
_MEALIE_VERSION = "1.9.23"
_MEALIE_ROOT = "USB_Storage_Space/appdata/mealie"
_MEALIE_BACKUP = "mealie_v3.31.0_2026.11.29.23.09.22.zip"
_MEALIE_PROFILE = "mealie-migration"
_MEALIE_CONFIRM = "create-migrated:mealie:community:1.9.23"
_MEALIE_ATTEMPT = Path("/data/mealie-create-attempt.json")
_MEALIE_LOCK = asyncio.Lock()


def _mealie_base_url():
    # The web port is unpublished during recovery. The API endpoint is not
    # necessarily the eventual browser-facing HTTPS hostname. Configure that
    # separately after restoring accounts and validating the private route.
    return "http://127.0.0.1:30111"


def _mealie_values(base_url, password):
    def host(child):
        return {"type": "host_path", "host_path_config": {
            "path": "/mnt/" + _MEALIE_ROOT + "/" + child, "acl_enable": False}}
    database = host("database")
    database["host_path_config"]["auto_permissions"] = False
    return {"TZ": "America/Los_Angeles", "run_as": {"user": 568, "group": 568},
            "mealie": {"postgres_image_selector": "postgres_18_image",
                       "db_password": password, "allow_signup": False,
                       "default_group": "Home", "base_url": base_url,
                       "additional_envs": []},
            "network": {"web_port": {"bind_mode": "", "port_number": 30111,
                                      "host_ips": []}, "networks": []},
            "storage": {"data": host("data"), "postgres_data": database,
                        "additional_storage": []},
            "resources": {"limits": {"cpus": 2, "memory": 2048}}, "labels": []}


async def _mealie_preflight():
    checks = {"app_absent": await _installed_app("mealie", required=False) is None,
              "no_prior_create_attempt": not _MEALIE_ATTEMPT.exists()}
    catalog = await _read("app.available", [[["name", "=", "mealie"]], {"limit": 20}])
    checks["catalog_version_verified"] = isinstance(catalog, list) and any(
        isinstance(c, dict) and c.get("name") == "mealie" and
        c.get("train") == "community" and c.get("latest_version") == _MEALIE_VERSION and
        c.get("latest_app_version") == "v3.31.0" and c.get("healthy") is True for c in catalog)
    for child, uid in (("data", 568), ("database", 999)):
        try:
            stat = (await _dataset_root_stat(_MEALIE_ROOT + "/" + child))["stat"]
            checks[child + "_root_owned"] = (stat.get("uid") == uid and stat.get("gid") == uid
                and stat.get("acl") is False and type(stat.get("mode")) is int
                and stat["mode"] & 0o777 == 0o700)
        except (RuntimeError, ValueError):
            checks[child + "_root_owned"] = False
    try:
        await _dataset_root_stat(_MEALIE_ROOT)
        await _dataset_root_stat("Backup/system")
        checks["mounted_parent_and_backup"] = True
    except (RuntimeError, ValueError):
        checks["mounted_parent_and_backup"] = False
    data = "/mnt/" + _MEALIE_ROOT + "/data"
    db = "/mnt/" + _MEALIE_ROOT + "/database"
    archive = "/mnt/Backup/system/mealie-recovery/" + _MEALIE_BACKUP
    staged = data + "/backups/" + _MEALIE_BACKUP
    checks["empty_database"] = False
    checks["only_staged_backup"] = False
    checks["private_independent_and_staged_backup"] = False
    try:
        dbrows = await _read("filesystem.listdir", [db, [], {"limit": 1, "select": ["name"]}])
        checks["empty_database"] = isinstance(dbrows, list) and not dbrows
        rows = await _read("filesystem.listdir", [data, [], {"limit": 2, "select": ["name"]}])
        children = await _read("filesystem.listdir", [data + "/backups", [],
            {"limit": 2, "select": ["name"]}])
        checks["only_staged_backup"] = (rows == [{"name": "backups"}] and
            children == [{"name": _MEALIE_BACKUP}])
        parent = await _read("filesystem.stat", [data + "/backups"])
        a = await _read("filesystem.stat", [archive])
        z = await _read("filesystem.stat", [staged])
        def private(row, path, kind, uid, mode):
            return (isinstance(row, dict) and row.get("realpath") == path and
                row.get("type") == kind and row.get("uid") == uid and
                row.get("acl") is False and row.get("is_mountpoint") is False and
                type(row.get("mode")) is int and row["mode"] & 0o777 == mode)
        checks["private_independent_and_staged_backup"] = (
            private(parent, data + "/backups", "DIRECTORY", 568, 0o700) and
            private(a, archive, "FILE", 0, 0o600) and
            private(z, staged, "FILE", 568, 0o600) and z.get("gid") == 568 and
            type(a.get("size")) is int and a["size"] > 0 and a["size"] == z.get("size"))
    except (RuntimeError, ValueError):
        pass
    ports = (await _app_host_resources())["app_used_ports"]
    checks["future_web_port_available"] = isinstance(ports, list) and 30111 not in ports
    tasks = await _read("pool.snapshottask.query", [[["dataset", "=", "USB_Storage_Space/appdata"]], {"limit": 20}])
    replication = await _read("replication.query", [])
    checks["recursive_snapshots_enabled"] = isinstance(tasks, list) and any(
        isinstance(t, dict) and t.get("enabled") is True and t.get("recursive") is True for t in tasks)
    checks["independent_replication_configured"] = isinstance(replication, list) and any(
        isinstance(t, dict) and t.get("enabled") is True and t.get("recursive") is True and
        t.get("direction") == "PUSH" and t.get("transport") == "LOCAL" and
        "USB_Storage_Space/appdata" in (t.get("source_datasets") or []) and
        t.get("target_dataset") == "Backup/appdata" for t in replication)
    return {"app": "mealie", "version": _MEALIE_VERSION, "checks": checks,
            "preflight_passed": all(checks.values()),
            "coverage": "Metadata only; owner verified archive checksums, SQLite integrity and export counts separately. No published port; restore, OIDC, login and production backup still required."}


async def _deploy_mealie(confirmation):
    _write_credentials()
    enabled = {x.strip() for x in os.getenv("TRUENAS_CATALOG_CREATE_PROFILES", "").split(",") if x.strip()}
    if _MEALIE_PROFILE not in enabled:
        raise ValueError("Mealie catalog profile not enabled in backend configuration.")
    if confirmation != _MEALIE_CONFIRM:
        raise ValueError("Exact Mealie migration confirmation required.")
    async with _MEALIE_LOCK:
        if _MEALIE_ATTEMPT.exists():
            raise ValueError("Prior Mealie create attempt; inspect before retry.")
        if not (await _mealie_preflight())["preflight_passed"]:
            raise ValueError("Mealie migration preflight incomplete.")
        # Generate a dedicated database password internally, never return it.
        values = _mealie_values(_mealie_base_url(), secrets.token_urlsafe(48))
        try:
            with _MEALIE_ATTEMPT.open("x", encoding="utf-8") as f:
                json.dump({"profile": _MEALIE_PROFILE, "version": _MEALIE_VERSION}, f)
                f.flush()
                os.fsync(f.fileno())
        except OSError:
            raise RuntimeError("Cannot persist Mealie create fence; no app submitted.") from None
        try:
            job = await _admin_exchange("app.create", [{"app_name": "mealie",
                "catalog_app": "mealie", "train": "community", "version": _MEALIE_VERSION,
                "custom_app": False, "values": values}])
        except Exception:
            raise RuntimeError("Mealie create outcome unknown; inspect live app/job state before retry.") from None
        return {"app": "mealie", "version": _MEALIE_VERSION, "job": job,
                "coverage": "Create only, web port unpublished. Restore and verify users before enabling network access."}


async def _catalog_preflight(profile):
    if profile == "qbittorrent-fresh":
        return await _qbit_preflight()
    if profile == "audiobookshelf-migration":
        return await _abs_preflight()
    if profile == _MEALIE_PROFILE:
        return await _mealie_preflight()
    raise ValueError("Unknown reviewed catalog profile.")


async def _catalog_create(profile, confirmation):
    if profile == "qbittorrent-fresh":
        return await _deploy_qbit(confirmation)
    if profile == _MEALIE_PROFILE:
        return await _deploy_mealie(confirmation)
    if profile != "audiobookshelf-migration":
        raise ValueError("Unknown reviewed catalog profile.")
    _write_credentials()
    enabled = {x.strip() for x in os.getenv("TRUENAS_CATALOG_CREATE_PROFILES", "").split(",") if x.strip()}
    if profile not in enabled:
        raise ValueError("Catalog profile not enabled in backend configuration.")
    if confirmation != _ABS_CONFIRM:
        raise ValueError("Exact migration confirmation required after owner verification.")
    async with _ABS_LOCK:
        if _ABS_ATTEMPT.exists():
            raise ValueError("Prior create attempt; owner must inspect before retry.")
        if not (await _abs_preflight())["preflight_passed"]:
            raise ValueError("Audiobookshelf migration preflight incomplete.")
        values = _abs_values(_catalog_bind())
        try:
            with _ABS_ATTEMPT.open("x", encoding="utf-8") as f:
                json.dump({"profile": profile, "version": _ABS_VERSION}, f)
                f.flush()
                os.fsync(f.fileno())
        except OSError:
            raise RuntimeError("Cannot persist create fence; no app submitted.") from None
        job = await _admin_exchange("app.create", [{"app_name": "audiobookshelf",
            "catalog_app": "audiobookshelf", "train": "community", "version": _ABS_VERSION,
            "custom_app": False, "values": values}])
        return {"app": "audiobookshelf", "version": _ABS_VERSION, "job": job,
                "coverage": "Create job only; verify mounts, login, playback, listening history and replication separately."}


def _catalog_profiles():
    enabled = {x.strip() for x in os.getenv("TRUENAS_CATALOG_CREATE_PROFILES", "").split(",") if x.strip()}
    return {"profiles": [
        {"profile": "qbittorrent-fresh", "app": "qbittorrent", "version": _QBIT_VERSION,
         "enabled": os.getenv("TRUENAS_QBITTORRENT_DEPLOY_ENABLED") == "true",
         "confirmation": "create-fresh:qbittorrent:community:" + _QBIT_VERSION},
        {"profile": "audiobookshelf-migration", "app": "audiobookshelf", "version": _ABS_VERSION,
         "enabled": "audiobookshelf-migration" in enabled, "confirmation": _ABS_CONFIRM},
        {"profile": _MEALIE_PROFILE, "app": "mealie", "version": _MEALIE_VERSION,
         "enabled": _MEALIE_PROFILE in enabled, "confirmation": _MEALIE_CONFIRM}],
        "coverage": "Reviewed profiles only; enabled is not authorization or preflight readiness."}



# Fixed custom RomM migration. Credentials remain in owner-created NAS files.
_ROMM_REV = "b90b0d0ecafc348057cfad1b0196092c94958091"
_ROMM_BLOB = "cfd6bc6ac4d90fd9e5f0fc37370f9df7b48e52cb"
_ROMM_ROOT = "USB_Storage_Space/appdata/romm"
_ROMM_LIBRARY = _QBIT_ROOT + "/data/apps/romm"
_ROMM_CHILDREN = ("database", "resources", "redis")
_ROMM_ATTEMPT = Path("/data/romm-create-attempt.json")
_ROMM_LOCK = asyncio.Lock()
_ROMM_CONFIRM = "create:romm:" + _ROMM_REV


def _render_romm(template, bind):
    try:
        address = ipaddress.IPv4Address(bind)
        if not any(address in ipaddress.IPv4Network(n) for n in
                   ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
            raise ValueError()
    except ValueError:
        raise ValueError("Private IPv4 address required.") from None
    for token, value, count in (
        ("${ROMM_APPDATA_ROOT:?Set approved appdata root}", "/mnt/" + _ROMM_ROOT, 5),
        ("${ROMM_LIBRARY_ROOT:?Set approved library root}", "/mnt/" + _ROMM_LIBRARY, 3),
        ("${ROMM_BIND_ADDRESS:?Set approved private host address}", str(address), 1),
    ):
        if template.count(token) != count:
            raise RuntimeError("Reviewed RomM Compose placeholder mismatch.")
        template = template.replace(token, value)
    if "$" in template:
        raise RuntimeError("Unexpected Compose interpolation.")
    return template


async def _romm_stat(path, kind, private=False):
    row = await _read("filesystem.stat", [path])
    return (isinstance(row, dict) and row.get("realpath") == path
            and row.get("type") == kind and row.get("is_mountpoint") is False
            and (kind != "FILE" or (type(row.get("size")) is int and row["size"] > 0))
            and (not private or (row.get("uid") == 0 and row.get("acl") is False
                 and type(row.get("mode")) is int and row["mode"] & 0o077 == 0
                 and row["mode"] & (0o700 if kind == "DIRECTORY" else 0o600)
                    == (0o700 if kind == "DIRECTORY" else 0o600))))


async def _romm_preflight():
    checks = {"app_absent": await _installed_app("romm", required=False) is None,
              "no_prior_create_attempt": not _ROMM_ATTEMPT.exists()}
    roots = (_ROMM_ROOT, *(_ROMM_ROOT + "/" + c for c in _ROMM_CHILDREN))
    try:
        for root in roots:
            await _dataset_root_stat(root)
        checks["mounted_dataset_roots"] = True
    except (RuntimeError, ValueError):
        checks["mounted_dataset_roots"] = False
    try:
        txgs = []
        for root in roots:
            snap = root + "@pre-install"
            rows = await _read("pool.snapshot.query", [[["id", "=", snap]], {"limit": 2}])
            if (not isinstance(rows, list) or len(rows) != 1 or
                    not isinstance(rows[0], dict) or rows[0].get("id") != snap
                    or not rows[0].get("createtxg")):
                break
            txgs.append(str(rows[0]["createtxg"]))
        checks["matching_rollback_snapshots"] = len(txgs) == 4 and len(set(txgs)) == 1
    except (RuntimeError, ValueError):
        checks["matching_rollback_snapshots"] = False
    base = "/mnt/" + _ROMM_ROOT
    try:
        checks["restored_data_present"] = (
            await _romm_stat(base + "/database/ibdata1", "FILE")
            and await _romm_stat(base + "/database/romm", "DIRECTORY")
            and await _romm_stat(base + "/database/mariadb_upgrade_info", "FILE")
            and await _romm_stat(base + "/redis/dump.rdb", "FILE")
            and await _romm_stat(base + "/resources/roms", "DIRECTORY"))
    except (RuntimeError, ValueError):
        checks["restored_data_present"] = False
    try:
        checks["private_env_files"] = (
            await _romm_stat(base + "/private", "DIRECTORY", True)
            and await _romm_stat(base + "/private/romm.env", "FILE", True)
            and await _romm_stat(base + "/private/database.env", "FILE", True))
    except (RuntimeError, ValueError):
        checks["private_env_files"] = False
    try:
        await _dataset_root_stat(_QBIT_ROOT)
        checks["library_paths_present"] = all([
            await _romm_stat("/mnt/" + _ROMM_LIBRARY + suffix, "DIRECTORY")
            for suffix in ("", "/roms", "/assets", "/config")])
    except (RuntimeError, ValueError):
        checks["library_paths_present"] = False
    try:
        await _dataset_root_stat("Backup/system")
        archive = "/mnt/Backup/system/romm-migration"
        checks["independent_backup_present"] = False
        if (await _romm_stat(archive, "DIRECTORY", True)
                and await _romm_stat(archive + "/romm.sql", "FILE", True)):
            rows = await _read("filesystem.listdir", [archive, [],
                {"limit": 100, "select": ["name", "type"]}])
            if isinstance(rows, list) and len(rows) < 100:
                for row in rows:
                    if (not isinstance(row, dict) or row.get("type") != "DIRECTORY"
                            or not isinstance(row.get("name"), str)
                            or not re.fullmatch(r"romm-recovery\.[A-Za-z0-9]{6}", row["name"])):
                        continue
                    path = archive + "/" + row["name"]
                    if (await _romm_stat(path, "DIRECTORY", True)
                            and await _romm_stat(path + "/volumes.tar", "FILE", True)
                            and await _romm_stat(path + "/containers.json", "FILE", True)
                            and await _romm_stat(path + "/SHA256SUMS", "FILE", True)):
                        checks["independent_backup_present"] = True
                        break
    except (RuntimeError, ValueError):
        checks["independent_backup_present"] = False
    ports = (await _app_host_resources())["app_used_ports"]
    checks["app_port_available"] = isinstance(ports, list) and 30080 not in ports
    try:
        bind = _catalog_bind()
        interfaces = await _read("interface.query", [])
        checks["bind_address_present"] = isinstance(interfaces, list) and any(
            a.get("address") == bind for r in interfaces if isinstance(r, dict)
            for a in ((r.get("state") or {}).get("aliases") or []) if isinstance(a, dict))
    except (RuntimeError, ValueError):
        checks["bind_address_present"] = False
    tasks = await _read("pool.snapshottask.query", [[["dataset", "=", "USB_Storage_Space/appdata"]], {"limit": 20}])
    replication = await _read("replication.query", [])
    checks["recursive_snapshots_enabled"] = isinstance(tasks, list) and any(
        isinstance(t, dict) and t.get("enabled") is True and t.get("recursive") is True for t in tasks)
    checks["independent_replication_configured"] = isinstance(replication, list) and any(
        isinstance(t, dict) and t.get("enabled") is True and t.get("recursive") is True
        and t.get("direction") == "PUSH" and t.get("transport") == "LOCAL"
        and "USB_Storage_Space/appdata" in (t.get("source_datasets") or [])
        and t.get("target_dataset") == "Backup/appdata" for t in replication)
    return {"app": "romm", "revision": _ROMM_REV, "confirmation": _ROMM_CONFIRM,
            "enabled": os.getenv("TRUENAS_ROMM_DEPLOY_ENABLED") == "true",
            "checks": checks, "preflight_passed": all(checks.values()),
            "coverage": "Metadata only. Owner must verify source shut down, restored database and credentials, archive checksums, raw env-file support and host port availability. No secret or archive content read."}


async def _deploy_romm(confirmation):
    _write_credentials()
    if os.getenv("TRUENAS_ROMM_DEPLOY_ENABLED") != "true":
        raise ValueError("RomM migration deployment is disabled.")
    if confirmation != _ROMM_CONFIRM:
        raise ValueError("Exact reviewed RomM migration confirmation required.")
    async with _ROMM_LOCK:
        if _ROMM_ATTEMPT.exists():
            raise ValueError("Prior create attempt; inspect live state before retry.")
        if not (await _romm_preflight())["preflight_passed"]:
            raise ValueError("RomM migration preflight incomplete.")
        template = await _pinned_compose(_ROMM_REV, _ROMM_BLOB,
                                          "stacks/romm-truenas/docker-compose.yml")
        rendered = _render_romm(template, _catalog_bind())
        try:
            with _ROMM_ATTEMPT.open("x", encoding="utf-8") as f:
                json.dump({"app": "romm", "revision": _ROMM_REV}, f)
                f.flush()
                os.fsync(f.fileno())
        except OSError:
            raise RuntimeError("Cannot persist create fence; no app submitted.") from None
        result = await _admin_exchange("app.create", [{"app_name": "romm",
            "custom_app": True, "custom_compose_config_string": rendered}])
        return {"app": "romm", "revision": _ROMM_REV, "job": result,
                "coverage": "Creation job only; verify mounts, image identity, login and saves separately."}



# Fixed Authentik recovery profile. Only private host-local env files are used.
_AUTHENTIK_REV = "0e048166e80782b9951708147c4b64b49d50e90f"
_AUTHENTIK_BLOB = "c7143af59086cd30006e405609813b2d7c9e9f6b"
_AUTHENTIK_ROOT = "USB_Storage_Space/appdata/authentik"
_AUTHENTIK_CHILDREN = ("database", "media", "templates")
_AUTHENTIK_ATTEMPT = Path("/data/authentik-create-attempt.json")
_AUTHENTIK_LOCK = asyncio.Lock()
_AUTHENTIK_CONFIRM = "create:authentik:" + _AUTHENTIK_REV


def _render_authentik(template, bind):
    address = ipaddress.IPv4Address(bind)
    if not any(address in ipaddress.IPv4Network(n) for n in
               ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("Private IPv4 address required.")
    for token, value, count in (
        ("${AUTHENTIK_APPDATA_ROOT:?Set approved appdata root}", "/mnt/" + _AUTHENTIK_ROOT, 8),
        ("${AUTHENTIK_BIND_ADDRESS:?Set approved private host address}", str(address), 1),
    ):
        if template.count(token) != count:
            raise RuntimeError("Reviewed Authentik Compose placeholder mismatch.")
        template = template.replace(token, value)
    # Compose passes these exact escaped variables to the container shell.
    remaining = template
    for token in ("$$POSTGRES_DB", "$$POSTGRES_USER"):
        if remaining.count(token) != 1:
            raise RuntimeError("Reviewed Authentik healthcheck placeholder mismatch.")
        remaining = remaining.replace(token, "")
    if "$" in remaining:
        raise RuntimeError("Unexpected Compose interpolation.")
    return template


async def _authentik_preflight():
    checks = {"app_absent": await _installed_app("authentik", required=False) is None,
              "no_prior_create_attempt": not _AUTHENTIK_ATTEMPT.exists()}
    roots = (_AUTHENTIK_ROOT, *(_AUTHENTIK_ROOT + "/" + c for c in _AUTHENTIK_CHILDREN))
    try:
        for root in roots:
            await _dataset_root_stat(root)
        checks["mounted_dataset_roots"] = True
    except (RuntimeError, ValueError):
        checks["mounted_dataset_roots"] = False
    try:
        txgs = []
        for root in roots:
            snap = root + "@pre-install"
            rows = await _read("pool.snapshot.query", [[["id", "=", snap]], {"limit": 2}])
            if (not isinstance(rows, list) or len(rows) != 1 or
                    not isinstance(rows[0], dict) or rows[0].get("id") != snap
                    or not rows[0].get("createtxg")):
                break
            txgs.append(str(rows[0]["createtxg"]))
        checks["matching_rollback_snapshots"] = len(txgs) == 4 and len(set(txgs)) == 1
    except (RuntimeError, ValueError):
        checks["matching_rollback_snapshots"] = False
    base = "/mnt/" + _AUTHENTIK_ROOT
    try:
        checks["staged_database"] = (await _romm_stat(base + "/database/PG_VERSION", "FILE")
            and await _romm_stat(base + "/database/global/pg_control", "FILE")
            and await _romm_stat(base + "/media/media", "DIRECTORY"))
        checks["private_configuration"] = (await _romm_stat(base + "/private", "DIRECTORY", True)
            and all([await _romm_stat(base + "/private/" + p, "FILE", True)
                     for p in ("authentik.env", "database.env", "stage.json")]))
    except (RuntimeError, ValueError):
        checks["staged_database"] = checks["private_configuration"] = False
    try:
        await _dataset_root_stat("Backup/system")
        archive = "/mnt/Backup/system/authentik-recovery"
        logical = "/mnt/Backup/system/authentik-logical"
        checks["independent_backup_metadata"] = False
        if await _romm_stat(archive, "DIRECTORY", True) and await _romm_stat(logical, "DIRECTORY", True):
            rows = await _read("filesystem.listdir", [archive, [], {"limit": 100, "select": ["name", "type"]}])
            if isinstance(rows, list) and len(rows) < 100:
                for row in rows:
                    if (not isinstance(row, dict) or row.get("type") != "DIRECTORY"
                            or not isinstance(row.get("name"), str)
                            or not re.fullmatch(r"authentik-[0-9]{8}T[0-9]{12}Z", row["name"])):
                        continue
                    p = archive + "/" + row["name"]
                    if (await _romm_stat(p, "DIRECTORY", True)
                            and all([await _romm_stat(p + "/" + f, "FILE", True)
                                     for f in ("postgres.tar", "redis.tar", "runtime.json", "manifest.json")])
                            and await _romm_stat(logical + "/" + row["name"] + ".dump", "FILE", True)):
                        checks["independent_backup_metadata"] = True
                        break
    except (RuntimeError, ValueError):
        checks["independent_backup_metadata"] = False
    ports = (await _app_host_resources())["app_used_ports"]
    checks["app_port_available"] = isinstance(ports, list) and 9000 not in ports
    try:
        bind = _catalog_bind()
        interfaces = await _read("interface.query", [])
        checks["bind_address_present"] = isinstance(interfaces, list) and any(
            a.get("address") == bind for r in interfaces if isinstance(r, dict)
            for a in ((r.get("state") or {}).get("aliases") or []) if isinstance(a, dict))
    except (RuntimeError, ValueError):
        checks["bind_address_present"] = False
    tasks = await _read("pool.snapshottask.query", [[["dataset", "=", "USB_Storage_Space/appdata"]], {"limit": 20}])
    replication = await _read("replication.query", [])
    checks["recursive_snapshots_enabled"] = isinstance(tasks, list) and any(
        isinstance(t, dict) and t.get("enabled") is True and t.get("recursive") is True for t in tasks)
    checks["independent_replication_configured"] = isinstance(replication, list) and any(
        isinstance(t, dict) and t.get("enabled") is True and t.get("recursive") is True
        and t.get("direction") == "PUSH" and t.get("transport") == "LOCAL"
        and "USB_Storage_Space/appdata" in (t.get("source_datasets") or [])
        and t.get("target_dataset") == "Backup/appdata" for t in replication)
    return {"checks": checks, "preflight_passed": all(checks.values()),
            "coverage": "Metadata only; owner verifies actual staged bundle, restore, original media, credentials, source inactivity, raw env support and host port availability."}


async def _deploy_authentik(confirmation):
    _write_credentials()
    if os.getenv("TRUENAS_AUTHENTIK_DEPLOY_ENABLED") != "true" or confirmation != _AUTHENTIK_CONFIRM:
        raise ValueError("Exact enabled Authentik profile required.")
    async with _AUTHENTIK_LOCK:
        if _AUTHENTIK_ATTEMPT.exists():
            raise ValueError("Prior create attempt; inspect live state before retry.")
        if not (await _authentik_preflight())["preflight_passed"]:
            raise ValueError("Authentik migration preflight incomplete.")
        template = await _pinned_compose(_AUTHENTIK_REV, _AUTHENTIK_BLOB,
                                          "stacks/authentik-truenas/docker-compose.yml")
        rendered = _render_authentik(template, _catalog_bind())
        try:
            with _AUTHENTIK_ATTEMPT.open("x", encoding="utf-8") as f:
                json.dump({"app": "authentik", "revision": _AUTHENTIK_REV}, f)
                f.flush()
                os.fsync(f.fileno())
        except OSError:
            raise RuntimeError("Cannot persist create fence; no app submitted.") from None
        result = await _admin_exchange("app.create", [{"app_name": "authentik",
            "custom_app": True, "custom_compose_config_string": rendered}])
        return {"app": "authentik", "revision": _AUTHENTIK_REV, "job": result,
                "coverage": "Create job only; verify runtime mounts, database, login, MFA and integrations separately."}


# Closed registry: profiles cannot supply user-defined YAML, repositories,
# revision identifiers, dataset paths, RPCs or credentials.
def _custom_profile_registry():
    return {
        "semaphore-initial": {
            "app": "semaphore", "revision": _SEMAPHORE_REV,
            "blob": _SEMAPHORE_BLOB, "enable_flag": "TRUENAS_SEMAPHORE_DEPLOY_ENABLED",
            "confirmation": "create:semaphore:" + _SEMAPHORE_REV,
            "preflight": _semaphore_profile_preflight, "create": _deploy_semaphore,
        },
        "authentik-migration": {
            "app": "authentik", "revision": _AUTHENTIK_REV,
            "blob": _AUTHENTIK_BLOB, "enable_flag": "TRUENAS_AUTHENTIK_DEPLOY_ENABLED",
            "confirmation": _AUTHENTIK_CONFIRM,
            "preflight": _authentik_preflight, "create": _deploy_authentik,
        },
        "romm-migration": {
            "app": "romm", "revision": _ROMM_REV,
            "blob": _ROMM_BLOB, "enable_flag": "TRUENAS_ROMM_DEPLOY_ENABLED",
            "confirmation": _ROMM_CONFIRM,
            "preflight": _romm_preflight, "create": _deploy_romm,
        },
    }


def _custom_profile(profile):
    registry = _custom_profile_registry()
    if not isinstance(profile, str) or profile not in registry:
        raise ValueError("Unknown reviewed custom profile.")
    return registry[profile]


def _custom_profile_projection(name, profile):
    return {"profile": name, "app": profile["app"], "revision": profile["revision"],
            "blob": profile["blob"], "confirmation": profile["confirmation"],
            "enabled": os.getenv(profile["enable_flag"]) == "true",
            "create_only": True}


def _custom_profiles():
    return {"profiles": [_custom_profile_projection(name, profile)
                         for name, profile in _custom_profile_registry().items()],
            "coverage": "Reviewed profiles only; enabled is not authorization or readiness."}


async def _semaphore_profile_preflight():
    # Never return rendered Compose, private bind address, or credentials.
    installed = await _semaphore_app() is not None
    attempted = _SEMAPHORE_ATTEMPT.exists() or _SEMAPHORE_JOB is not None
    checks = {"app_absent": not installed, "no_prior_create_attempt": not attempted,
              "private_configuration_ready": False, "destination_preflight": False}
    try:
        values = _semaphore_secrets()
        checks["private_configuration_ready"] = True
        if not installed and not attempted:
            await _semaphore_preflight(values[-1])
            checks["destination_preflight"] = True
    except (RuntimeError, ValueError):
        pass
    return {"checks": checks, "preflight_passed": all(checks.values()),
            "coverage": "Metadata and configuration only; no application or restore validation."}


async def _custom_preflight(profile):
    spec = _custom_profile(profile)
    result = await spec["preflight"]()
    # Existing per-app projections are intentionally sanitized.
    return {**result, **_custom_profile_projection(profile, spec)}


async def _custom_create(profile, confirmation):
    spec = _custom_profile(profile)
    if confirmation != spec["confirmation"]:
        raise ValueError("Exact reviewed profile confirmation required.")
    if os.getenv(spec["enable_flag"]) != "true":
        raise ValueError("Reviewed custom profile disabled.")
    # Delegate to original implementation, including its lock, preflight,
    # persistent attempt fence, credentials, and immutable template checks.
    return await spec["create"](confirmation)


# Fixed read-only evidence of scheduled production database archives.
# No file contents, generic file paths, restore actions or shell access.
_DB_ARCHIVES = {
    "semaphore": ("semaphore-db", r"semaphore-([0-9]{8}T[0-9]{12}Z)\.dump"),
    "romm": ("romm-db", r"romm-([0-9]{8}T[0-9]{12}Z)\.sql"),
    "authentik": ("authentik-db", r"authentik-pg18-([0-9]{8}T[0-9]{12}Z)\.dump"),
    "mealie": ("mealie-db", r"mealie-pg18-([0-9]{8}T[0-9]{12}Z)\.dump"),
}


def _archive_timestamp(name, pattern):
    from datetime import datetime, timezone
    if not isinstance(name, str):
        return None
    match = re.fullmatch(pattern, name)
    if not match:
        return None
    try:
        return datetime.strptime(match[1], "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# Fixed metadata-only HA backup destination. No caller-controlled paths.
_HA_BACKUP_DATASET = "Backup/homeassistant"
_HA_BACKUP_PATTERN = re.compile(
    r"automatic_backup_[0-9]{4}_[0-9]{1,2}_[0-9]{1,4}_"
    r"([0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}\.[0-9]{2})_[0-9]{8}\.tar")


async def _ha_backup_evidence():
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    result = {"observed_at": now.isoformat(), "archive_metadata_verified": False,
              "mtime_fresh_within_36h": None, "outer_tar_verified": False,
              "decryption_verified": False, "restore_tested": False,
              "coverage": "Fixed HA destination, automatic archive filename dates, regular file size and mtime only. Not archive contents, checksum, retention policy, backup completion or restore proof."}
    try:
        root = await _dataset_root_stat(_HA_BACKUP_DATASET)
        mount_id = root["stat"].get("mount_id")
        if type(mount_id) is not int or mount_id <= 0:
            return {**result, "state": "MOUNT_ID_UNVERIFIED"}
        base = "/mnt/" + _HA_BACKUP_DATASET
        rows = await _read("filesystem.listdir", [base, [], {
            "limit": 65, "order_by": ["name"], "select": ["name", "type"]}])
        if not isinstance(rows, list) or len(rows) >= 65:
            return {**result, "state": "INVENTORY_INCOMPLETE"}
        candidates = []
        seen = set()
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                return {**result, "state": "INVENTORY_INCOMPLETE"}
            name = row["name"]
            if not name.startswith("automatic_backup_"):
                continue
            match = _HA_BACKUP_PATTERN.fullmatch(name)
            if not match or name in seen or row.get("type") != "FILE":
                return {**result, "state": "AUTOMATIC_ARCHIVE_UNVERIFIED"}
            seen.add(name)
            local_stamp = datetime.strptime(match.group(1), "%Y-%m-%d_%H.%M")
            candidates.append((local_stamp, name))
        if not candidates:
            return {**result, "state": "NO_MATCHING_ARCHIVES"}
        if len(candidates) > 32:
            return {**result, "state": "INVENTORY_INCOMPLETE"}
        verified = []
        for stamp, name in sorted(candidates):
            path = base + "/" + name
            stat = await _read("filesystem.stat", [path])
            if (not isinstance(stat, dict) or stat.get("realpath") != path
                    or stat.get("type") != "FILE" or stat.get("is_mountpoint") is not False
                    or type(stat.get("mount_id")) is not int or stat["mount_id"] != mount_id
                    or type(stat.get("size")) is not int or stat["size"] <= 0
                    or type(stat.get("mtime")) not in (int, float)
                    or not math.isfinite(stat["mtime"]) or not 0 < stat["mtime"] <= now.timestamp()):
                return {**result, "state": "AUTOMATIC_ARCHIVE_UNVERIFIED"}
            verified.append((stamp, stat["size"], stat["mtime"]))
        # Reject a changed mount or inventory; no retry on unstable observations.
        after = await _dataset_root_stat(_HA_BACKUP_DATASET)
        if after["stat"].get("mount_id") != mount_id:
            return {**result, "state": "MOUNT_ID_UNVERIFIED"}
        again = await _read("filesystem.listdir", [base, [], {
            "limit": 65, "order_by": ["name"], "select": ["name", "type"]}])
        if again != rows:
            return {**result, "state": "INVENTORY_CHANGED"}
        latest_stamp = verified[-1][0]
        if sum(stamp == latest_stamp for stamp, _, _ in verified) != 1:
            return {**result, "state": "LATEST_ARCHIVE_AMBIGUOUS"}
        _, size, mtime = verified[-1]
        age = (now.timestamp() - mtime) / 3600
        return {**result, "state": "METADATA_VERIFIED", "archive_metadata_verified": True,
                "automatic_archive_count": len(verified),
                "distinct_filename_dates": len({stamp.date() for stamp, _, _ in verified}),
                "latest_filename_local_time": latest_stamp.isoformat(),
                "latest_mtime_utc": datetime.fromtimestamp(mtime, timezone.utc).isoformat(),
                "latest_bytes": size, "mtime_age_hours": round(age, 2),
                "mtime_fresh_within_36h": age <= 36}
    except (RuntimeError, ValueError, OSError, KeyError, TypeError, OverflowError):
        return {**result, "state": "UNAVAILABLE"}


async def _db_archive_evidence(app):
    from datetime import datetime, timezone
    if not isinstance(app, str) or app not in _DB_ARCHIVES:
        raise ValueError("Expected semaphore, romm, authentik or mealie.")
    directory, pattern = _DB_ARCHIVES[app]
    base = "/mnt/Backup/system/" + directory
    now = datetime.now(timezone.utc)
    result = {"app": app, "observed_at": now.isoformat(),
              "archive_metadata_verified": False, "fresh_within_36h": None,
              "checksum_verified": False, "restore_tested": False,
              "coverage": "Filename timestamp and private nonempty file metadata only; not dump integrity or scheduled execution proof."}
    try:
        await _dataset_root_stat("Backup/system")
        if not await _romm_stat(base, "DIRECTORY", True):
            return {**result, "state": "DIRECTORY_NOT_VERIFIED"}
        rows = await _read("filesystem.listdir", [base, [], {
            "limit": 501, "order_by": ["-name"], "select": ["name", "type"]}])
        if not isinstance(rows, list) or len(rows) >= 501 or any(
                not isinstance(row, dict) for row in rows):
            return {**result, "state": "INVENTORY_INCOMPLETE"}
        candidates = []
        for row in rows:
            stamp = _archive_timestamp(row.get("name"), pattern)
            if stamp is not None:
                candidates.append((stamp, row))
        if not candidates:
            return {**result, "state": "NO_MATCHING_ARCHIVES"}
        stamp, row = max(candidates, key=lambda item: item[0])
        if row.get("type") != "FILE" or stamp > now:
            return {**result, "state": "LATEST_ARCHIVE_NOT_VERIFIED"}
        path = base + "/" + row["name"]
        stat = await _read("filesystem.stat", [path])
        if (not isinstance(stat, dict) or stat.get("realpath") != path
                or stat.get("type") != "FILE" or stat.get("is_mountpoint") is not False
                or stat.get("uid") != 0 or stat.get("acl") is not False
                or type(stat.get("mode")) is not int or stat["mode"] & 0o077
                or not stat["mode"] & 0o400 or type(stat.get("size")) is not int
                or stat["size"] <= 0):
            return {**result, "state": "LATEST_ARCHIVE_NOT_VERIFIED"}
        age = (now - stamp).total_seconds() / 3600
        return {**result, "state": "METADATA_VERIFIED", "archive_metadata_verified": True,
                "matching_archive_count": len(candidates), "latest_archive_utc": stamp.isoformat(),
                "latest_bytes": stat["size"], "age_hours": round(age, 2),
                "fresh_within_36h": age <= 36}
    except (RuntimeError, ValueError, OSError):
        return {**result, "state": "UNAVAILABLE"}





_RESTORE_ROOT = "/mnt/Backup/system/database-restore-evidence"
_RESTORE_STAMP = r"[0-9]{8}T[0-9]{12}Z"
_RESTORE_STATES = ("RESTORE_VERIFIED", "MEMORY_PREFLIGHT_BLOCKED", "RESTORE_FAILED",
                   "HELPER_FAILED", "INVALID_RESULT", "SCRATCH_PRESENT")
_RESTORE_MARKER = re.compile(
    r"(semaphore|romm|authentik|mealie)--(latest|last-success)--("
    + "|".join(_RESTORE_STATES) + r")--(" + _RESTORE_STAMP
    + r")--(" + _RESTORE_STAMP + r"|none)\.evidence")


def _restore_marker_parse(name, now):
    from datetime import datetime, timezone
    match = _RESTORE_MARKER.fullmatch(name) if isinstance(name, str) else None
    if not match:
        raise ValueError("Unrecognized restore evidence marker.")
    app, slot, state, checked, archive = match.groups()
    def parse(value):
        return datetime.strptime(value, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
    checked = parse(checked)
    archive = None if archive == "none" else parse(archive)
    if (checked > now or (state == "RESTORE_VERIFIED") != (archive is not None)
            or (archive is not None and archive > checked)
            or (slot == "last-success" and state != "RESTORE_VERIFIED")):
        raise ValueError("Inconsistent restore marker.")
    return app, slot, {"state": state, "checked_at_utc": checked.isoformat(),
                       "archive_utc": archive.isoformat() if archive else None,
                       "age_hours": round((now - checked).total_seconds() / 3600, 2)}


def _restore_private_stat(row, path, mount_id, kind, size=None):
    if (not isinstance(row, dict) or row.get("realpath") != path
            or row.get("type") != kind or row.get("is_mountpoint") is not False
            or row.get("uid") != 0 or row.get("acl") is not False
            or row.get("mount_id") != mount_id or type(row.get("mode")) is not int
            or row["mode"] & 0o077 or row["mode"] & (0o700 if kind == "DIRECTORY" else 0o600)
            != (0o700 if kind == "DIRECTORY" else 0o600)):
        raise ValueError("Private restore evidence metadata not verified.")
    if kind == "FILE" and (row.get("nlink") != 1 or type(row.get("size")) is not int
            or not 0 < row["size"] <= 16384 or (size is not None and row["size"] != size)
            or type(row.get("mtime")) not in (int, float) or not math.isfinite(row["mtime"])):
        raise ValueError("Invalid restore evidence file metadata.")
    return row


async def _db_restore_evidence(app):
    from datetime import datetime, timezone
    if not isinstance(app, str) or app not in _DB_ARCHIVES:
        raise ValueError("Expected semaphore, romm, authentik or mealie.")
    now = datetime.now(timezone.utc)
    base = {"app": app, "observed_at": now.isoformat(), "evidence_metadata_verified": False,
            "latest_attempt": None, "last_success": None, "last_success_within_8d": None,
            "scheduled_execution_verified": False, "application_tested": False,
            "grants_tested": False,
            "coverage": "Owner-run restore result markers and matching private report metadata only; no file contents or independently executed restore."}
    try:
        async with asyncio.timeout(45):
            await _dataset_root_stat("Backup/system")
            root = await _read("filesystem.stat", ["/mnt/Backup/system"])
            if (not isinstance(root, dict) or root.get("realpath") != "/mnt/Backup/system"
                    or root.get("is_mountpoint") is not True
                    or type(root.get("mount_id")) is not int):
                raise ValueError("Backup mount not verified.")
            mount_id = root["mount_id"]
            markers = _RESTORE_ROOT + "/markers"
            for path in (_RESTORE_ROOT, markers):
                _restore_private_stat(await _read("filesystem.stat", [path]), path, mount_id, "DIRECTORY")
            async def listing():
                rows = await _read("filesystem.listdir", [markers, [], {"limit": 17, "select": ["name", "type"]}])
                if not isinstance(rows, list) or len(rows) >= 17:
                    raise ValueError("Marker inventory incomplete.")
                names = {}
                for row in rows:
                    if not isinstance(row, dict) or row.get("type") != "FILE":
                        raise ValueError("Unexpected marker entry.")
                    name = row.get("name")
                    owner, slot, record = _restore_marker_parse(name, now)
                    key = owner, slot
                    if key in names:
                        raise ValueError("Duplicate evidence slot.")
                    names[key] = (name, record)
                return names
            before = await listing()
            found = {}
            for slot in ("latest", "last-success"):
                pair = before.get((app, slot))
                if pair is None:
                    continue
                name, record = pair
                path = markers + "/" + name
                mark = _restore_private_stat(await _read("filesystem.stat", [path]), path, mount_id, "FILE", 2)
                report = _RESTORE_ROOT + "/" + app + "-" + slot + ".json"
                info = _restore_private_stat(await _read("filesystem.stat", [report]), report, mount_id, "FILE")
                if mark["mtime"] != info["mtime"]:
                    raise ValueError("Marker/report publication mismatch.")
                found[slot] = record
            if await listing() != before:
                raise ValueError("Marker inventory changed during observation.")
            latest, success = found.get("latest"), found.get("last-success")
            if not latest:
                return {**base, "state": "NO_LATEST_EVIDENCE"}
            if (latest["state"] == "RESTORE_VERIFIED" and latest != success
                    or success and success["checked_at_utc"] > latest["checked_at_utc"]):
                raise ValueError("Latest and last success inconsistent.")
            return {**base, "state": "METADATA_VERIFIED", "evidence_metadata_verified": True,
                    "latest_attempt": latest, "last_success": success,
                    "last_success_within_8d": success["age_hours"] <= 192 if success else None}
    except (RuntimeError, ValueError, OSError, TimeoutError, WebSocketException):
        return {**base, "state": "UNAVAILABLE_OR_INCONSISTENT"}


# Reviewed maintenance profiles. No client-provided commands, cron IDs,
# paths, Compose, versions or digests; extend the registry through review.
_ROMM_ORIGINAL_IMAGE = "rommapp/romm:5.4.1@sha256:923a808be529a834a171b3e045821aeb7e2851f4b6fc9514076785b68a9142f6"
_ROMM_OLD_IMAGE = "rommapp/romm:5.5.1@sha256:9cf791699654b73f94de5bb4d2433561023f2038738e9b484fe531a54980264b"
_ROMM_NEW_IMAGE = "rommapp/romm:5.5.2@sha256:2a25d29b01e74189b6d64565a9a71ca4c5bd578a2acf45abdc13477599da7076"
_ROMM_DB_IMAGE = "mariadb:13.0.2@sha256:0231965d72f758adea93162ed7be119dfd49f14172c5754ed8c9d49b0f17bbc6"
_MAINT_DIR = Path("/data")
_MAINT_LOCK = asyncio.Lock()
_MAINT_TERMINAL = {"SUCCESS", "FAILED", "ABORTED"}


def _maintenance_enabled(profile):
    if profile != "romm":
        raise ValueError("Unknown reviewed maintenance profile.")
    return (os.getenv("TRUENAS_ADMIN_ENABLED") == "true" and
            profile in {x.strip() for x in os.getenv("TRUENAS_MAINTENANCE_PROFILES", "").split(",")})


def _maintenance_gate(profile, confirmation, expected):
    if not _maintenance_enabled(profile):
        raise ValueError("Reviewed maintenance profile not enabled.")
    _write_credentials()
    if confirmation != expected:
        raise ValueError("Exact maintenance confirmation required.")


def _maintenance_profiles():
    return {"items": [{"profile": "romm", "enabled": _maintenance_enabled("romm"),
                       "source_image": _ROMM_OLD_IMAGE, "target_image": _ROMM_NEW_IMAGE,
                       "database_image": _ROMM_DB_IMAGE,
                       "backup_confirmation": "backup:romm:5.5.2",
                       "update_confirmation": "update:romm:5.5.1:5.5.2"}],
            "coverage": "Reviewed immutable maintenance targets; enabled is not execution readiness."}


def _utc_now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc)


def _utc_parse(value):
    from datetime import datetime, timezone
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.astimezone(timezone.utc) if stamp.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _maint_path(operation):
    if operation not in ("backup", "update"):
        raise ValueError("Unknown maintenance operation.")
    return _MAINT_DIR / ("romm-maintenance-552-" + operation + ".json")


def _maint_record(operation, *, legacy=False):
    path = (_MAINT_DIR / ("romm-maintenance-" + operation + ".json")) if legacy else _maint_path(operation)
    if not path.exists() and not path.is_symlink():
        return None
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 16384:
            raise ValueError()
        record = json.loads(path.read_text(encoding="utf-8"))
        expected = "cronjob.run" if operation == "backup" else "app.update"
        if (not isinstance(record, dict) or record.get("profile") != "romm"
                or record.get("operation") != operation or record.get("method") != expected
                or _utc_parse(record.get("submitted_at")) is None
                or (operation == "backup" and (type(record.get("target")) is not int or record["target"] < 1))
                or (operation == "update" and record.get("target") != "romm")
                or (record.get("terminal_state") is not None and record["terminal_state"] not in _MAINT_TERMINAL)
                or (record.get("terminal_state") is not None and record.get("job_id") is None)
                or (record.get("job_id") is not None and
                    (type(record["job_id"]) is not int or record["job_id"] < 1))):
            raise ValueError()
        return record
    except (OSError, ValueError, TypeError):
        raise RuntimeError("Maintenance receipt invalid; inspect locally before retry.") from None



def _prior_romm_release_clear():
    # Preserve previous release receipts; never ignore an ambiguous or failed
    # operation just because a new release has a different receipt filename.
    try:
        for operation in ("backup", "update"):
            record = _maint_record(operation, legacy=True)
            if record is not None and record.get("terminal_state") != "SUCCESS":
                return False
        return True
    except (RuntimeError, ValueError, OSError):
        return False


def _maint_save(operation, record):
    # Atomic durable receipt, written before submission and immediately
    # after receiving the job ID. Unknown outcomes never automatically replay.
    path = _maint_path(operation)
    tmp = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        raise RuntimeError("Cannot persist maintenance receipt; inspect before retry.") from None
    finally:
        tmp.unlink(missing_ok=True)


async def _maintenance_job(record):
    if record is None:
        return {"state": "NOT_STARTED"}
    jid = record.get("job_id")
    if jid is None:
        return {"state": "SUBMISSION_UNKNOWN", "submitted_at": record["submitted_at"]}
    if record.get("terminal_state") in _MAINT_TERMINAL:
        return {"job_id": jid, "state": record["terminal_state"],
                "submitted_at": record["submitted_at"], "recorded_terminal": True}
    # Job visibility can depend on credentials; use the same admin identity,
    # never return raw job arguments, exception strings or result payloads.
    try:
        async with asyncio.timeout(20):
            async with _ADMIN_SESSION.use(_write_credentials()) as session:
                rows = await session.call("core.get_jobs", [[["id", "=", jid]], {"limit": 2}])
    except (RuntimeError, ValueError, TimeoutError, OSError, WebSocketException):
        return {"job_id": jid, "state": "UNAVAILABLE", "submitted_at": record["submitted_at"]}
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return {"job_id": jid, "state": "UNKNOWN", "submitted_at": record["submitted_at"]}
    row = rows[0]
    args = row.get("arguments")
    if (row.get("id") != jid or row.get("method") != record["method"]
            or not isinstance(args, list) or not args or args[0] != record["target"]):
        return {"job_id": jid, "state": "IDENTITY_UNVERIFIED", "submitted_at": record["submitted_at"]}
    # TrueNAS returns a serialized datetime or JSON extended $date object.
    # Refuse to identify an older/reused job ID after a host restart.
    def job_time(value):
        from datetime import datetime, timezone
        if isinstance(value, dict):
            value = value.get("$date")
            if type(value) in (int, float):
                try:
                    return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
                except (ValueError, OverflowError, OSError):
                    return None
        return _utc_parse(value)
    started = job_time(row.get("time_started"))
    submitted = _utc_parse(record["submitted_at"])
    if started is not None and (started - submitted).total_seconds() < -5:
        return {"job_id": jid, "state": "IDENTITY_UNVERIFIED", "submitted_at": record["submitted_at"]}
    state = row.get("state")
    if state not in ("WAITING", "RUNNING", "SUCCESS", "FAILED", "ABORTED"):
        state = "UNKNOWN"
    if state in _MAINT_TERMINAL and started is None:
        state = "IDENTITY_UNVERIFIED"
    if state in _MAINT_TERMINAL and record.get("operation") in ("backup", "update"):
        operation = record["operation"]
        current = _maint_record(operation)
        if current == record:
            _maint_save(operation, {**record, "terminal_state": state})
    progress = row.get("progress")
    percent = progress.get("percent") if isinstance(progress, dict) else None
    return {"job_id": jid, "state": state, "submitted_at": record["submitted_at"],
            "percent": percent if type(percent) in (int, float) and 0 <= percent <= 100 else None}


class _BackupPreflightError(RuntimeError):
    """Fixed diagnostic code; never contains upstream data."""


# The existing production helper was installed here during migration.
# Accept its original command and an isolated-Python variant only.
_ROMM_BACKUP_HELPER = "/mnt/USB_Storage_Space/appdata/backup-runner/romm_db_backup.py"


async def _safe_romm_backup_job():
    rows = await _read("cronjob.query", [[], {"limit": 101}])
    if not isinstance(rows, list) or len(rows) >= 101:
        raise _BackupPreflightError("CRON_INVENTORY_INCOMPLETE")
    commands = {"/usr/bin/python3 " + _ROMM_BACKUP_HELPER + " backup",
                "/usr/bin/python3 -I " + _ROMM_BACKUP_HELPER + " backup"}
    matches = [row for row in rows if isinstance(row, dict)
               and row.get("user") == "root" and row.get("enabled") is True
               and isinstance(row.get("command"), str) and row["command"] in commands
               and type(row.get("id")) is int and row["id"] > 0]
    if not matches:
        raise _BackupPreflightError("REVIEWED_ENABLED_ROOT_CRON_NOT_FOUND")
    if len(matches) != 1:
        raise _BackupPreflightError("MULTIPLE_MATCHING_CRON_JOBS")
    path = Path(_ROMM_BACKUP_HELPER)
    # Verify every ancestor and the script itself; don't accept a script
    # at arbitrary locations, links, writable ancestors or extended ACLs.
    for item in (path, *path.parents):
        try:
            info = await _read("filesystem.stat", [str(item)])
        except (RuntimeError, ValueError, OSError):
            raise _BackupPreflightError("HELPER_METADATA_UNAVAILABLE" if item == path
                                        else "ANCESTOR_METADATA_UNAVAILABLE") from None
        if (not isinstance(info, dict) or info.get("realpath") != str(item)
                or info.get("uid") != 0 or info.get("acl") is not False
                or type(info.get("mode")) is not int or info["mode"] & 0o022
                or info.get("type") != ("FILE" if item == path else "DIRECTORY")
                or (item == path and (info.get("is_mountpoint") is not False
                    or type(info.get("size")) is not int or info["size"] <= 0))):
            raise _BackupPreflightError("UNSAFE_HELPER_METADATA" if item == path
                                        else "UNSAFE_ANCESTOR_METADATA")
    return matches[0]["id"], matches[0]["command"]


async def _maintenance_backup_evidence(record, status=None):
    status = status if status is not None else await _maintenance_job(record)
    evidence = await _db_archive_evidence("romm")
    stamp = _utc_parse(evidence.get("latest_archive_utc"))
    submitted = _utc_parse(record.get("submitted_at")) if record else None
    fresh = bool(status.get("state") == "SUCCESS" and evidence.get("archive_metadata_verified") is True
                 and stamp is not None and submitted is not None
                 and submitted <= stamp <= _utc_now()
                 and (_utc_now() - stamp).total_seconds() <= 7200)
    return {"job": status, "archive": evidence, "new_archive_within_2h": fresh}


async def _maintenance_backup_preflight(profile):
    enabled = _maintenance_enabled(profile)
    prior = _maint_record("backup")
    status = await _maintenance_job(prior)
    checks = {"prior_release_clear": _prior_romm_release_clear(),
              "prior_attempt_clear": prior is None or status.get("state") == "SUCCESS",
              "reviewed_cron": False, "database_running": False}
    job_id = None
    cron_diagnostic = "VERIFIED"
    try:
        job_id, _ = await _safe_romm_backup_job()
        checks["reviewed_cron"] = True
    except _BackupPreflightError as exc:
        cron_diagnostic = str(exc)
    except (ValueError, RuntimeError, OSError):
        cron_diagnostic = "CRON_QUERY_UNAVAILABLE"
    try:
        app = await _installed_app("romm")
        details = app.get("active_workloads", {}).get("container_details", [])
        db = [x for x in details if isinstance(x, dict) and x.get("service_name") == "romm-db"]
        checks["database_running"] = (len(db) == 1 and db[0].get("image") == _ROMM_DB_IMAGE
                                      and db[0].get("state") == "running")
    except (ValueError, RuntimeError, OSError, AttributeError):
        pass
    return {"profile": profile, "enabled": enabled, "checks": checks, "cron_id": job_id,
            "previous_job": status, "preflight_passed": all(checks.values()),
            "cron_diagnostic": cron_diagnostic,
            "confirmation": "backup:romm:5.5.2",
            "coverage": "Protected existing helper command and image metadata, not installed script byte verification or restore test."}


async def _maintenance_submit(operation, record, params):
    _maint_save(operation, record)
    # Only fixed call sites invoke this function. No generic job submission
    # is exposed; neither ambiguous network errors nor failures are replayed.
    method = {"backup": "cronjob.run", "update": "app.update"}[operation]
    if record.get("method") != method or record.get("profile") != "romm":
        raise ValueError("Unexpected reviewed maintenance operation.")
    result = await _admin_exchange(method, params)
    if type(result) is not int or result < 1:
        raise RuntimeError("Unexpected maintenance job response; inspect receipt before retry.")
    record["job_id"] = result
    _maint_save(operation, record)
    return {"profile": "romm", "operation": operation, "job_id": result,
            "state": "SUBMITTED", "coverage": "Accepted job only; use maintenance status to verify completion."}


async def _maintenance_run_backup(profile, confirmation):
    _maintenance_gate(profile, confirmation, "backup:romm:5.5.2")
    async with _MAINT_LOCK:
        # Do not start a backup while a prior upgrade is unverified.
        update = _maint_record("update")
        if update is not None and (await _maintenance_job(update)).get("state") != "SUCCESS":
            raise ValueError("Prior update unresolved; inspect before starting another backup.")
        preflight = await _maintenance_backup_preflight(profile)
        if not preflight["preflight_passed"]:
            raise ValueError("Backup preflight incomplete.")
        job_id, _ = await _safe_romm_backup_job()
        if job_id != preflight["cron_id"]:
            raise ValueError("Reviewed cron changed during preflight.")
        record = {"profile": profile, "operation": "backup", "method": "cronjob.run",
                  "target": job_id, "submitted_at": _utc_now().isoformat(), "job_id": None}
        return await _maintenance_submit("backup", record, [job_id, True])


async def _romm_update_config():
    # Compare the full installed Compose privately against the original
    # immutable reviewed definition. Refuse configuration drift rather than
    # reconstruct a deployment from partial metadata or return its secrets.
    import yaml
    rows = await _read("app.query", [[["id", "=", "romm"]], {"limit": 2,
        "extra": {"retrieve_config": True, "include_app_schema": False}}])
    if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
            or rows[0].get("id") != "romm" or rows[0].get("custom_app") is not True
            or rows[0].get("state") != "RUNNING"):
        raise ValueError("Expected existing running custom RomM app.")
    app = rows[0]
    template = await _pinned_compose(_ROMM_REV, _ROMM_BLOB, "stacks/romm-truenas/docker-compose.yml")
    try:
        expected = yaml.safe_load(_render_romm(template, _catalog_bind()))
    except (yaml.YAMLError, ValueError):
        raise RuntimeError("Reviewed Compose could not be parsed.") from None
    if (not isinstance(expected, dict)
            or expected.get("services", {}).get("romm", {}).get("image") != _ROMM_ORIGINAL_IMAGE
            or expected.get("services", {}).get("romm-db", {}).get("image") != _ROMM_DB_IMAGE):
        raise ValueError("Original reviewed Compose differs from expected source; no update submitted.")
    # The previous reviewed upgrade changed only this application image.
    expected["services"]["romm"]["image"] = _ROMM_OLD_IMAGE
    if app.get("config") != expected:
        raise ValueError("Installed Compose differs from reviewed source; no update submitted.")
    details = app.get("active_workloads", {}).get("container_details")
    if not isinstance(details, list) or len(details) != 2 or any(not isinstance(x, dict) for x in details):
        raise ValueError("Unexpected runtime services.")
    runtime = {x.get("service_name"): x for x in details}
    if set(runtime) != {"romm", "romm-db"}:
        raise ValueError("Unexpected runtime services.")
    for service, image in (("romm", _ROMM_OLD_IMAGE), ("romm-db", _ROMM_DB_IMAGE)):
        row = runtime[service]
        if row.get("image") != image or row.get("state") != "running":
            raise ValueError("Runtime image or state differs from reviewed source.")
        mounts = row.get("volume_mounts")
        if not isinstance(mounts, list) or any(not isinstance(x, dict) for x in mounts):
            raise ValueError("Runtime mount inventory unavailable.")
        actual = {(x.get("source"), x.get("destination")) for x in mounts if x.get("type") == "bind"}
        intended = {(x["source"], x["target"]) for x in expected["services"][service]["volumes"]}
        if actual != intended or any(x.get("type") not in ("bind", "volume")
                or (x.get("type") == "volume" and (service != "romm" or x.get("destination") != "/romm"))
                for x in mounts):
            raise ValueError("Runtime mounts differ from reviewed source.")
    # Construct the update from reviewed config, not arbitrary live config.
    # Only the one pinned image field is changed; MariaDB and all host paths,
    # bind address, env_file definitions and network settings are identical.
    expected["services"]["romm"]["image"] = _ROMM_NEW_IMAGE
    return expected


def _romm_snapshot_datasets():
    return (_ROMM_ROOT, *(_ROMM_ROOT + "/" + child for child in _ROMM_CHILDREN), _QBIT_ROOT)


async def _maintenance_update_preflight(profile):
    enabled = _maintenance_enabled(profile)
    previous = _maint_record("update")
    backup = await _maintenance_backup_evidence(_maint_record("backup"))
    checks = {"prior_release_clear": _prior_romm_release_clear(), "no_prior_update": previous is None, "fresh_completed_backup": backup["new_archive_within_2h"],
              "exact_compose_and_runtime": False, "snapshot_datasets_accessible": False}
    try:
        await _romm_update_config()
        checks["exact_compose_and_runtime"] = True
    except (ValueError, RuntimeError, OSError, AttributeError, KeyError, TypeError):
        pass
    try:
        for dataset in _romm_snapshot_datasets():
            await _exact_dataset(dataset)
        checks["snapshot_datasets_accessible"] = True
    except (ValueError, RuntimeError, OSError):
        pass
    return {"profile": profile, "enabled": enabled, "checks": checks,
            "backup": backup, "source_image": _ROMM_OLD_IMAGE, "target_image": _ROMM_NEW_IMAGE,
            "database_image": _ROMM_DB_IMAGE, "preflight_passed": all(checks.values()),
            "confirmation": "update:romm:5.5.1:5.5.2",
            "coverage": "Readiness only; private env/config migration compatibility and restore testing require separate verification. TrueNAS may recreate the unchanged database container."}


async def _maintenance_snapshot(dataset, name):
    if dataset not in _romm_snapshot_datasets() or not re.fullmatch(r"before-romm-552-[0-9]{8}T[0-9]{12}Z", name):
        raise ValueError("Unreviewed maintenance snapshot target.")
    await _exact_dataset(dataset)
    ident = dataset + "@" + name
    result = await _admin_rpc("pool.snapshot.create", [{"dataset": dataset, "name": name, "recursive": False}])
    rows = await _read("pool.snapshot.query", [[["id", "=", ident]], {"limit": 2}])
    if (not isinstance(result, dict) or result.get("id") != ident or not isinstance(rows, list)
            or len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("id") != ident):
        raise RuntimeError("Pre-upgrade snapshot not verified.")
    return ident


async def _maintenance_update(profile, confirmation, release_config_reviewed=False):
    _maintenance_gate(profile, confirmation, "update:romm:5.5.1:5.5.2")
    if release_config_reviewed is not True:
        raise ValueError("Review upstream 5.5.2 release and private configuration before submitting.")
    async with _MAINT_LOCK:
        preflight = await _maintenance_update_preflight(profile)
        if not preflight["preflight_passed"]:
            raise ValueError("Update preflight incomplete.")
        # Persistent fence covers snapshot preparation as well as submission.
        stamp = _utc_now()
        record = {"profile": profile, "operation": "update", "method": "app.update",
                  "target": "romm", "submitted_at": stamp.isoformat(), "job_id": None,
                  "snapshots": []}
        _maint_save("update", record)
        name = "before-romm-552-" + stamp.strftime("%Y%m%dT%H%M%S%fZ")
        for dataset in _romm_snapshot_datasets():
            record["snapshots"].append(await _maintenance_snapshot(dataset, name))
            _maint_save("update", record)
        config = await _romm_update_config()
        if not (await _maintenance_backup_evidence(_maint_record("backup")))["new_archive_within_2h"]:
            raise ValueError("Backup evidence changed before update.")
        record["submitted_at"] = _utc_now().isoformat()
        return await _maintenance_submit("update", record, ["romm", {"custom_compose_config": config}])


async def _maintenance_status(profile):
    _maintenance_enabled(profile)
    backup = _maint_record("backup")
    update = _maint_record("update")
    result = {"profile": profile, "backup": await _maintenance_backup_evidence(backup),
              "update": await _maintenance_job(update),
              "snapshot_count": len(update.get("snapshots", [])) if update else 0,
              "coverage": "Tracked jobs and runtime image evidence; no raw logs, restore or application functional proof."}
    try:
        runtime = await _app_containers("romm")
        rows = runtime.get("items", [])
        result["runtime"] = [{"service": x.get("service_name"), "image": x.get("image"),
                              "state": x.get("state")} for x in rows if isinstance(x, dict)
                             and x.get("service_name") in ("romm", "romm-db")]
        result["target_running"] = (len(rows) == 2 and
            {(x.get("service"), x.get("image"), x.get("state")) for x in result["runtime"]} ==
            {("romm", _ROMM_NEW_IMAGE, "running"), ("romm-db", _ROMM_DB_IMAGE, "running")})
    except (RuntimeError, ValueError, OSError):
        result["target_running"] = None
    return result


def _vm_device_projection(raw, vm_id):
    if not isinstance(raw, list) or len(raw) != 1 or not isinstance(raw[0], dict) or raw[0].get("id") != vm_id:
        raise RuntimeError("VM not found or unexpected inventory.")
    devices = raw[0].get("devices")
    if not isinstance(devices, list):
        raise RuntimeError("VM device inventory not reported.")
    items = []
    for dev in devices[:128]:
        if not isinstance(dev, dict) or not isinstance(dev.get("attributes"), dict):
            continue
        attrs = dev["attributes"]
        kind = attrs.get("dtype")
        if kind not in ("NIC", "USB", "DISK", "RAW", "CDROM", "DISPLAY", "PCI"):
            kind = "UNKNOWN"
        item = {"type": kind}
        if kind == "NIC":
            attach = attrs.get("nic_attach")
            item.update({"model": attrs.get("type") if attrs.get("type") in ("E1000", "VIRTIO") else None,
                         "host_interface": attach if isinstance(attach, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,32}", attach) else None,
                         "trust_guest_rx_filters": attrs.get("trust_guest_rx_filters") if type(attrs.get("trust_guest_rx_filters")) is bool else None})
        if kind == "USB":
            controller = attrs.get("controller_type")
            item["controller_type"] = controller if controller in ("piix3-uhci", "piix4-uhci", "ehci", "ich9-ehci1", "pci-ohci", "nec-xhci", "qemu-xhci") else None
            usb = attrs.get("usb")
            for key in ("vendor_id", "product_id"):
                value = usb.get(key) if isinstance(usb, dict) else None
                item[key] = value if isinstance(value, str) and re.fullmatch(r"0x[0-9a-fA-F]{4}", value) else None
        items.append(item)
    return {"vm_id": vm_id, "items": items, "truncated": len(devices) > 128,
            "coverage": "Configured device types and selected NIC/USB attributes; not runtime libvirt XML or packet delivery. No paths, MACs or display credentials."}


def register(mcp):
    @mcp.tool
    async def truenas_system_info():
        """Read TrueNAS version, CPU, memory capacity, uptime and load averages."""
        return _fields(await _read("system.info"), (
            "version", "hostname", "physmem", "model", "cores", "physical_cores",
            "loadavg", "uptime", "uptime_seconds", "boottime", "ecc_memory"))

    @mcp.tool
    async def truenas_health(limit: int = 100):
        """List alert metadata and severity; omit potentially sensitive alert arguments and free text."""
        return _rows(await _read("alert.list"),
                     ("uuid", "source", "klass", "level", "datetime", "last_occurrence", "dismissed"), limit)

    @mcp.tool
    async def truenas_disks(limit: int = 100, offset: int = 0):
        """Read physical disk inventory. This is not a full SMART test or temperature check."""
        return await _query("disk.query", ("name", "devname", "identifier", "model",
            "serial", "size", "type", "bus", "rotationrate", "pool", "expiretime"), limit, offset)

    @mcp.tool
    async def truenas_pools(limit: int = 50, offset: int = 0):
        """Read imported ZFS pool health, capacity, topology and reported scrub status."""
        return await _query("pool.query", (), limit, offset, transform=_pool)

    @mcp.tool
    async def truenas_datasets(limit: int = 100, offset: int = 0):
        """Read dataset paths, capacity, ZFS ACL type and encryption status; not per-file ACLs."""
        return await _query("pool.dataset.query", (), limit, offset,
            extra={"flat": True, "retrieve_user_props": False,
                   "properties": list(_DATASET_PROPERTIES)}, transform=_dataset)

    @mcp.tool
    async def truenas_snapshots(limit: int = 100, offset: int = 0):
        """Read snapshot inventory and selected properties; does not create or restore snapshots."""
        return await _query("pool.snapshot.query", (), limit, offset,
            extra={"properties": ["creation", "used", "referenced"]}, transform=_snapshot)

    @mcp.tool
    async def truenas_snapshot_summary():
        """Summarize snapshot counts, ages, reported used bytes and count alerts; bounded read-only inventory, no deletions."""
        return await _snapshot_summary()

    @mcp.tool
    async def truenas_shares(limit: int = 100, offset: int = 0):
        """Read NFS and SMB share paths and access configuration; no changes."""
        nfs = await _query("sharing.nfs.query", ("id", "path", "enabled", "ro",
            "networks", "hosts", "maproot_user", "maproot_group", "mapall_user",
            "mapall_group", "security", "locked"), limit, offset)
        smb = await _query("sharing.smb.query", ("id", "name", "path", "enabled",
            "ro", "browsable", "guestok", "hostsallow", "hostsdeny", "locked"), limit, offset)
        return {"nfs": nfs, "smb": smb}

    @mcp.tool
    async def truenas_apps(limit: int = 100, offset: int = 0):
        """Read installed apps, states, versions and update flags; exclude app configs and secrets."""
        return await _query("app.query", _APP_FIELDS, limit, offset,
            extra={"retrieve_config": False, "include_app_schema": False})

    @mcp.tool
    async def truenas_app_updates(limit: int = 100, offset: int = 0):
        """Read installed apps reporting an available version upgrade."""
        return await _query("app.query", _APP_FIELDS, limit, offset,
            extra={"retrieve_config": False, "include_app_schema": False},
            filters=[["upgrade_available", "=", True]])

    @mcp.tool
    async def truenas_image_updates(limit: int = 100, offset: int = 0):
        """Read local container images flagged for updates by TrueNAS; no pulls or changes."""
        return await _image_updates(limit, offset)

    @mcp.tool
    async def truenas_jobs(limit: int = 50, offset: int = 0):
        """Read session-visible jobs only. A read-only account may not see jobs owned by other sessions."""
        def job(row):
            out = _fields(row, ("id", "method", "state", "time_started", "time_finished", "abortable"))
            if isinstance(row.get("progress"), dict):
                out["progress"] = _fields(row["progress"], ("percent",))
            return out
        result = await _query("core.get_jobs", (), limit, offset, transform=job)
        result["coverage"] = "Session-visible jobs; an empty result is not proof no other jobs exist."
        return result

    @mcp.tool
    async def truenas_network(limit: int = 100, offset: int = 0):
        """Read network interfaces, link state and IP addresses; no network changes."""
        def iface(row):
            out = _fields(row, ("id", "name", "type", "ipv4_dhcp", "ipv6_auto", "mtu"))
            if isinstance(row.get("state"), dict):
                state = row["state"]
                out["state"] = _fields(state, ("link_state", "mtu", "active_media_type"))
                out["state"]["aliases"] = [_fields(a, ("type", "address", "netmask"))
                    for a in (state.get("aliases") or [])[:100] if isinstance(a, dict)]
            return out
        return await _query("interface.query", (), limit, offset, transform=iface)

    @mcp.tool
    async def truenas_vms(limit: int = 100, offset: int = 0):
        """Read configured virtual machines; exclude raw devices and credentials."""
        return await _query("vm.query", ("id", "name", "vcpus", "cores", "threads",
            "memory", "autostart"), limit, offset)

    @mcp.tool
    async def truenas_services(limit: int = 100, offset: int = 0):
        """Read TrueNAS service status and boot-enable flags."""
        return await _query("service.query", ("id", "service", "state", "enable"), limit, offset)

    @mcp.tool
    async def truenas_disk_temperatures():
        """Read current reported drive temperatures in Celsius; no SMART test or polling override."""
        return await _temperatures()

    @mcp.tool
    async def truenas_backup_status(limit: int = 50, offset: int = 0):
        """Read periodic snapshots, replication, cloud sync, cloud backup and rsync schedules and reported state. No raw credentials or scripts; not restore verification."""
        groups = ("pool.snapshottask.query", "replication.query", "cloudsync.query",
                  "cloud_backup.query", "rsynctask.query")
        values = await asyncio.gather(*(_task_group(m, limit, offset) for m in groups))
        return {"snapshot_tasks": values[0], "replication": values[1],
                "cloud_sync": values[2], "cloud_backup": values[3], "rsync": values[4],
                "coverage": "Configuration and reported task state, not independent backup or restore proof."}

    @mcp.tool
    async def truenas_scrub_status(limit: int = 50, offset: int = 0):
        """Read configured scrub schedules and the imported pools' reported scan state. Does not start a scrub."""
        schedules, pools = await asyncio.gather(
            _task_group("pool.scrub.query", limit, offset),
            _query("pool.query", (), limit, offset, transform=_pool))
        return {"schedules": schedules, "pools": pools}

    @mcp.tool
    async def truenas_performance(metric: str = "cpu", identifier: str | None = None, hours: int = 2):
        """Read bounded historical TrueNAS reporting aggregates: cpu, cputemp, load, memory, arcsize, arcrate, arcactualrate, processes, uptime; disk, disktemp or interface with an exact inventoried identifier. 1–24 hours."""
        return await _reporting_metric(metric, identifier, hours)

    @mcp.tool
    async def truenas_importable_pools():
        """Run a bounded read-only pool discovery scan. Does not import any pool. Use on demand, not continuous health polling."""
        return _rows(await _read("pool.import_find"), ("name", "guid", "status", "hostname"), 50)

    @mcp.tool
    async def truenas_system_updates():
        """Read OS update status and offered version. Does not download, install or reboot."""
        return _update_projection(await _read("update.status"))

    @mcp.tool
    async def truenas_ups_status(hours: int = 2):
        """Read recent UPS charge, runtime and load graphs when UPS telemetry is configured. No control actions."""
        services = await _read("service.query", [[["service", "=", "ups"]], {"limit": 1}])
        if not isinstance(services, list):
            raise RuntimeError("Unexpected UPS service response.")
        service = _fields(services[0], ("state", "enable")) if services else None
        if not service or service.get("state") != "RUNNING":
            return {"service": service, "coverage": "UPS service not reported running; telemetry not queried."}
        result = await _metric_graphs([{"name": name, "identifier": None}
                                      for name in ("upscharge", "upsruntime", "upsload")], hours)
        return {"service": service, "reporting": result}

    @mcp.tool
    async def truenas_vm_devices(vm_id: int):
        """Read one VM's configured device types and safe NIC/USB attributes; no passwords or paths."""
        if type(vm_id) is not int or vm_id < 1:
            raise ValueError("Positive VM ID required.")
        # vm.query already includes devices; reuse the existing read method and role.
        result = await _read("vm.query", [[["id", "=", vm_id]], {"limit": 1}])
        return _vm_device_projection(result, vm_id)

    @mcp.tool
    async def truenas_vm_status(vm_id: int):
        """Read one VM's actual reported runtime state and PID, not memory or CPU usage."""
        if type(vm_id) is not int or vm_id < 1:
            raise ValueError("Positive VM ID required.")
        return _fields(await _read("vm.status", [vm_id]), ("state", "pid", "domain_state"))

    @mcp.tool
    async def truenas_nfs_client_count():
        """Read reported connected NFS client count; does not prove client mount correctness."""
        result = await _read("nfs.client_count")
        if type(result) is not int or result < 0:
            raise RuntimeError("Unexpected NFS client count.")
        return {"client_count": result}

    @mcp.tool
    async def truenas_cron_jobs(limit: int = 50, offset: int = 0):
        """Read cron schedule metadata without shell commands, descriptions or credentials. Does not run a job."""
        result = await _query("cronjob.query", (), limit, offset, transform=_cron_projection)
        result["coverage"] = "Schedule configuration only; not execution history or proof of successful backups."
        return result

    @mcp.tool
    async def truenas_cron_history(limit: int = 50, offset: int = 0):
        """Read session-visible cronjob.run job metadata. Does not read system journal or prove scheduled execution."""
        result = await _query("core.get_jobs",
            ("id", "method", "state", "time_started", "time_finished"), limit, offset,
            filters=[["method", "=", "cronjob.run"]], order_by=["-id"])
        result["coverage"] = "Session-visible middleware jobs only; ordinary cron execution may not appear."
        return result

    @mcp.tool
    async def truenas_dataset_root_stat(dataset: str):
        """Inspect exact inventoried dataset root mountpoint, numeric owner, mode and ACL presence. No arbitrary paths or file contents."""
        return await _dataset_root_stat(dataset)

    @mcp.tool
    async def truenas_app_containers(app_name: str, limit: int = 50):
        """Read service/container image and state for one installed application; no console or shell access."""
        return await _app_containers(app_name, limit)

    @mcp.tool
    async def truenas_app_host_resources():
        """Read app-reported used ports and selected GPU choices; unknown when unavailable. No raw GPU configuration or changes."""
        return await _app_host_resources()

    @mcp.tool
    async def truenas_plex_migration_preflight():
        """Read fixed Plex destination preflight only. Never establishes source config recovery or authorizes deployment."""
        return await _plex_migration_preflight()

    @mcp.tool
    async def truenas_network_configuration():
        """Read configured and effective default gateways and DNS servers. No writes or hosts/proxy settings."""
        row = await _read("network.configuration.config", [])
        keys = ("ipv4gateway", "ipv6gateway", "nameserver1", "nameserver2", "nameserver3")
        if not isinstance(row, dict):
            raise RuntimeError("Unexpected network configuration.")
        state = row.get("state")
        return {"configured": _fields(row, keys),
                "effective": _fields(state, keys) if isinstance(state, dict) else None,
                "coverage": "Reported network configuration and state only."}

    @mcp.tool
    async def truenas_routes():
        """Read bounded reported routing table, without changing routes."""
        raw = await _read("route.system_routes", [])
        return _rows(raw, ("network", "netmask", "gateway", "interface",
                          "table_id", "scope", "preferred_source"), 200)

    @mcp.tool
    async def truenas_catalog_bind_choices():
        """Read actual catalog host IP choices; unknown if API unavailable."""
        return {"choices": await _app_bind_choices(), "coverage": "Catalog IP choices only, no network changes."}

    @mcp.tool
    async def truenas_app_mounts(app_name: str):
        """Read bounded runtime mounts; no raw config or credentials."""
        return await _app_mounts(app_name)

    @mcp.tool
    async def truenas_catalog_upgrade_preview(app_name: str, version: str):
        """Read exact catalog upgrade availability; no changes."""
        return await _upgrade_preview(app_name, version)

    @mcp.tool
    async def truenas_qbittorrent_preflight():
        """Read fixed fresh-install qBittorrent catalog readiness; no writes."""
        return await _qbit_preflight()

    @mcp.tool
    async def truenas_deploy_qbittorrent(confirmation: str):
        """Create only fixed community qBittorrent 1.4.24, backend-enabled and preflight-passed. Confirm create-fresh:qbittorrent:community:1.4.24 after owner checks. No replacement, migration, upgrade or arbitrary values."""
        return await _deploy_qbit(confirmation)

    @mcp.tool
    async def truenas_catalog_profiles():
        """List reviewed catalog creation profiles, exact versions and backend enablement."""
        return _catalog_profiles()

    @mcp.tool
    async def truenas_catalog_preflight(profile: str):
        """Read destination readiness for one reviewed profile. No writes."""
        return await _catalog_preflight(profile)

    @mcp.tool
    async def truenas_catalog_create(profile: str, confirmation: str):
        """Create a backend-enabled reviewed catalog profile after owner checks and live preflight. Exact confirmation from catalog_profiles required. No arbitrary values, upgrade, overwrite or deletion."""
        return await _catalog_create(profile, confirmation)

    @mcp.tool
    async def truenas_catalog_apps(name: str | None = None, limit: int = 50, offset: int = 0):
        """Read available catalog app names, trains and versions; optional exact name. Does not install apps."""
        if name is not None and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name):
            raise ValueError("Invalid catalog application name.")
        return await _query("app.available", ("name", "title", "train",
            "latest_version", "latest_app_version", "latest_human_version", "healthy"),
            limit, offset, filters=[["name", "=", name]] if name else [])

    @mcp.tool
    async def truenas_create_dataset(name: str, confirmation: str):
        """Create one explicitly enabled filesystem dataset. Confirm exact full name; no ancestors, ACL edits, volumes or deletion."""
        return await _create_dataset(name, confirmation)

    @mcp.tool
    async def truenas_create_snapshot(dataset: str, name: str, confirmation: str):
        """Create one nonrecursive snapshot of an enabled dataset. Confirm exact dataset@snapshot. No deletion or rollback."""
        return await _create_snapshot(dataset, name, confirmation)

    @mcp.tool
    async def truenas_set_app_state(name: str, action: str, confirmation: str):
        """Start or stop one enabled non-management application. Confirm start:name or stop:name. No redeploy, restart or delete."""
        return await _set_app_state(name, action, confirmation)

    @mcp.tool
    async def truenas_directory_entries(dataset: str, relative_dir: str = "", limit: int = 50, offset: int = 0):
        """List bounded metadata for one directory on an explicitly enabled dataset; no content, symlink traversal or nested mounts."""
        return await _directory_entries(dataset, relative_dir, limit, offset)

    @mcp.tool
    async def truenas_directory_acl(dataset: str, relative_dir: str = ""):
        """Read numeric owner and selected ACL entries for one verified directory on an enabled dataset. No permission changes."""
        return await _directory_acl(dataset, relative_dir)

    @mcp.tool
    async def truenas_deploy_semaphore(confirmation: str):
        """Create only the fixed approved Git-backed Semaphore app with private configured secrets; no arbitrary YAML, repo, revision, update or deletion. Confirm create:semaphore:f6bb37ba1eda27d2fa700bfabcd4ddc52e61f32a."""
        return await _deploy_semaphore(confirmation)

    @mcp.tool
    async def truenas_semaphore_deployment_status():
        """Read Semaphore runtime state and compare expected service images; never expose config, credentials or job arguments."""
        return await _semaphore_status()

    @mcp.tool
    async def truenas_romm_migration_preflight():
        """Read fixed custom RomM migration destination readiness, no secrets or writes."""
        return await _romm_preflight()

    @mcp.tool
    async def truenas_deploy_romm(confirmation: str):
        """Create only the fixed pinned RomM migration after owner checks and enabled backend preflight. No arbitrary YAML, paths, upgrades or replacement."""
        return await _deploy_romm(confirmation)

    @mcp.tool
    async def truenas_custom_profiles():
        """List reviewed immutable custom Compose profiles and enablement."""
        return _custom_profiles()

    @mcp.tool
    async def truenas_custom_preflight(profile: str):
        """Check one reviewed custom profile destination. No writes or secret output."""
        return await _custom_preflight(profile)

    @mcp.tool
    async def truenas_custom_create(profile: str, confirmation: str):
        """Create one backend-enabled reviewed profile; original per-app safeguards apply. No arbitrary Compose, upgrades or replacement."""
        return await _custom_create(profile, confirmation)

    @mcp.tool
    async def truenas_ha_backup_evidence():
        """Read fixed Home Assistant automatic backup metadata on independent Backup pool; no paths, contents, decryption or restore proof."""
        return await _ha_backup_evidence()

    @mcp.tool
    async def truenas_database_archive_evidence(app: str):
        """Check latest production Semaphore, RomM, Authentik or Mealie dump metadata and filename freshness on independent backup dataset. No contents, checksum or restore proof."""
        return await _db_archive_evidence(app)

    @mcp.tool
    async def truenas_database_restore_evidence(app: str):
        """Read fixed restore outcome and last success marker metadata for one supported app. No file contents or restore execution."""
        return await _db_restore_evidence(app)

    @mcp.tool
    async def truenas_maintenance_profiles():
        """List reviewed backup and pinned application update profiles and backend enablement."""
        return _maintenance_profiles()

    @mcp.tool
    async def truenas_maintenance_backup_preflight(profile: str):
        """Identify the existing protected reviewed backup helper, without exposing cron commands."""
        async with _MAINT_LOCK:
            return await _maintenance_backup_preflight(profile)

    @mcp.tool
    async def truenas_maintenance_run_backup(profile: str, confirmation: str):
        """Run one enabled reviewed existing backup job; no caller-supplied commands or cron IDs."""
        return await _maintenance_run_backup(profile, confirmation)

    @mcp.tool
    async def truenas_maintenance_update_preflight(profile: str):
        """Verify exact current Compose, pinned images, fresh tracked backup and snapshot destinations."""
        async with _MAINT_LOCK:
            return await _maintenance_update_preflight(profile)

    @mcp.tool
    async def truenas_maintenance_update(profile: str, confirmation: str, release_config_reviewed: bool = False):
        """Snapshot fixed datasets and update one reviewed pinned application image. Requires release configuration review; no arbitrary YAML or database upgrade."""
        return await _maintenance_update(profile, confirmation, release_config_reviewed)

    @mcp.tool
    async def truenas_maintenance_status(profile: str):
        """Check tracked maintenance job outcome, new archive evidence and running image versions."""
        async with _MAINT_LOCK:
            return await _maintenance_status(profile)

    # Independent fixed NVMe migration profile; no arbitrary RPC exposure.
    from truenas_nvme import register as register_nvme
    register_nvme(mcp)
    from truenas_catalog_upgrade import register as register_catalog_upgrade
    register_catalog_upgrade(mcp)
    from truenas_snapshot_audit import register as register_snapshot_audit
    register_snapshot_audit(mcp)
    from truenas_rolling_update import register as register_rolling_update
    register_rolling_update(mcp)
    from truenas_pctx_release import register as register_pctx_release
    register_pctx_release(mcp)
    from truenas_operations_diagnostics import register as register_operations_diagnostics
    register_operations_diagnostics(mcp)
    from truenas_recovery_readiness import register as register_recovery_readiness
    register_recovery_readiness(mcp)
    from truenas_abs_nvme import register as register_abs_nvme
    register_abs_nvme(mcp)
    from truenas_routine_backup import register as register_routine_backup
    register_routine_backup(mcp)
    from truenas_snapshot_backup import register as register_snapshot_backup
    register_snapshot_backup(mcp)

    from truenas_ha_vm import register as register_ha_vm
    register_ha_vm(mcp)
    from truenas_ha_lifecycle import register as register_ha_lifecycle
    register_ha_lifecycle(mcp)
