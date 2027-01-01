"""Opt-in HAOS lifecycle candidate. No general VM target or automatic restart.

A restart is an independently confirmed graceful stop followed by a separately
confirmed start. Native VM state is not guest readiness. Default disabled until
owner-local immutable identity binding and isolated recovery are commissioned.
"""
import asyncio
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time
from contextlib import contextmanager
from datetime import datetime, timezone

import homeassistant_read as ha
import truenas_ha_vm as hv
import truenas_read as tn
from truenas_catalog_upgrade import save

ROOT = Path("/data")
LOCK = asyncio.Lock()
HEX = re.compile(r"[0-9a-f]{64}")
UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
TTL = 300
MAX_RECEIPTS = 256
PLAN = None
COVERAGE = ("Fixed HAOS VM only; no force, overcommit, arbitrary VM, guest commands, "
            "configuration changes, automatic retry or restart. Separate stop/start approval. "
            "Native and guest observations are non-atomic; owner coordinates other maintenance.")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def valid_id(value):
    return isinstance(value, str) and HEX.fullmatch(value) is not None


def positive(value):
    return type(value) is int and value > 0


COMMISSIONING_KEYS = ("TRUENAS_HA_VM_LIFECYCLE_ENABLED",
                      "TRUENAS_HA_VM_IDENTITY_SHA256",
                      "TRUENAS_HA_VM_RECOVERY_VERIFIED_IDENTITY")
COMMISSIONING_NAME = "ha-vm-commissioning.json"


def parse_commissioning(raw):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "Duplicate commissioning fields.")
        return obj
    row = json.loads(raw, object_pairs_hook=unique)
    require(type(row) is dict and set(row) == {"version","enabled","identity",
            "recovery_verified_identity","scope"} and type(row["version"]) is int
            and row["version"] == 1 and row["enabled"] is True
            and row["scope"] == "isolated_vm_disk_recovery"
            and valid_id(row["identity"]) and valid_id(row["recovery_verified_identity"])
            and secrets.compare_digest(row["identity"], row["recovery_verified_identity"]),
            "Invalid commissioning record.")
    return row["identity"], row["recovery_verified_identity"]


def commissioning_file():
    # No MCP tool creates this record. The host owner publishes a root-owned
    # read-only file into the existing durable data mount. The unprivileged
    # service can remove it (fail closed) but cannot forge root ownership.
    try:
        receipt_storage()
        require(os.geteuid() != 0, "Owner-file commissioning requires nonroot service.")
        fd = os.open(ROOT / COMMISSIONING_NAME,
                     os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            s = os.fstat(f.fileno())
            require(stat.S_ISREG(s.st_mode) and s.st_uid == 0
                    and s.st_gid == os.getegid() and s.st_nlink == 1
                    and stat.S_IMODE(s.st_mode) == 0o440 and 0 < s.st_size <= 4096,
                    "Commissioning file ownership or mode invalid.")
            raw = f.read(4097)
            after = os.fstat(f.fileno())
            require(len(raw) == s.st_size and (s.st_dev,s.st_ino,s.st_size,
                    s.st_mtime_ns,s.st_ctime_ns) == (after.st_dev,after.st_ino,
                    after.st_size,after.st_mtime_ns,after.st_ctime_ns),
                    "Commissioning file changed.")
            current = (ROOT / COMMISSIONING_NAME).lstat()
            require((current.st_dev,current.st_ino,current.st_size,current.st_mtime_ns,
                     current.st_ctime_ns) == (after.st_dev,after.st_ino,after.st_size,
                     after.st_mtime_ns,after.st_ctime_ns), "Commissioning file replaced.")
        return parse_commissioning(raw)
    except (ValueError, RuntimeError, OSError, TypeError, KeyError):
        return None


def commissioning():
    # Preserve explicitly configured environment policy, including explicit
    # disable or partial settings. Only wholly absent settings permit the
    # new local-file path; admin enablement is still mandatory for writes.
    if any(key in os.environ for key in COMMISSIONING_KEYS):
        return (os.getenv(COMMISSIONING_KEYS[0]) == "true",
                os.getenv(COMMISSIONING_KEYS[1], ""),
                os.getenv(COMMISSIONING_KEYS[2], ""))
    pins = commissioning_file()
    return (True, *pins) if pins else (False, "", "")


def enabled():
    return os.getenv("TRUENAS_ADMIN_ENABLED") == "true" and commissioning()[0]


def action_spec(action):
    require(action in ("stop", "start"), "Choose stop or start; restart requires separate confirmed phases.")
    if action == "stop":
        return "RUNNING", "STOPPED", "vm.stop", [hv.VM_ID, {"force": False, "force_after_timeout": False}]
    return "STOPPED", "RUNNING", "vm.start", [hv.VM_ID, {"overcommit": False}]


def guid(raw):
    if isinstance(raw, str) and re.fullmatch(r"[0-9]{1,20}", raw):
        raw = int(raw)
    return raw if positive(raw) and raw < 2**64 else None


class ZvolAccessUnverified(ValueError):
    """Missing or contradictory positive ZFS access evidence."""


def zvol_access_verified(disk):
    # Installed 27.0.1 omits the raw encryption property even when explicitly
    # requested, but requesting keystatus returns all three computed booleans.
    # For that observed unencrypted shape require all three explicit False
    # values AND a not-applicable raw keystatus. Native ZFS independently
    # reported encryption=off, keystatus=- on the fixed volume at commissioning.
    # Missing flags alone never establish access. Reject a present malformed
    # encryption property rather than treating it as the observed omission.
    encryption = hv.property_value(disk, "encryption")
    key = hv.property_value(disk, "keystatus")
    locked = disk.get("locked")
    encrypted = disk.get("encrypted")
    loaded = disk.get("key_loaded")
    if any(v is not None and type(v) is not bool for v in (locked, encrypted, loaded)):
        return False
    if locked is True:
        return False
    if "encryption" not in disk:
        return (encrypted is False and locked is False and loaded is False
                and key in ("none", "-"))
    if encryption == "off":
        return key in ("none", "-") and encrypted is not True and loaded is not True
    if encryption in ("aes-128-ccm", "aes-192-ccm", "aes-256-ccm",
                      "aes-128-gcm", "aes-192-gcm", "aes-256-gcm"):
        return key == "available" and encrypted is not False and loaded is not False
    return False


async def binding():
    row, attrs, source = await hv.vm()
    uuid = row.get("uuid")
    require(isinstance(uuid, str) and UUID.fullmatch(uuid), "HA VM UUID unavailable.")
    # Explicit ZFS property request; do not infer a dataset GUID from its name.
    disk = hv.one(await tn._read("pool.dataset.query", [[[ "id", "=", source]], {
        "limit": 2, "extra": {"flat": True, "retrieve_user_props": False,
                              "properties": ["guid", "readonly", "volsize", "encryption", "keystatus"]}}]), "id", source)
    ident = guid(hv.property_value(disk, "guid"))
    size = guid(hv.property_value(disk, "volsize"))
    require(disk.get("type") == "VOLUME"
            and hv.property_value(disk, "readonly") == "off" and ident is not None
            and size is not None, "Source zvol identity or writable state unavailable.")
    if not zvol_access_verified(disk):
        raise ZvolAccessUnverified("Positive source zvol encryption/access evidence unavailable.")
    # Bind exact private UUID, source name and immutable ZFS GUID; expose
    # only match booleans, never the input or digest.
    identity = digest([uuid.lower(), source, ident])
    kinds = sorted(a.get("dtype", "") for a in attrs)
    require(kinds == ["DISK", "DISPLAY", "NIC", "USB"]
            and all(a.get("bind") in ("127.0.0.1", "::1") for a in attrs if a["dtype"] == "DISPLAY")
            and row.get("autostart") is True and row.get("shutdown_timeout") == 90
            and row.get("suspend_on_snapshot") is True,
            "HA VM device or safety configuration changed.")
    config = digest([identity, size, {k:row.get(k) for k in (
        "vcpus", "cores", "threads", "memory", "bootloader", "enable_secure_boot",
        "cpu_mode", "autostart", "shutdown_timeout", "suspend_on_snapshot")}, attrs])
    state = await tn._read("vm.status", [hv.VM_ID])
    require(isinstance(state, dict) and state.get("state") in ("RUNNING", "STOPPED"),
            "VM state not stable for lifecycle operation.")
    pid = state.get("pid")
    require((state["state"] == "RUNNING" and positive(pid) and state.get("domain_state") == "RUNNING")
            or (state["state"] == "STOPPED" and pid is None), "VM runtime identity unavailable.")
    return identity, config, state["state"], pid


def pins_match(identity):
    _, pin, restored = commissioning()
    return (valid_id(pin) and secrets.compare_digest(pin, identity),
            valid_id(restored) and secrets.compare_digest(restored, identity))


def receipt_storage():
    # Require the existing durable /data bind mount, not the container layer.
    require(ROOT == Path("/data") and not ROOT.is_symlink() and ROOT.is_dir(),
            "Lifecycle receipt storage unavailable.")
    with open("/proc/self/mountinfo", encoding="utf-8") as f:
        mounts = [line.split() for line in f]
    require(any(len(x) > 6 and x[4] == "/data" and "rw" in x[5].split(",") for x in mounts),
            "Persistent writable receipt mount not verified.")
    s = ROOT.stat()
    require(s.st_uid == os.geteuid() and not s.st_mode & 0o022,
            "Lifecycle receipt directory ownership or mode not verified.")


@contextmanager
def fence():
    receipt_storage()
    fd = os.open(ROOT / "ha-vm-lifecycle.lock", os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    try:
        s = os.fstat(fd)
        require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == os.geteuid()
                and stat.S_IMODE(s.st_mode) == 0o600, "Invalid lifecycle lock.")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def path_for(plan):
    require(valid_id(plan), "Invalid lifecycle receipt identifier.")
    return ROOT / ("ha-vm-lifecycle-" + plan + ".json")


def load(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        s = os.fstat(f.fileno())
        require(stat.S_ISREG(s.st_mode) and s.st_uid == os.geteuid() and s.st_nlink == 1
                and stat.S_IMODE(s.st_mode) == 0o600 and 0 < s.st_size <= 16384,
                "Lifecycle receipt unreadable.")
        row = json.loads(f.read(16385))
    require(type(row) is dict and set(row) == {"plan_id","action","identity","config",
        "submitted_at","phase","job_id","job_floor","initial_pid"}
        and path == path_for(row.get("plan_id"))
        and row.get("action") in ("stop","start") and valid_id(row.get("identity"))
        and valid_id(row.get("config")) and tn._utc_parse(row.get("submitted_at")) is not None
        and row.get("phase") in ("PENDING","SUBMITTED","ACKNOWLEDGED","COMPLETE","REVIEW_REQUIRED")
        and (row.get("job_id") is None or positive(row["job_id"]))
        and positive(row.get("job_floor"))
        and (row["action"] == "stop" and positive(row["initial_pid"])
             or row["action"] == "start" and row["initial_pid"] is None),
        "Invalid lifecycle receipt; owner reconciliation required.")
    require((row["action"] == "stop" and row["phase"] in ("SUBMITTED","COMPLETE")
             and positive(row["job_id"]) and row["job_id"] > row["job_floor"])
            or (row["action"] == "start" and row["phase"] in ("ACKNOWLEDGED","COMPLETE")
                and row["job_id"] is None)
            or (row["phase"] in ("PENDING","REVIEW_REQUIRED")),
            "Invalid lifecycle receipt transition.")
    return row


def prior_clear():
    paths = list(ROOT.glob("ha-vm-lifecycle-*.json"))
    require(len(paths) < MAX_RECEIPTS, "Lifecycle receipt inventory limit reached.")
    for path in paths:
        require(load(path)["phase"] == "COMPLETE",
                "Previous HA lifecycle attempt unresolved; owner reconciliation required.")


def latest_completed_stop(identity, config):
    # Called under the receipt fence. A later start, ambiguous ordering, or
    # configuration drift must never reuse an older stop as admission.
    prior_clear()
    rows = [load(path) for path in ROOT.glob("ha-vm-lifecycle-*.json")]
    if not rows:
        return None
    rows.sort(key=lambda row: tn._utc_parse(row["submitted_at"]), reverse=True)
    latest = rows[0]
    if len(rows) > 1 and tn._utc_parse(latest["submitted_at"]) == tn._utc_parse(rows[1]["submitted_at"]):
        return None
    if latest["action"] != "stop" or latest["identity"] != identity or latest["config"] != config:
        return None
    return latest


async def admin_jobs(filters, options):
    async with asyncio.timeout(20):
        async with tn._ADMIN_SESSION.use(tn._write_credentials()) as session:
            return await session.call("core.get_jobs", [filters, options])


async def idle():
    # Broad VM/pool job exclusion is intentionally conservative. External
    # UI/root changes and scheduler races are not serialized by this lock.
    methods = ["vm.start","vm.stop","vm.restart","vm.poweroff","vm.suspend","vm.resume",
               "vm.update","vm.delete","vm.clone","vm.device.create","vm.device.update",
               "vm.device.delete","pool.snapshottask.run","replication.run",
               "pool.snapshot.create","pool.dataset.update","pool.dataset.delete"]
    rows = await admin_jobs([["method","in",methods],["state","in",["RUNNING","WAITING"]]], {"limit": 2})
    require(rows == [], "Native VM or storage maintenance active or unknown.")


async def guest_ready(check_backup=False):
    core = ha.config_summary(await ha.fetch("config"))
    supervisor = await ha.fetch_diagnostic_state("supervisor")
    entries = await ha.fetch_diagnostic_state("integrations")
    rows = entries.get("items")
    require(core.get("core_state") == "RUNNING" and supervisor.get("healthy") is True
            and supervisor.get("supported") is True and isinstance(rows,list) and len(rows) > 0
            and entries.get("truncated") is False and entries.get("total") == len(rows)
            and all(isinstance(x,dict) and (x.get("disabled") is True or x.get("state") == "loaded")
                    for x in rows), "Authenticated HA Core, Supervisor or integration readiness not verified.")
    if check_backup:
        sensor = ha.BACKUP_ENTITIES["manager_state"]
        mgr = ha.sensor_summary(sensor, await ha.fetch("state", sensor))
        require(mgr.get("state") == "idle", "Home Assistant backup manager not idle.")
    return True


async def baseline(action):
    expected, _, _, _ = action_spec(action)
    ident, config, state, pid = await binding()
    require(state == expected, "Unexpected initial HA VM state.")
    pin_ok, restore_ok = pins_match(ident)
    require(pin_ok and restore_ok, "Immutable identity or isolated recovery commissioning missing.")
    # A verified, completed MCP stop can be followed by an explicitly
    # approved return to service even if backup freshness subsequently fails.
    # Never use this path to admit a stop, an unresolved receipt, or a changed
    # identity/configuration. Owner must coordinate out-of-band maintenance.
    if action == "stop":
        require(len(list(ROOT.glob("ha-vm-lifecycle-*.json"))) < MAX_RECEIPTS - 1,
                "Reserve receipt capacity for separately approved return to service.")
    recovery = latest_completed_stop(ident, config) if action == "start" else None
    pools = await tn._read("pool.query", [])
    required = ("USB_Storage_Space",) if recovery else ("USB_Storage_Space","Backup")
    require(isinstance(pools,list) and all(sum(isinstance(x,dict) and x.get("name") == name
            and x.get("status") == "ONLINE" and x.get("healthy") is True for x in pools) == 1
            for name in required), "Required pool health not verified.")
    if recovery:
        # Reconfirm the exact original native graceful stop job. Missing or
        # expired job evidence fails closed; use owner-native recovery.
        rows = await admin_jobs([["id","=",recovery["job_id"]]], {"limit":2})
        require(isinstance(rows,list) and len(rows)==1 and
                checked_stop_job(recovery,rows[0]) == "SUCCESS",
                "Prior native graceful stop evidence unavailable.")
        basis = ("completed-stop:"+recovery["plan_id"], recovery["job_id"])
    else:
        audit = await hv.backup_audit()
        require(audit.get("recovery_baseline_verified") is True and isinstance(audit.get("snapshot"),str)
                and positive(audit.get("replication_job_id")), "Fresh matching HA replica not verified.")
        basis = (audit["snapshot"], audit["replication_job_id"])
    if action == "stop":
        await guest_ready(check_backup=True)
    await idle()
    require(await binding() == (ident, config, state, pid), "HA identity or runtime changed during preflight.")
    return ident, config, state, pid, *basis


async def preflight(action):
    global PLAN
    action_spec(action)
    async with LOCK:
        PLAN = None
        # Default-disabled path provides useful non-mutating readiness evidence.
        result = {"action":action,"enabled":enabled(),"identity_bound":False,"binding_verified":False,
                  "isolated_recovery_attested":False,"preflight_passed":False,
                  "confirmation":None,"coverage":COVERAGE}
        try:
            ident, _, state, _ = await binding()
            result["vm_state"] = state
            result["binding_verified"] = True
            result["identity_bound"], result["isolated_recovery_attested"] = pins_match(ident)
        except ZvolAccessUnverified:
            result["blocker"] = "ZVOL_ACCESS_UNVERIFIED"
            return result
        except (ValueError, RuntimeError, OSError, TypeError, KeyError):
            result["blocker"] = "IMMUTABLE_BINDING_UNAVAILABLE"
            return result
        if not result["enabled"] or not result["identity_bound"] or not result["isolated_recovery_attested"]:
            result["blocker"] = "COMMISSIONING_REQUIRED"
            return result
        try:
            with fence():
                prior_clear()
                observed = await baseline(action)
                plan = secrets.token_hex(32)
                PLAN = (plan,action,time.monotonic()+TTL,observed)
                return {**result,"preflight_passed":True,"confirmation":"ha-vm:"+action+":"+plan,
                        "admission":("PRIOR_COMPLETED_STOP" if action == "start" and
                                     observed[4].startswith("completed-stop:") else "FRESH_REPLICA"),
                        "expires_in_seconds":TTL}
        except (ValueError, RuntimeError, OSError, TypeError, KeyError, TimeoutError):
            result["blocker"] = "LIVE_PREFLIGHT_NOT_VERIFIED"
            return result


async def execute(action, confirmation, owner_reviewed):
    global PLAN
    _, _, method, params = action_spec(action)
    require(enabled() and owner_reviewed is True, "Lifecycle disabled or owner review missing.")
    async with LOCK:
        plan = PLAN
        require(plan is not None and plan[1] == action and time.monotonic() < plan[2]
                and confirmation == "ha-vm:"+action+":"+plan[0], "Fresh exact lifecycle confirmation required.")
        PLAN = None  # A declined/expired/replaced plan never authorizes later submission.
        with fence():
            prior_clear()
            observed = await baseline(action)
            require(observed == plan[3] and time.monotonic() < plan[2] and enabled(),
                    "Preflight changed or expired; no submission.")
            latest = await admin_jobs([], {"limit":1,"order_by":["-id"]})
            require(type(latest) is list and len(latest) == 1 and positive(latest[0].get("id")),
                    "Native job watermark unavailable.")
            await idle()
            require(await binding() == observed[:4], "HA identity changed before submission.")
            row = {"plan_id":plan[0],"action":action,"identity":observed[0],"config":observed[1],
                   "submitted_at":datetime.now(timezone.utc).isoformat(),"phase":"PENDING",
                   "job_id":None,"job_floor":latest[0]["id"],"initial_pid":observed[3]}
            path = path_for(plan[0])
            save(path,row,initial=True)
            try:
                require(time.monotonic() < plan[2] and enabled(), "Approval expired before submission.")
                # Fixed internal RPC only. The administrative exchange never retries.
                raw = await tn._admin_exchange(method, params)
                if action == "stop":
                    require(positive(raw) and raw > row["job_floor"], "Unexpected stop job identity.")
                    row.update(phase="SUBMITTED",job_id=raw)
                else:
                    require(raw is None, "Unexpected start response.")
                    row["phase"] = "ACKNOWLEDGED"
                save(path,row)
            except (Exception, asyncio.CancelledError):
                # Durable PENDING fences ambiguous submission or save failure.
                # Never replay or overwrite uncertain state.
                raise RuntimeError("HA lifecycle outcome uncertain; inspect receipt and native state, do not retry.") from None
            return projection(row)


def job_time(value):
    if isinstance(value,dict) and set(value) == {"$date"} and type(value["$date"]) in (int,float):
        try:
            return datetime.fromtimestamp(value["$date"]/1000,timezone.utc)
        except (ValueError,OverflowError,OSError):
            return None
    return tn._utc_parse(value)


def checked_stop_job(row, raw):
    _, _, method, params = action_spec("stop")
    if not isinstance(raw,dict) or raw.get("id") != row["job_id"] or raw.get("method") != method \
            or raw.get("arguments") != params:
        return "UNKNOWN"
    state = raw.get("state")
    submitted = tn._utc_parse(row["submitted_at"])
    started = job_time(raw.get("time_started"))
    if state == "WAITING" and started is None:
        return state
    if started is None or submitted is None or not -5 <= (started-submitted).total_seconds() <= 300:
        return "UNKNOWN"
    if state == "SUCCESS":
        finished = job_time(raw.get("time_finished"))
        if finished is None or not started <= finished <= datetime.now(timezone.utc):
            return "UNKNOWN"
    return state if state in ("RUNNING","SUCCESS","FAILED","ABORTED") else "UNKNOWN"


def projection(row, **extra):
    return {"plan_id":row["plan_id"],"action":row["action"],"state":row["phase"],
            "job_id":row["job_id"],**extra,"coverage":COVERAGE}


async def status(plan_id):
    async with LOCK:
        with fence():
            path = path_for(plan_id)
            row = load(path)
            if row["phase"] in ("COMPLETE","PENDING","REVIEW_REQUIRED"):
                return projection(row)
            _, target, _, _ = action_spec(row["action"])
            if row["action"] == "stop":
                rows = await admin_jobs([["id","=",row["job_id"]]], {"limit":2})
                job = checked_stop_job(row,rows[0]) if isinstance(rows,list) and len(rows)==1 else "UNKNOWN"
                if job in ("WAITING","RUNNING","UNKNOWN"):
                    return projection(row,native_job_state=job)
                if job in ("FAILED","ABORTED"):
                    row["phase"] = "REVIEW_REQUIRED"
                    save(path,row)
                    return projection(row,native_job_state=job)
            else:
                job = None  # Start is not a native job.
            try:
                identity, config, state, pid = await binding()
                require(identity == row["identity"] and config == row["config"] and pins_match(identity)[0],
                        "HA identity drift after lifecycle submission.")
                if state != target:
                    return projection(row,native_job_state=job,vm_state=state)
                if row["action"] == "start":
                    await guest_ready()
                    require(await binding() == (identity,config,state,pid), "HA runtime changed during readiness checks.")
            except (ValueError,RuntimeError,OSError,TimeoutError):
                return projection(row,native_job_state=job,verification_pending=True)
            row["phase"] = "COMPLETE"
            save(path,row)
            return projection(row,native_job_state=job,vm_state=state,
                              authenticated_ha_ready=True if row["action"]=="start" else None)


def register(mcp):
    @mcp.tool
    async def truenas_ha_vm_lifecycle_preflight(action: str):
        """Check fixed HAOS stop/start readiness; execution disabled until private identity and restore commissioning."""
        return await preflight(action)

    @mcp.tool
    async def truenas_ha_vm_lifecycle_execute(action: str, confirmation: str, owner_reviewed: bool = False):
        """Execute one explicitly approved fixed HAOS stop/start after fresh preflight, isolated recovery and console review. No forced stop, restart or retry."""
        return await execute(action,confirmation,owner_reviewed)

    @mcp.tool
    async def truenas_ha_vm_lifecycle_status(plan_id: str):
        """Check one tracked HAOS lifecycle receipt and independent guest readiness; never submits lifecycle operations."""
        return await status(plan_id)
