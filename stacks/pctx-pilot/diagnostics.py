"""Independent read-only TrueNAS diagnostics candidate for PCTX.

No imports from the administrative MCP. No caller-controlled URLs, RPC
methods, query filters, or credentials. Production deployment is gated.
"""
import asyncio
from datetime import datetime, timezone
import hmac
import json
import os
import re
import ssl
import time
from urllib.parse import urlsplit, urlunsplit

from fastmcp import FastMCP
from starlette.responses import PlainTextResponse
from websockets.asyncio.client import connect
from websockets.protocol import State

MAX_ROWS = 100
# Internal fixed queries; never a public MCP tool or arbitrary forwarding API.
QUERIES = {
    "pools": ("pool.query", [[], {"limit": MAX_ROWS}]),
    "apps": ("app.query", [[], {"limit": MAX_ROWS,
        "extra": {"retrieve_config": False, "include_app_schema": False}}]),
    "alerts": ("alert.list", []),
    "snapshot_tasks": ("pool.snapshottask.query", [[], {"limit": MAX_ROWS}]),
    "replication_tasks": ("replication.query", [[], {"limit": MAX_ROWS}]),
}


class NoRedirect(connect):
    def process_redirect(self, exc):
        return exc


def settings(env):
    url = urlsplit(env["DIAGNOSTICS_TRUENAS_URL"])
    if (url.scheme not in ("https", "wss") or not url.hostname
            or url.username is not None or url.password is not None
            or url.path not in ("", "/", "/api/current")
            or url.query or url.fragment):
        raise ValueError("Expected verified HTTPS origin or WSS endpoint")
    _ = url.port
    username = env["DIAGNOSTICS_TRUENAS_USERNAME"]
    key = env["DIAGNOSTICS_TRUENAS_API_KEY"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", username) or not key:
        raise ValueError("Dedicated read-only identity required")
    return urlunsplit(("wss", url.netloc, "/api/current", "", "")), username, key


class TrueNASReadOnly:
    """Serialized fixed reads over a reusable verified TLS session.

    Server-side role must independently be read-only. No automatic retries.
    """
    def __init__(self, config):
        self.uri, self.username, self.key = config
        self.lock = asyncio.Lock()
        self.ws = None
        self.opened = 0.0
        self.cooldown = 0.0
        self.request_id = 0

    async def exchange(self, method, params):
        self.request_id += 1
        ident = self.request_id
        await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": ident,
                                      "method": method, "params": params}))
        for _ in range(50):
            reply = json.loads(await self.ws.recv())
            if not isinstance(reply, dict):
                raise RuntimeError("Invalid RPC response")
            if reply.get("id") != ident:
                continue
            if "error" in reply or "result" not in reply:
                raise RuntimeError("RPC rejected")
            return reply["result"]
        raise RuntimeError("RPC response limit exceeded")

    async def close(self):
        ws, self.ws = self.ws, None
        if ws is not None:
            await ws.close()

    async def query(self, kind):
        if kind not in QUERIES:
            raise ValueError("Unsupported diagnostic query")
        # One in-flight upstream call, no unbounded queue.
        if self.lock.locked():
            raise RuntimeError("Diagnostic endpoint busy")
        async with self.lock:
            try:
                async with asyncio.timeout(20):
                    if (self.ws is None or self.ws.state is not State.OPEN
                            or time.monotonic() - self.opened > 1800):
                        await self.close()
                        if time.monotonic() < self.cooldown:
                            raise RuntimeError("Authentication cooling down")
                        # Rate-limit reconnects and fail closed for auth failures.
                        self.cooldown = time.monotonic() + 600
                        self.ws = await NoRedirect(
                            self.uri, ssl=ssl.create_default_context(), proxy=None,
                            open_timeout=5, close_timeout=2, max_size=2 * 1024 * 1024)
                        auth = await self.exchange("auth.login_ex", [{
                            "mechanism": "API_KEY_PLAIN", "username": self.username,
                            "api_key": self.key, "login_options": {"user_info": False}
                        }])
                        if not isinstance(auth, dict) or auth.get("response_type") != "SUCCESS":
                            raise RuntimeError("Authentication failed")
                        self.opened = time.monotonic()
                        self.cooldown = self.opened + 4
                    method, params = QUERIES[kind]
                    return await self.exchange(method, params)
            except BaseException:
                await self.close()
                raise


# Whitelist only bounded scalar metadata. No alert text, app configuration,
# pool topology, paths, serials, raw errors, or arbitrary nested structures.
FIELDS = {
    "pools": ("name", "status", "healthy", "warning", "size", "allocated", "free", "fragmentation"),
    "apps": ("name", "state", "version", "human_version", "upgrade_available", "image_updates_available"),
    "alerts": ("klass", "level", "dismissed"),
    "snapshot_tasks": ("id", "enabled", "recursive"),
    "replication_tasks": ("id", "enabled", "recursive"),
}
COVERAGE = {
    "pools": "Imported pool summary; not a vdev, SMART, or restore test.",
    "apps": "Reported application state and updates; not endpoint health.",
    "alerts": "Alert classes and severity only; no free text or arguments.",
    "snapshot_tasks": "Reported periodic snapshot task state; not snapshot identity or freshness proof.",
    "replication_tasks": "Reported replication task/job state; not matching GUID, freshness, or restore proof.",
}


def scalar(value):
    if value is None or type(value) is bool:
        return value
    if type(value) is int and -(2**63) <= value < 2**64:
        return value
    if isinstance(value, str) and len(value) <= 160 and re.fullmatch(r"[A-Za-z0-9_ .:+/-]*", value):
        return value
    return None


def project(kind, rows):
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows[:MAX_ROWS]):
        raise ValueError("Invalid diagnostic response")
    items = [{field: scalar(row.get(field)) for field in FIELDS[kind]}
             for row in rows[:MAX_ROWS]]
    if kind in ("snapshot_tasks", "replication_tasks"):
        for item, row in zip(items, rows[:MAX_ROWS]):
            state = row.get("state")
            state = state if isinstance(state, dict) else {}
            item["state"] = task_state(state.get("state"))
            # Only the standard snapshot timestamp suffix, never a dataset path.
            snap = state.get("last_snapshot")
            suffix = snap.rsplit("@", 1)[-1] if isinstance(snap, str) else ""
            item["last_snapshot"] = suffix if re.fullmatch(r"auto-\d{4}-\d{2}-\d{2}_\d{2}-\d{2}", suffix) else None
            if kind == "replication_tasks":
                job = row.get("job")
                job = job if isinstance(job, dict) else {}
                progress = job.get("progress")
                progress = progress if isinstance(progress, dict) else {}
                pct = progress.get("percent")
                item["job_state"] = task_state(job.get("state"))
                item["job_id"] = job["id"] if type(job.get("id")) is int and 0 <= job["id"] < 2**63 else None
                item["job_percent"] = pct if type(pct) in (int, float) and 0 <= pct <= 100 else None
            item["id"] = item["id"] if type(item["id"]) is int and item["id"] >= 0 else None
            for field in ("enabled", "recursive"):
                item[field] = item[field] if type(item[field]) is bool else None
    return {"items": items, "possibly_more": len(rows) >= MAX_ROWS,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "coverage": COVERAGE[kind]}



def task_state(value):
    return value if isinstance(value, str) and value in {
        "FINISHED", "SUCCESS", "RUNNING", "ERROR", "FAILED", "ABORTED",
        "WAITING", "PENDING", "HOLD", "UNKNOWN", "STOPPED", "LOCKED",
    } else None


HEALTH_GROUPS = ("pools", "apps", "alerts", "snapshot_tasks", "replication_tasks")


async def collect_health(read, timeout=65):
    """Versioned pre-generated assessment; never a maintenance decision or restore gate."""
    groups = {}
    try:
        async with asyncio.timeout(timeout):
            for kind in HEALTH_GROUPS:
                result = await read(kind)
                if not isinstance(result, dict) or not isinstance(result.get("items"), list) or result.get("error"):
                    groups[kind] = {"status": "unavailable", "coverage": COVERAGE[kind]}
                    continue
                rows = result["items"]
                complete = result.get("possibly_more") is False
                entry = {"status": "complete" if complete else "partial",
                         "observed_at": result.get("observed_at"), "count": len(rows),
                         "possibly_more": result.get("possibly_more"), "coverage": COVERAGE[kind]}
                if kind == "pools":
                    entry["online"] = sum(r.get("status") == "ONLINE" for r in rows)
                    entry["exceptions"] = [r for r in rows if r.get("status") != "ONLINE" or r.get("healthy") is False or r.get("warning") is True]
                    entry["unknown_health"] = sum(r.get("healthy") is None for r in rows)
                elif kind == "apps":
                    entry["running"] = sum(r.get("state") == "RUNNING" for r in rows)
                    entry["exceptions"] = [r for r in rows if r.get("state") != "RUNNING"]
                    entry["updates"] = [r["name"] for r in rows if r.get("upgrade_available") is True or r.get("image_updates_available") is True]
                    entry["unknown_update_flags"] = sum(r.get("upgrade_available") is None or r.get("image_updates_available") is None for r in rows)
                elif kind == "alerts":
                    entry["active"] = [r for r in rows if r.get("dismissed") is False]
                    entry["unknown_dismissal"] = sum(r.get("dismissed") is None for r in rows)
                else:
                    entry["tasks"] = rows
                groups[kind] = entry
    except TimeoutError:
        pass
    for kind in HEALTH_GROUPS:
        groups.setdefault(kind, {"status": "unavailable", "coverage": COVERAGE[kind],
                                 "reason": "Workflow deadline or not collected"})
    return {"workflow": "health_summary", "version": 1,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "collection_complete": all(g["status"] == "complete" for g in groups.values()),
            "groups": groups,
            "coverage": "Reported metadata only; no expected-inventory reconciliation, independent replica GUID, backup freshness, database archive, restore, endpoint or maintenance readiness proof."}


class BearerGate:
    """Require one exact bearer header for every HTTP request, including discovery."""
    def __init__(self, app, token):
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
            raise ValueError("Dedicated endpoint bearer token required")
        self.app = app
        self.expected = b"Bearer " + token.encode("ascii")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        supplied = [v for k, v in scope["headers"] if k.lower() == b"authorization"]
        if len(supplied) != 1 or not hmac.compare_digest(supplied[0], self.expected):
            await PlainTextResponse("Unauthorized", 401)(scope, receive, send)
            return
        await self.app(scope, receive, send)


def build_app(backend, token):
    mcp = FastMCP("HomeLab read-only diagnostics")

    async def read(kind):
        try:
            return project(kind, await backend.query(kind))
        except Exception:
            # Return an explicit error, not an empty healthy inventory.
            return {"items": None, "error": "Diagnostic unavailable; inspect role and connectivity.",
                    "coverage": COVERAGE[kind]}

    @mcp.tool()
    async def pools() -> dict:
        """Read imported ZFS pool summary. No filesystem access or mutation."""
        return await read("pools")

    @mcp.tool()
    async def apps() -> dict:
        """Read reported app status and update flags. No app configuration."""
        return await read("apps")

    @mcp.tool()
    async def alerts() -> dict:
        """Read alert class, severity, and dismissal metadata. No alert contents."""
        return await read("alerts")

    @mcp.tool()
    async def snapshot_tasks() -> dict:
        """Read bounded periodic snapshot task state and standard snapshot timestamp labels."""
        return await read("snapshot_tasks")

    @mcp.tool()
    async def replication_tasks() -> dict:
        """Read bounded replication task and job state. No raw configuration or errors."""
        return await read("replication_tasks")

    @mcp.tool()
    async def health_summary() -> dict:
        """Run the versioned fixed read-only health summary. Not a restore or readiness gate."""
        return await collect_health(read)

    return BearerGate(mcp.http_app(), token)


if __name__ == "__main__":
    import uvicorn
    # This is a deployment candidate only. CI injects a fake backend instead.
    uvicorn.run(build_app(TrueNASReadOnly(settings(os.environ)),
                          os.environ["DIAGNOSTICS_BEARER_TOKEN"]),
                host="0.0.0.0", port=18000, access_log=False)
