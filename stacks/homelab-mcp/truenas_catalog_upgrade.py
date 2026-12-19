"""Opt-in catalog patch maintenance, with a fixed per-application profile.

No caller-supplied RPC, command, path, catalog values, rollback or job id.
A new app requires a reviewed profile. Exact releases are selected at runtime.
"""
import asyncio
import hashlib
import json
import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path

import truenas_read as tn
from truenas_nvme import replicated_snapshot

ROOT = "USB_Storage_Space/appdata/authentik-catalog"
PARENT = "USB_Storage_Space/appdata"
BACKUP = "Backup/appdata"
PROFILES = {
    "authentik": {
        "app": "authentik-catalog",
        "root": ROOT,
        "datasets": tuple(ROOT + "/" + x for x in ("database", "media", "certs", "templates")),
        "helper_paths": (
            "/mnt/USB_Storage_Space/appdata/backup-runner/authentik_db_backup.py",
            "/mnt/Backup/system/authentik-recovery/authentik_db_backup.py",
        ),
    }
}
RECEIPTS = Path("/data")
LOCK = asyncio.Lock()
VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}")
DB_IMAGE = re.compile(r"(postgres:18\.[0-9]{1,3}-trixie)@sha256:[0-9a-f]{64}")
SERVER_IMAGE = re.compile(r"ghcr\.io/goauthentik/server:([0-9]+\.[0-9]+\.[0-9]+)@sha256:[0-9a-f]{64}")
PHASES = {"BACKUP", "UPGRADE", "POSTBACKUP", "COMPLETE"}


def profile_spec(profile):
    if profile not in PROFILES:
        raise ValueError("Unknown reviewed catalog upgrade profile.")
    return PROFILES[profile]


def enabled(profile):
    profile_spec(profile)
    return (os.getenv("TRUENAS_ADMIN_ENABLED") == "true" and
            profile in {v.strip() for v in os.getenv("TRUENAS_CATALOG_UPGRADE_PROFILES", "").split(",")})


def version(value):
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise ValueError("Exact three-part version required; no latest.")
    return tuple(map(int, value.split(".")))


def validate_versions(source, target):
    if version(target) <= version(source):
        raise ValueError("Target must be newer than source.")


def upstream(human, catalog):
    suffix = "_" + catalog
    if not isinstance(human, str) or not human.endswith(suffix):
        raise ValueError("Catalog upstream version not verified.")
    value = human[:-len(suffix)]
    version(value)
    return value


def patch_only(source, target):
    a, b = version(source), version(target)
    if a[:2] != b[:2] or b[2] != a[2] + 1:
        raise ValueError("Only the next upstream patch is supported; major/minor changes require separate review.")


def confirmation(profile, source, target, phase):
    return f"catalog:{profile}:{source}:{target}:{phase.lower()}"


def gate(profile, source, target, phase, confirm):
    profile_spec(profile)
    validate_versions(source, target)
    if not enabled(profile) or confirm != confirmation(profile, source, target, phase):
        raise ValueError("Catalog profile disabled or exact confirmation missing.")
    tn._write_credentials()


def receipt_path(profile, source, target):
    profile_spec(profile)
    validate_versions(source, target)
    return RECEIPTS / f"catalog-upgrade-{profile}-{source}-{target}.json"


def load(path):
    if not path.exists() and not path.is_symlink():
        return None
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 32768:
            raise ValueError()
        r = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(r, dict) or r.get("phase") not in PHASES:
            raise ValueError()
        spec = profile_spec(r["profile"])
        if path != receipt_path(r["profile"], r["source"], r["target"]):
            raise ValueError()
        patch_only(r["source_upstream"], r["target_upstream"])
        if (tn._utc_parse(r.get("submitted_at")) is None
                or not isinstance(r.get("config_hash"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", r["config_hash"])
                or not DB_IMAGE.fullmatch(r.get("source_db", ""))
                or (r.get("job_id") is not None and
                    (type(r["job_id"]) is not int or r["job_id"] < 1))):
            raise ValueError()
        phase = r["phase"]
        if phase in {"BACKUP", "POSTBACKUP", "COMPLETE"} and (
                type(r.get("cron_id")) is not int or r["cron_id"] < 1):
            raise ValueError()
        if phase != "BACKUP":
            if not re.fullmatch(r"postgres:18\.[0-9]{1,3}-trixie", r.get("reviewed_db_tag", "")):
                raise ValueError()
            if not isinstance(r.get("snapshots"), list) or any(
                    not isinstance(x, str) or x.split("@")[0] not in spec["datasets"]
                    for x in r["snapshots"]):
                raise ValueError()
            if phase in {"POSTBACKUP", "COMPLETE"} and (
                    type(r.get("upgrade_job_id")) is not int or r["upgrade_job_id"] < 1):
                raise ValueError()
        if r.get("terminal_state") not in {None, "SUCCESS", "FAILED", "ABORTED"}:
            raise ValueError()
        if r.get("terminal_state") is not None and r.get("job_id") is None:
            raise ValueError()
        if phase == "COMPLETE" and (r.get("terminal_state") != "SUCCESS" or
                tn._utc_parse(r.get("post_archive_utc")) is None):
            raise ValueError()
        return r
    except (ValueError, TypeError, KeyError, OSError):
        raise RuntimeError("Catalog upgrade receipt invalid; owner review required.") from None


def save(path, record, initial=False):
    temp = path if initial else path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        if not initial:
            os.replace(temp, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        raise RuntimeError("Cannot persist catalog attempt; inspect before retry.") from None
    finally:
        if not initial:
            temp.unlink(missing_ok=True)


def previous_clear(profile, current):
    paths = list(RECEIPTS.glob("catalog-upgrade-" + profile + "-*.json"))
    if len(paths) > 256:
        return False
    return all(path == current or (load(path) or {}).get("phase") == "COMPLETE" for path in paths)


async def runtime(profile, catalog, app_version):
    spec = profile_spec(profile)
    app = spec["app"]
    row = await tn._installed_app(app)
    if (row.get("custom_app") is not False or row.get("state") != "RUNNING"
            or row.get("version") != catalog or upstream(row.get("human_version"), catalog) != app_version):
        raise ValueError("Installed catalog identity or state differs.")
    containers = (await tn._app_containers(app)).get("items")
    if not isinstance(containers, list) or len(containers) != 3:
        raise ValueError("Unexpected service inventory.")
    services = {c.get("service_name"): c for c in containers}
    if set(services) != {"authentik-server", "authentik-worker", "postgres"} or any(
            c.get("state") != "running" for c in containers):
        raise ValueError("Expected services not running.")
    for name in ("authentik-server", "authentik-worker"):
        match = SERVER_IMAGE.fullmatch(services[name].get("image") or "")
        if not match or match[1] != app_version:
            raise ValueError("Unexpected Authentik image.")
    if services["authentik-server"]["image"] != services["authentik-worker"]["image"]:
        raise ValueError("Server and worker images differ.")
    db = services["postgres"].get("image") or ""
    if not DB_IMAGE.fullmatch(db):
        raise ValueError("Reviewed PostgreSQL 18 trixie identity required.")
    expected = {
        ("/mnt/" + spec["root"] + "/" + child, destination, "bind")
        for child, destination in (("database", "/var/lib/postgresql"),
            ("media", "/data"), ("certs", "/certs"), ("templates", "/templates"))
    }
    mounts = await tn._app_mounts(app)
    rows = mounts.get("volumes")
    if (not isinstance(rows, list) or len(rows) != len(expected) or
            {(m.get("source"), m.get("destination"), m.get("type")) for m in rows} != expected):
        raise ValueError("Runtime host paths differ from reviewed profile.")
    details = mounts.get("containers")
    if not isinstance(details, list):
        raise ValueError("Service mount evidence missing.")
    actual = {}
    for service in details:
        name, volumes = service.get("service"), service.get("mounts")
        if name in actual or not isinstance(volumes, list):
            raise ValueError("Unexpected service mounts.")
        actual[name] = {(m.get("source"), m.get("destination"), m.get("type")) for m in volumes}
        if len(actual[name]) != len(volumes):
            raise ValueError("Duplicate service mounts.")
    db_mount = {m for m in expected if m[1] == "/var/lib/postgresql"}
    web_mount = expected - db_mount
    if (actual.get("authentik-server") != web_mount or actual.get("authentik-worker") != web_mount
            or actual.get("postgres") != db_mount or
            set(actual) - {"authentik-server", "authentik-worker", "postgres", "postgres_upgrade"}
            or ("postgres_upgrade" in actual and actual["postgres_upgrade"] != db_mount)):
        raise ValueError("Per-service mount evidence differs.")
    return db


async def config_hash(profile, source):
    app = profile_spec(profile)["app"]
    rows = await tn._read("app.query", [[["id", "=", app]], {"limit": 2,
        "extra": {"retrieve_config": True, "include_app_schema": False}}])
    if (not isinstance(rows, list) or len(rows) != 1 or rows[0].get("id") != app
            or rows[0].get("version") != source or rows[0].get("state") != "RUNNING"
            or not isinstance(rows[0].get("config"), dict)):
        raise ValueError("Installed configuration not verified.")
    # Exact pre-upgrade private configuration fingerprint, never returned.
    return hashlib.sha256(json.dumps(rows[0]["config"], sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()


async def plan(profile, source, target):
    validate_versions(source, target)
    app = profile_spec(profile)["app"]
    row = await tn._installed_app(app)
    if row.get("version") != source or row.get("upgrade_available") is not True:
        raise ValueError("Installed source or update availability changed.")
    old = upstream(row.get("human_version"), source)
    preview = await tn._upgrade_preview(app, target)
    if preview.get("installed_version") != source or preview.get("target_offered") is not True:
        raise ValueError("Exact target no longer offered.")
    new = upstream(preview.get("target_human_version"), target)
    patch_only(old, new)
    db = await runtime(profile, source, old)
    return {"profile": profile, "source": source, "target": target,
            "source_upstream": old, "target_upstream": new, "source_db": db,
            "config_hash": await config_hash(profile, source)}


async def safe_cron(profile):
    paths = profile_spec(profile)["helper_paths"]
    commands = {f"/usr/bin/python3{isolated} {path} backup": path
                for path in paths for isolated in ("", " -I")}
    rows = await tn._read("cronjob.query", [[], {"limit": 101}])
    if not isinstance(rows, list) or len(rows) >= 101:
        raise ValueError("Cron inventory incomplete.")
    matches = [r for r in rows if isinstance(r, dict) and r.get("enabled") is True
               and r.get("user") == "root" and isinstance(r.get("command"), str)
               and r["command"] in commands and type(r.get("id")) is int and r["id"] > 0]
    if len(matches) != 1:
        raise ValueError("Expected one reviewed enabled root backup cron.")
    path = Path(commands[matches[0]["command"]])
    for item in (path, *path.parents):
        s = await tn._read("filesystem.stat", [str(item)])
        if (not isinstance(s, dict) or s.get("realpath") != str(item)
                or s.get("uid") != 0 or s.get("acl") is not False
                or type(s.get("mode")) is not int or s["mode"] & 0o022
                or s.get("type") != ("FILE" if item == path else "DIRECTORY")
                or (item == path and (s.get("is_mountpoint") is not False
                    or type(s.get("size")) is not int or s["size"] <= 0))):
            raise ValueError("Unsafe backup helper or ancestor metadata.")
    return matches[0]["id"]


async def protection(profile):
    spec = profile_spec(profile)
    pools = await tn._read("pool.query", [])
    if not isinstance(pools, list) or not all(any(isinstance(p, dict)
            and p.get("name") == name and p.get("status") == "ONLINE"
            and p.get("healthy") is True for p in pools) for name in ("USB_Storage_Space", "Backup")):
        return False
    for dataset in spec["datasets"]:
        row = await tn._exact_dataset(dataset)
        replica = await tn._exact_dataset(BACKUP + dataset[len(PARENT):])
        # Available is a ZFS property; fail closed on unsupported or small capacity.
        for item in (row, replica):
            avail = item.get("available", {})
            try:
                if int(avail.get("rawvalue", 0)) < 2 * 1024**3:
                    return False
            except (TypeError, ValueError, AttributeError):
                return False
    tasks = await tn._read("pool.snapshottask.query", [])
    reps = await tn._read("replication.query", [])
    if not isinstance(tasks, list) or not isinstance(reps, list) or not any(
        isinstance(t, dict) and t.get("enabled") is True and t.get("recursive") is True
        and t.get("dataset") == PARENT for t in tasks):
        return False
    matches = [t for t in reps if isinstance(t, dict) and
               t.get("source_datasets") == [PARENT] and t.get("target_dataset") == BACKUP]
    if len(matches) != 1:
        return False
    task = matches[0]
    state, job = task.get("state"), task.get("job")
    if (task.get("enabled") is not True or task.get("recursive") is not True
            or task.get("auto") is not True or task.get("direction") != "PUSH"
            or task.get("transport") != "LOCAL" or not isinstance(state, dict)
            or state.get("state") != "FINISHED" or
            (job is not None and (not isinstance(job, dict) or job.get("state") != "SUCCESS"))):
        return False
    last = state.get("last_snapshot")
    if not isinstance(last, str) or last.count("@") != 1:
        return False
    ds, snap = last.split("@")
    if (ds != PARENT and not ds.startswith(PARENT + "/")) or not re.fullmatch(
            r"auto-[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}", snap):
        return False
    for dataset in spec["datasets"]:
        if not await replicated_snapshot(dataset, BACKUP + dataset[len(PARENT):], snap):
            return False
    restore = await tn._db_restore_evidence(profile)
    return (restore.get("evidence_metadata_verified") is True
            and restore.get("last_success_within_8d") is True)


def job_method(record):
    return "app.upgrade" if record["phase"] == "UPGRADE" else "cronjob.run"


async def job_state(path, record):
    if record.get("terminal_state") in {"SUCCESS", "FAILED", "ABORTED"}:
        return record["terminal_state"]
    jid = record.get("job_id")
    if type(jid) is not int or jid < 1:
        return "SUBMISSION_UNKNOWN"
    method = job_method(record)
    async with asyncio.timeout(20):
        async with tn._ADMIN_SESSION.use(tn._write_credentials()) as session:
            rows = await session.call("core.get_jobs", [[["id", "=", jid]], {"limit": 2}])
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return "UNKNOWN"
    row = rows[0]
    args = row.get("arguments")
    expected = profile_spec(record["profile"])["app"] if method == "app.upgrade" else record["cron_id"]
    if (row.get("id") != jid or row.get("method") != method or not isinstance(args, list)
            or not args or args[0] != expected):
        return "IDENTITY_UNVERIFIED"
    if method == "app.upgrade" and (len(args) < 2 or not isinstance(args[1], dict)
            or args[1].get("app_version") != record["target"]):
        return "IDENTITY_UNVERIFIED"
    started = row.get("time_started")
    if isinstance(started, dict):
        millis = started.get("$date")
        if type(millis) not in (int, float):
            return "UNKNOWN"
        try:
            started = datetime.fromtimestamp(millis / 1000, tz=timezone.utc).isoformat()
        except (ValueError, OverflowError, OSError):
            return "UNKNOWN"
    start, submitted = tn._utc_parse(started), tn._utc_parse(record["submitted_at"])
    state = row.get("state")
    if state not in {"WAITING", "RUNNING", "SUCCESS", "FAILED", "ABORTED"}:
        return "UNKNOWN"
    if start is None:
        return state if state == "WAITING" else "IDENTITY_UNVERIFIED"
    if (start - submitted).total_seconds() < -5:
        return "IDENTITY_UNVERIFIED"
    if state in {"SUCCESS", "FAILED", "ABORTED"}:
        record["terminal_state"] = state
        save(path, record)
    return state


async def archive_after(record):
    evidence = await tn._db_archive_evidence(record["profile"])
    stamp = tn._utc_parse(evidence.get("latest_archive_utc"))
    submitted = tn._utc_parse(record["submitted_at"])
    now = tn._utc_now()
    if (evidence.get("archive_metadata_verified") is True and stamp is not None
            and submitted is not None and submitted <= stamp <= now
            and (now - stamp).total_seconds() <= 7200):
        return stamp.isoformat()
    return None


async def submit(path, record):
    method = job_method(record)
    params = ([profile_spec(record["profile"])["app"],
               {"app_version": record["target"], "values": {}, "snapshot_hostpaths": False}]
              if method == "app.upgrade" else [record["cron_id"], True])
    # Caller has already saved a durable fence; no automatic replay.
    jid = await tn._admin_exchange(method, params)
    if type(jid) is not int or jid < 1:
        raise RuntimeError("Unexpected job identifier; inspect before retry.")
    record["job_id"] = jid
    save(path, record)
    return {"phase": record["phase"], "job_id": jid, "state": "SUBMITTED"}


async def preflight(profile, source, target):
    path = receipt_path(profile, source, target)
    checks = {"previous_attempts_clear": previous_clear(profile, path),
              "new_attempt": load(path) is None, "exact_catalog_and_runtime": False,
              "reviewed_backup_cron": False, "recent_replica_and_restore_evidence": False}
    result = {}
    try:
        p = await plan(profile, source, target)
        checks["exact_catalog_and_runtime"] = True
        result.update({k: p[k] for k in ("source_upstream", "target_upstream", "source_db")})
    except (ValueError, RuntimeError, OSError, TypeError, AttributeError):
        pass
    try:
        await safe_cron(profile)
        checks["reviewed_backup_cron"] = True
    except (ValueError, RuntimeError, OSError):
        pass
    try:
        checks["recent_replica_and_restore_evidence"] = await protection(profile)
    except (ValueError, RuntimeError, OSError, TypeError, AttributeError):
        pass
    return {"profile": profile, "enabled": enabled(profile), "checks": checks,
            "preflight_passed": all(checks.values()), **result,
            "coverage": "Readiness only; owner must review target catalog DB images, private recovery config, installed backup helper bytes and release notes."}


async def step(profile, source, target, action, confirm, helper_reviewed=False,
               release_config_reviewed=False, recovery_reviewed=False, reviewed_db_tag=""):
    phases = {"backup": "BACKUP", "upgrade": "UPGRADE", "postbackup": "POSTBACKUP"}
    if action not in phases:
        raise ValueError("Unknown catalog operation.")
    phase = phases[action]
    gate(profile, source, target, phase, confirm)
    if helper_reviewed is not True:
        raise ValueError("Installed backup helper bytes require review.")
    path = receipt_path(profile, source, target)
    async with LOCK:
        if not previous_clear(profile, path):
            raise ValueError("Prior catalog operation unresolved.")
        record = load(path)
        if phase == "BACKUP":
            if record is not None or not (await preflight(profile, source, target))["preflight_passed"]:
                raise ValueError("Backup preflight incomplete or attempt exists.")
            record = await plan(profile, source, target)
            record.update(phase=phase, cron_id=await safe_cron(profile),
                          submitted_at=tn._utc_now().isoformat(), job_id=None)
            save(path, record, initial=True)
            return await submit(path, record)
        if record is None:
            raise ValueError("No tracked pre-upgrade backup.")
        if phase == "UPGRADE":
            if (record["phase"] != "BACKUP" or release_config_reviewed is not True
                    or recovery_reviewed is not True):
                raise ValueError("Release, catalog database image and recovery review required.")
            if not re.fullmatch(r"postgres:18\.[0-9]{1,3}-trixie", reviewed_db_tag):
                raise ValueError("Explicit reviewed target PostgreSQL 18 trixie tag required.")
            if int(reviewed_db_tag.split(".")[1].split("-")[0]) < int(record["source_db"].split(".")[1].split("-")[0]):
                raise ValueError("Database downgrade not supported.")
            if await job_state(path, record) != "SUCCESS" or not await archive_after(record):
                raise ValueError("Fresh successful tracked backup required.")
            current = await plan(profile, source, target)
            if any(current[k] != record[k] for k in current) or not await protection(profile):
                raise ValueError("Configuration, runtime, target or protection changed.")
            stamp = tn._utc_now()
            backup_archive = await archive_after(record)
            if not backup_archive:
                raise ValueError("Tracked backup no longer fresh.")
            record.update(phase=phase, backup_job_id=record["job_id"],
                          backup_archive_utc=backup_archive, reviewed_db_tag=reviewed_db_tag,
                          submitted_at=stamp.isoformat(), job_id=None, terminal_state=None, snapshots=[])
            save(path, record)
            name = "before-catalog-" + stamp.strftime("%Y%m%dT%H%M%S%fZ")
            for ds in profile_spec(profile)["datasets"]:
                await tn._exact_dataset(ds)
                ident = ds + "@" + name
                result = await tn._admin_rpc("pool.snapshot.create", [
                    {"dataset": ds, "name": name, "recursive": False}])
                rows = await tn._read("pool.snapshot.query", [[["id", "=", ident]], {"limit": 2}])
                if (not isinstance(result, dict) or result.get("id") != ident
                        or not isinstance(rows, list) or len(rows) != 1 or rows[0].get("id") != ident):
                    raise RuntimeError("Recovery snapshot not verified; inspect before retry.")
                record["snapshots"].append(ident)
                save(path, record)
            current = await plan(profile, source, target)
            if any(current[k] != record[k] for k in current):
                raise ValueError("Configuration changed during snapshot preparation.")
            age = (tn._utc_now() - tn._utc_parse(backup_archive)).total_seconds()
            if not 0 <= age <= 7200:
                raise ValueError("Backup freshness expired.")
            record["submitted_at"] = tn._utc_now().isoformat()
            save(path, record)
            return await submit(path, record)
        if record["phase"] != "UPGRADE" or await job_state(path, record) != "SUCCESS":
            raise ValueError("Tracked upgrade not successfully completed.")
        db = await runtime(profile, target, record["target_upstream"])
        if DB_IMAGE.fullmatch(db)[1] != record["reviewed_db_tag"]:
            raise ValueError("Unexpected deployed database tag; inspect before continuing.")
        record.update(phase=phase, upgrade_job_id=record["job_id"],
                      cron_id=await safe_cron(profile), submitted_at=tn._utc_now().isoformat(),
                      job_id=None, terminal_state=None)
        save(path, record)
        return await submit(path, record)


async def status(profile, source, target):
    path = receipt_path(profile, source, target)
    async with LOCK:
        r = load(path)
        if r is None:
            return {"phase": "NOT_STARTED"}
        state = await job_state(path, r)
        target_running = None
        if r["phase"] in {"UPGRADE", "POSTBACKUP", "COMPLETE"}:
            try:
                db = await runtime(profile, target, r["target_upstream"])
                target_running = DB_IMAGE.fullmatch(db)[1] == r["reviewed_db_tag"]
            except (ValueError, RuntimeError, OSError, TypeError, AttributeError):
                target_running = False
        archive = await archive_after(r) if state == "SUCCESS" and r["phase"] in {"BACKUP", "POSTBACKUP"} else None
        if r["phase"] == "POSTBACKUP" and archive and target_running is True:
            r.update(phase="COMPLETE", post_archive_utc=archive)
            save(path, r)
        return {"phase": r["phase"], "job_id": r["job_id"], "job_state": state,
                "target_running": target_running, "snapshot_count": len(r.get("snapshots", [])),
                "fresh_tracked_archive": bool(archive),
                "post_upgrade_backup_verified": r["phase"] == "COMPLETE",
                "coverage": "Job, runtime, mounts and archive metadata; not application login, full restore, or proof of target image review."}


def register(mcp):
    @mcp.tool
    async def truenas_catalog_patch_preflight(profile: str, source_version: str, target_version: str):
        """Inspect the reviewed Authentik catalog next-patch plan and recovery prerequisites; read only."""
        async with LOCK:
            return await preflight(profile, source_version, target_version)

    @mcp.tool
    async def truenas_catalog_patch_step(profile: str, source_version: str, target_version: str,
            action: str, confirmation: str, helper_reviewed: bool = False,
            release_config_reviewed: bool = False, recovery_reviewed: bool = False,
            reviewed_db_tag: str = ""):
        """Submit one reviewed backup, upgrade or postbackup stage. Exact confirmation catalog:profile:source:target:action. No arbitrary target, major release, or rollback."""
        return await step(profile, source_version, target_version, action, confirmation,
            helper_reviewed, release_config_reviewed, recovery_reviewed, reviewed_db_tag)

    @mcp.tool
    async def truenas_catalog_patch_status(profile: str, source_version: str, target_version: str):
        """Track the exact catalog maintenance attempt; never retries or submits jobs."""
        return await status(profile, source_version, target_version)
