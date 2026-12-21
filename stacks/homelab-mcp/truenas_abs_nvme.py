"""Fixed two-leaf Audiobookshelf migration. No arbitrary paths, overwrite or replay."""
import asyncio
import copy
import json
import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path

import truenas_read as tn
from truenas_nvme import (digest, catalog_user_values, replicated_snapshot,
                          snapshot_guid, latest_snapshot, unchanged, written_since)
from truenas_operations_diagnostics import migration_preview, ABS_KEEP

APP = "audiobookshelf"
VERSION = "1.6.29"
SOURCE = "USB_Storage_Space/appdata/" + APP
PARENT = "NVMe/appdata"
TARGET = PARENT + "/" + APP
BACKUP = "Backup/NVMe-appdata"
LEAVES = ("config", "metadata")
RECEIPT = Path("/data/nvme-audiobookshelf-pilot.json")
LOCK = asyncio.Lock()
SNAP = re.compile(r"before-nvme-abs-[0-9]{8}T[0-9]{12}Z")
AUTO = re.compile(r"auto-[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}")


def enabled():
    return os.getenv("TRUENAS_NVME_AUDIOBOOKSHELF_ENABLED") == "true"


def gate(action, confirmation):
    if not enabled() or confirmation != "nvme:audiobookshelf:" + action:
        raise ValueError("Audiobookshelf pilot disabled or confirmation incorrect.")
    tn._allowed_target("TRUENAS_ADMIN_APPS", APP, APP)
    for child in LEAVES:
        ds = SOURCE + "/" + child
        tn._allowed_target("TRUENAS_ADMIN_SNAPSHOT_DATASETS", ds, ds)


def revised_config(config):
    """Change two host paths only. Reject unexpected media/storage structure."""
    try:
        storage = config["storage"]
        if set(storage) != {"config", "metadata", "additional_storage"}:
            raise ValueError
        for child in LEAVES:
            host = storage[child]
            if (host["type"] != "host_path"
                    or host["host_path_config"]["path"] != "/mnt/" + SOURCE + "/" + child
                    or host["host_path_config"]["acl_enable"] is not False):
                raise ValueError
        extra = storage["additional_storage"]
        if not isinstance(extra, list) or len(extra) != 2:
            raise ValueError
        seen = {}
        for row in extra:
            mount = row["mount_path"]
            if (mount not in ABS_KEEP or mount in seen or row["type"] != "host_path"
                    or row["host_path_config"]["path"] != ABS_KEEP[mount]
                    or row["host_path_config"]["acl_enable"] is not False
                    or row["read_only"] is not (mount == "/mnt/shared/audiobooks")):
                raise ValueError
            seen[mount] = True
        if config["run_as"]["user"] != 1000 or config["run_as"]["group"] != 1000:
            raise ValueError
        updated = copy.deepcopy(config)
        for child in LEAVES:
            updated["storage"][child]["host_path_config"]["path"] = "/mnt/" + TARGET + "/" + child
        return updated
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ValueError("Unexpected Audiobookshelf storage or ownership configuration.") from None


async def app_config(state):
    rows = await tn._read("app.query", [[["id", "=", APP]], {"limit": 2,
        "extra": {"retrieve_config": True, "include_app_schema": False}}])
    if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
            or rows[0].get("id") != APP or rows[0].get("version") != VERSION
            or rows[0].get("custom_app") is not False or rows[0].get("state") != state
            or not isinstance(rows[0].get("config"), dict)):
        raise ValueError("Unexpected app identity, version or state.")
    return rows[0]["config"]


async def mounts_match(parent):
    runtime = await tn._app_mounts(APP)
    expected = {"/" + child: "/mnt/" + parent + "/" + child for child in LEAVES}
    expected.update(ABS_KEEP)
    rows = runtime.get("containers")
    if runtime.get("state") != "RUNNING" or not isinstance(rows, list) or len(rows) != 1:
        return False
    mounts = rows[0].get("mounts")
    return (rows[0].get("service") == APP and isinstance(mounts, list)
            and len(mounts) == len(expected) and all(m.get("type") == "bind" for m in mounts)
            and {m.get("destination"): m.get("source") for m in mounts} == expected)


def excludes_clear(row, paths):
    excluded = row.get("exclude")
    return isinstance(excluded, list) and all(isinstance(x, str) for x in excluded) and not any(
        path == x or path.startswith(x + "/") or x.startswith(path + "/")
        for path in paths for x in excluded)


async def backup_policy(post_after=None):
    tasks = await tn._read("pool.snapshottask.query", [])
    reps = await tn._read("replication.query", [])
    if not isinstance(tasks, list) or not isinstance(reps, list):
        return False
    for root, replica, leaves in (
            ("USB_Storage_Space/appdata", "Backup/appdata", [SOURCE + "/" + c for c in LEAVES]),
            (PARENT, BACKUP, [TARGET + "/" + c for c in LEAVES])):
        matched = [t for t in reps if t.get("source_datasets") == [root] and t.get("target_dataset") == replica]
        if len(matched) != 1:
            return False
        rep = matched[0]
        if (rep.get("enabled") is not True or rep.get("recursive") is not True
                or rep.get("auto") is not True or rep.get("transport") != "LOCAL"
                or rep.get("direction") != "PUSH" or not excludes_clear(rep, leaves)):
            return False
        task_ids = rep.get("periodic_snapshot_tasks")
        # API represents associations as IDs or expanded task objects.
        if not isinstance(task_ids, list):
            return False
        ids = [x.get("id") if isinstance(x, dict) else x for x in task_ids]
        if not any(t.get("id") in ids and t.get("dataset") == root
                   and t.get("enabled") is True and t.get("recursive") is True
                   and excludes_clear(t, leaves) for t in tasks):
            return False
        state, job = rep.get("state"), rep.get("job")
        if (not isinstance(state, dict) or state.get("state") != "FINISHED"
                or (job is not None and (not isinstance(job, dict) or job.get("state") != "SUCCESS"))):
            return False
        last = state.get("last_snapshot")
        if not isinstance(last, str) or last.count("@") != 1:
            return False
        ds, snap = last.split("@")
        if (ds != root and not ds.startswith(root + "/")) or not AUTO.fullmatch(snap):
            return False
        if root == PARENT and post_after is None:
            if not await replicated_snapshot(root, replica, snap):
                return False
        else:
            for leaf in leaves:
                after = post_after if root == PARENT else None
                if not await replicated_snapshot(leaf, replica + leaf[len(root):], snap, not_before=after):
                    return False
    return True


async def healthy_pools():
    pools = await tn._read("pool.query", [])
    return isinstance(pools, list) and all(any(
        p.get("name") == n and p.get("status") == "ONLINE" and p.get("healthy") is True
        for p in pools if isinstance(p, dict)) for n in ("USB_Storage_Space", "NVMe", "Backup"))


def owned(s):
    return (s.get("uid") == 1000 and s.get("gid") == 1000 and s.get("acl") is False
            and s.get("type") == "DIRECTORY" and s.get("is_mountpoint") is True
            and s.get("mode") == 0o40700)


async def absent_target(child):
    if await tn._exact_dataset(TARGET + "/" + child, required=False) is not None:
        return False
    return await tn._read("filesystem.listdir", ["/mnt/" + TARGET,
        [["name", "=", child]], {"limit": 2, "select": ["name"]}]) == []


async def leaf_source(child):
    ds = SOURCE + "/" + child
    row = await tn._exact_dataset(ds)
    children = await tn._read("pool.dataset.query", [[["id", "^", ds + "/"]],
        {"limit": 1, "extra": {"flat": True, "retrieve_user_props": False}}])
    return (children == [] and row.get("encrypted") is False
            and (row.get("acltype") or {}).get("value", "").lower() == "posix"
            and owned((await tn._dataset_root_stat(ds))["stat"]))


async def parent_ready():
    row = await tn._exact_dataset(TARGET, required=False)
    if not row or row.get("encrypted") is not False:
        return False
    await tn._dataset_root_stat(TARGET)
    return True


async def preflight():
    checks = {k: False for k in ("exact_catalog_config", "exact_running_mounts",
        "target_parent_ready", "source_leaves", "targets_absent", "backup_policy",
        "healthy_pools", "snapshot_verification_supported", "no_prior_attempt")}
    checks["no_prior_attempt"] = not RECEIPT.exists() and not RECEIPT.is_symlink()
    checks["administrative_scope_ready"] = False
    try:
        gate("stop", "nvme:audiobookshelf:stop")
        checks["administrative_scope_ready"] = True
    except (ValueError, RuntimeError, OSError):
        pass
    try:
        catalog_user_values(revised_config(await app_config("RUNNING")))
        checks["exact_catalog_config"] = True
        checks["exact_running_mounts"] = await mounts_match(SOURCE)
        checks["healthy_pools"] = await healthy_pools()
        checks["backup_policy"] = await backup_policy()
        checks["source_leaves"] = all([await leaf_source(c) for c in LEAVES])
        checks["target_parent_ready"] = await parent_ready()
        if checks["target_parent_ready"]:
            checks["targets_absent"] = all([await absent_target(c) for c in LEAVES])
        supported = []
        for child in LEAVES:
            ds = SOURCE + "/" + child
            latest = await latest_snapshot(ds)
            supported.append(latest is not None and
                             await written_since(ds, latest[0], latest[1]) is not None)
        checks["snapshot_verification_supported"] = all(supported)
    except (ValueError, RuntimeError, KeyError, TypeError, AttributeError, OSError):
        pass
    return {"app": APP, "version": VERSION, "enabled": enabled(), "checks": checks,
            "preflight_passed": all(checks.values()),
            "coverage": "Read-only fixed profile. Owner must create empty NVMe parent, verify recovery and stop other writers; SQLite review occurs after both copies, before cutover."}


def save(record, initial=False):
    path = RECEIPT if initial else RECEIPT.with_name(RECEIPT.name + "." + secrets.token_hex(8))
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f)
            f.flush()
            os.fsync(f.fileno())
        if not initial:
            os.replace(path, RECEIPT)
        fd = os.open(RECEIPT.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if not initial:
            path.unlink(missing_ok=True)


def load():
    try:
        fd = os.open(RECEIPT, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, encoding="utf-8") as f:
        record = json.load(f)
    if (not isinstance(record, dict) or record.get("profile") != APP
            or not isinstance(record.get("snapshot"), str) or not SNAP.fullmatch(record["snapshot"])):
        raise ValueError("Invalid receipt; no retry.")
    return record


def replication_args(child, snapshot):
    if child not in LEAVES or not SNAP.fullmatch(snapshot):
        raise ValueError("Unexpected replication target.")
    return {"direction": "PUSH", "transport": "LOCAL", "source_datasets": [SOURCE + "/" + child],
            "target_dataset": TARGET + "/" + child, "recursive": False, "properties": True,
            "replicate": False, "name_regex": "^" + snapshot + "$", "allow_from_scratch": False,
            "only_from_scratch": True, "readonly": "IGNORE", "retention_policy": "NONE",
            "exclude_mountpoint_property": True, "mount": True}


METHODS = {"STOP": "app.stop", "COPY_CONFIG": "replication.run_onetime",
           "COPY_METADATA": "replication.run_onetime", "SWITCH": "app.update", "START": "app.start"}


async def submit(record, phase, params):
    method = METHODS[phase]
    record.update(phase=phase, job_id=None, submitted_at=datetime.now(timezone.utc).isoformat())
    save(record)
    async with asyncio.timeout(30):
        async with tn._ADMIN_SESSION.use(tn._write_credentials()) as session:
            jid = await session.call(method, params)
    if type(jid) is not int or jid < 1:
        raise ValueError("Job identity unavailable; inspect, never replay.")
    record["job_id"] = jid
    save(record)
    return {"phase": phase, "job_id": jid, "state": "SUBMITTED"}


async def job_state(record):
    if record is None:
        return "NOT_STARTED"
    jid, phase = record.get("job_id"), record.get("phase")
    if type(jid) is not int or jid < 1 or phase not in METHODS:
        return "UNKNOWN"
    async with asyncio.timeout(20):
        async with tn._ADMIN_SESSION.use(tn._write_credentials()) as session:
            rows = await session.call("core.get_jobs", [[["id", "=", jid]], {"limit": 2}])
    if not isinstance(rows, list) or len(rows) != 1:
        return "UNKNOWN"
    row = rows[0]
    args = row.get("arguments")
    if row.get("id") != jid or row.get("method") != METHODS[phase] or not isinstance(args, list) or not args:
        return "UNKNOWN"
    if phase.startswith("COPY_"):
        expected = replication_args(phase[5:].lower(), record["snapshot"])
        if not isinstance(args[0], dict) or any(args[0].get(k) != v for k, v in expected.items()):
            return "UNKNOWN"
    elif args[0] != APP:
        return "UNKNOWN"
    started = row.get("time_started")
    if isinstance(started, dict):
        millis = started.get("$date")
        if type(millis) not in (int, float):
            return "UNKNOWN"
        started = datetime.fromtimestamp(millis / 1000, tz=timezone.utc).isoformat()
    start, submitted = tn._utc_parse(started), tn._utc_parse(record.get("submitted_at"))
    if not start or not submitted or (start - submitted).total_seconds() < -5:
        return "UNKNOWN"
    return row.get("state") if row.get("state") in {"SUCCESS", "FAILED", "ABORTED", "RUNNING", "WAITING"} else "UNKNOWN"


async def verify_copy(record, child):
    src, dst = SOURCE + "/" + child, TARGET + "/" + child
    a, b = await tn._exact_dataset(src), await tn._exact_dataset(dst)
    if a.get("encrypted") is not False or b.get("encrypted") is not False:
        raise ValueError("Unexpected encryption.")
    for prop in ("acltype", "aclmode", "xattr", "readonly"):
        if (a.get(prop) or {}).get("value") != (b.get(prop) or {}).get("value"):
            raise ValueError("Copied filesystem properties differ.")
    if (b.get("readonly") or {}).get("value", "").lower() != "off":
        raise ValueError("Destination not writable.")
    if not all([owned((await tn._dataset_root_stat(ds))["stat"]) for ds in (src, dst)]):
        raise ValueError("Copied ownership differs.")
    guid = record.get("guids", {}).get(child)
    snap = record["snapshot"]
    if (type(guid) is not int or guid <= 0 or await snapshot_guid(src, snap) != guid
            or await snapshot_guid(dst, snap) != guid or not await unchanged(src, snap, guid)
            or not await unchanged(dst, snap, guid)):
        raise ValueError("Copy identity or unchanged-data verification failed.")


async def step(action, confirmation, recovery_reviewed=False, sqlite_reviewed=False):
    if action not in {"stop", "copy-config", "copy-metadata", "switch", "start"}:
        raise ValueError("Unknown fixed stage.")
    gate(action, confirmation)
    async with LOCK:
        record = load()
        if action == "stop":
            if record is not None or recovery_reviewed is not True or not (await preflight())["preflight_passed"]:
                raise ValueError("Recovery review or preflight incomplete.")
            config = await app_config("RUNNING")
            new = revised_config(config)
            if not await mounts_match(SOURCE):
                raise ValueError("Mounts changed.")
            record = {"profile": APP, "snapshot": "before-nvme-abs-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"),
                      "source_hash": digest(config), "target_hash": digest(new),
                      "target_user_hash": digest(catalog_user_values(new)), "guids": {},
                      "phase": "PREPARE", "job_id": None}
            save(record, initial=True)
            return await submit(record, "STOP", [APP])
        prior = {"copy-config": "STOP", "copy-metadata": "COPY_CONFIG",
                 "switch": "COPY_METADATA", "start": "SWITCH"}[action]
        if record is None or record.get("phase") != prior or await job_state(record) != "SUCCESS":
            raise ValueError("Prior stage not verified; no replay.")
        if action == "start":
            state = await tn._app_state(APP)
            if state == "RUNNING":
                if (not await mounts_match(TARGET) or
                        digest(catalog_user_values(await app_config("RUNNING"))) != record["target_user_hash"]):
                    raise ValueError("Running target differs; owner inspection required.")
                return {"state": "ALREADY_RUNNING", "phase": "SWITCH"}
            if digest(catalog_user_values(await app_config("STOPPED"))) != record["target_user_hash"]:
                raise ValueError("Updated config differs; no start.")
            for child in LEAVES:
                await verify_copy(record, child)
            return await submit(record, "START", [APP])
        config = await app_config("STOPPED")
        new = revised_config(config)
        if (digest(config) != record["source_hash"] or digest(new) != record["target_hash"]
                or not await backup_policy() or not await healthy_pools() or not await parent_ready()):
            raise ValueError("Configuration, backup policy or pools changed.")
        if action in {"copy-config", "copy-metadata"}:
            child = action[5:]
            if child == "metadata":
                await verify_copy(record, "config")
            if not await leaf_source(child) or not await absent_target(child):
                raise ValueError("Source or destination changed.")
            record.update(phase="SNAPSHOT_" + child.upper(), job_id=None)
            save(record)
            ds = SOURCE + "/" + child
            snap = record["snapshot"]
            result = await tn._admin_rpc("pool.snapshot.create", [{"dataset": ds, "name": snap, "recursive": False}])
            if not isinstance(result, dict) or result.get("id") != ds + "@" + snap:
                raise ValueError("Snapshot creation not verified.")
            record["guids"][child] = await snapshot_guid(ds, snap)
            save(record)
            if await tn._app_state(APP) != "STOPPED":
                raise ValueError("Source restarted.")
            return await submit(record, "COPY_" + child.upper(), [replication_args(child, snap)])
        if sqlite_reviewed is not True or recovery_reviewed is not True:
            raise ValueError("Owner must independently verify both stopped SQLite copies and recovery before cutover.")
        for child in LEAVES:
            await verify_copy(record, child)
        if await tn._app_state(APP) != "STOPPED":
            raise ValueError("Source restarted.")
        return await submit(record, "SWITCH", [APP, {"values": catalog_user_values(new)}])


async def status():
    async with LOCK:
        record = load()
        running = await mounts_match(TARGET)
        result = {"profile": APP, "phase": record.get("phase") if record else None,
                  "snapshot": record.get("snapshot") if record else None,
                  "job_id": record.get("job_id") if record else None,
                  "job_state": await job_state(record), "app_state": await tn._app_state(APP),
                  "target_running": running, "post_migration_backup_verified": False}
        if running and record and record.get("phase") in {"SWITCH", "START"}:
            when = tn._utc_parse(record.get("submitted_at"))
            if when:
                try:
                    result["post_migration_backup_verified"] = await backup_policy(post_after=when.timestamp())
                except (RuntimeError, ValueError, TypeError, KeyError, AttributeError):
                    pass
        return result


def register(mcp):
    @mcp.tool
    async def truenas_abs_nvme_preflight():
        """Read-only Audiobookshelf two-leaf NVMe readiness; no changes."""
        async with LOCK:
            return await preflight()

    @mcp.tool
    async def truenas_abs_nvme_step(action: str, confirmation: str,
                                   recovery_reviewed: bool = False, sqlite_reviewed: bool = False):
        """Fixed opt-in stages stop, copy-config, copy-metadata, switch, start. Exact nvme:audiobookshelf:<action> confirmation. No overwrite or replay."""
        return await step(action, confirmation, recovery_reviewed, sqlite_reviewed)

    @mcp.tool
    async def truenas_abs_nvme_status():
        """Inspect Audiobookshelf migration job, mounts and both post-cutover replica identities."""
        return await status()
