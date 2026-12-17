"""Fixed, opt-in SATA-to-NVMe qBittorrent pilot. No arbitrary target or RPC."""
import asyncio
import copy
import hashlib
import json
import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path

import truenas_read as tn

APP = "qbittorrent"
VERSION = "1.4.25"
SOURCE = "USB_Storage_Space/appdata/qbittorrent"
PARENT = "NVMe/appdata"
TARGET = PARENT + "/qbittorrent"
DOWNLOAD = "/mnt/USB_Storage_Space/subvol-105-disk-1/data/download"
BACKUP = "Backup/NVMe-appdata"
RECEIPT = Path("/data/nvme-qbittorrent-pilot.json")
LOCK = asyncio.Lock()


def enabled():
    return os.getenv("TRUENAS_NVME_QBITTORRENT_ENABLED") == "true"


def gate(step, confirmation):
    if not enabled() or confirmation != "nvme:qbittorrent:" + step:
        raise ValueError("Fixed NVMe pilot is disabled or confirmation is incorrect.")
    tn._allowed_target("TRUENAS_ADMIN_APPS", APP, APP)
    tn._allowed_target("TRUENAS_ADMIN_SNAPSHOT_DATASETS", SOURCE, SOURCE)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode()).hexdigest()


# Fixed qBittorrent profile only. Middleware regenerates these reserved
# top-level fields during normalization. No arbitrary ix_* filtering.
# https://github.com/truenas/middleware/blob/master/src/middlewared/middlewared/plugins/apps/schema_construction_utils.py
RESERVED = {"ix_context", "ix_certificates", "ix_certificate_authorities", "ix_volumes"}


def catalog_user_values(config):
    if not isinstance(config, dict):
        raise ValueError("Invalid catalog configuration.")
    # This profile has no managed volumes or certificates. Nonempty
    # generated resources are not equivalent and must block migration.
    for name in RESERVED - {"ix_context"}:
        if name in config and config[name] != {}:
            raise ValueError("Unexpected generated certificates or volumes.")
    if "ix_context" in config and not isinstance(config["ix_context"], dict):
        raise ValueError("Unexpected generated context.")
    return {k: v for k, v in config.items() if k not in RESERVED}


def target_config_matches(record, config):
    # Old receipts lack a user-values hash; never bless an old mismatch.
    if "target_user_hash" not in record:
        return digest(config) == record["target_hash"]
    return digest(catalog_user_values(config)) == record["target_user_hash"]


def revised_config(config):
    """Copy the installed catalog values; change precisely the config host path."""
    try:
        storage = config["storage"]
        host = storage["config"]
        downloads = storage["downloads"]
        if (host["type"] != "host_path" or host["host_path_config"]["path"] != "/mnt/" + SOURCE
                or host["host_path_config"]["acl_enable"] is not False
                or downloads["type"] != "host_path"
                or downloads["host_path_config"]["path"] != DOWNLOAD
                or downloads["mount_path"] != "/downloads"
                or storage.get("additional_storage") != []):
            raise ValueError
        updated = copy.deepcopy(config)
        updated["storage"]["config"]["host_path_config"]["path"] = "/mnt/" + TARGET
        return updated
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ValueError("Installed storage differs from reviewed pilot profile.") from None


async def app_config(expected_state):
    rows = await tn._read("app.query", [[[ "id", "=", APP]], {"limit": 2,
        "extra": {"retrieve_config": True, "include_app_schema": False}}])
    if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
            or rows[0].get("id") != APP or rows[0].get("custom_app") is not False
            or rows[0].get("version") != VERSION or rows[0].get("state") != expected_state
            or not isinstance(rows[0].get("config"), dict)):
        raise ValueError("Unexpected app identity, version, config or state.")
    return rows[0]["config"]


async def exact_mounts(destination):
    runtime = await tn._app_mounts(APP)
    rows = runtime.get("volumes")
    containers = runtime.get("containers")
    expected = {(destination, "/config"), (DOWNLOAD, "/downloads")}
    return (runtime.get("state") == "RUNNING" and isinstance(rows, list)
            and len(rows) == 2 and all(x.get("type") == "bind" for x in rows)
            and {(x.get("source"), x.get("destination")) for x in rows} == expected
            and isinstance(containers, list) and len(containers) == 1
            and containers[0].get("service") == APP
            and isinstance(containers[0].get("mounts"), list)
            and len(containers[0]["mounts"]) == 2
            and {(x.get("source"), x.get("destination")) for x in containers[0]["mounts"]} == expected)


async def replicated_snapshot(source, destination, snapshot, not_before=None):
    """Exact recent snapshot identity on both pools; no live-data equivalence claim."""
    identities = []
    for dataset in (source, destination):
        ident = dataset + "@" + snapshot
        rows = await tn._read("pool.snapshot.query", [[["id", "=", ident]],
            {"limit": 2, "extra": {"properties": ["guid", "creation"]}}])
        if (not isinstance(rows, list) or len(rows) != 1
                or not isinstance(rows[0], dict) or rows[0].get("id") != ident):
            return False
        guid = tn._snapshot_number(rows[0], "guid")
        created = tn._snapshot_number(rows[0], "creation")
        if not guid or not created:
            return False
        identities.append((guid, created))
    age = datetime.now(timezone.utc).timestamp() - identities[0][1]
    return (identities[0] == identities[1] and 0 <= age <= 36 * 3600
            and (not_before is None or identities[0][1] > not_before))


async def backup_policy():
    tasks = await tn._read("pool.snapshottask.query", [])
    reps = await tn._read("replication.query", [])
    if not isinstance(tasks, list) or not isinstance(reps, list):
        return False

    def snapshots(ds):
        return any(isinstance(t, dict) and t.get("enabled") is True
                   and t.get("recursive") is True and t.get("dataset") == ds for t in tasks)

    async def replica(src, dst, leaf, backup_leaf):
        matching = [t for t in reps if isinstance(t, dict)
                    and t.get("source_datasets") == [src] and t.get("target_dataset") == dst]
        if len(matching) != 1:
            return False
        t = matching[0]
        if (t.get("enabled") is not True or t.get("recursive") is not True
                or t.get("direction") != "PUSH" or t.get("transport") != "LOCAL"
                or t.get("auto") is not True):
            return False
        # TrueNAS 27 retains FINISHED task state when the transient job is gone.
        # A failed/running job is never overridden by a prior success.
        job = t.get("job")
        state = t.get("state")
        if (not isinstance(state, dict) or state.get("state") != "FINISHED"
                or (job is not None and (not isinstance(job, dict) or job.get("state") != "SUCCESS"))):
            return False
        last = state.get("last_snapshot")
        if not isinstance(last, str) or last.count("@") != 1:
            return False
        dataset, snap = last.split("@")
        if (dataset != src and not dataset.startswith(src + "/")) or not re.fullmatch(
                r"auto-[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}", snap):
            return False
        # Recursive tasks may report another descendant as last_snapshot.
        # Verify the pilot's own snapshot (or the empty NVMe parent) at that name.
        return await replicated_snapshot(leaf, backup_leaf, snap)

    return (snapshots("USB_Storage_Space/appdata") and snapshots(PARENT)
            and await replica("USB_Storage_Space/appdata", "Backup/appdata",
                              SOURCE, "Backup/appdata/qbittorrent")
            and await replica(PARENT, BACKUP, PARENT, BACKUP))


async def source_leaf():
    source = await tn._exact_dataset(SOURCE)
    await tn._exact_dataset(PARENT)
    if source.get("children") not in ([], None):
        raise ValueError("Unexpected source child datasets.")
    children = await tn._read("pool.dataset.query", [[["id", "^", SOURCE + "/"]],
        {"limit": 1, "extra": {"flat": True, "retrieve_user_props": False}}])
    if children != []:
        raise ValueError("Source is not an isolated leaf dataset.")
    if (source.get("acltype") or {}).get("value", "").lower() != "posix":
        raise ValueError("Unexpected source ACL type.")
    if source.get("encrypted") is not False:
        raise ValueError("Encrypted or unknown source requires separate review.")
    if await tn._exact_dataset(TARGET, required=False) is not None:
        raise ValueError("Destination already exists; no overwrite permitted.")
    # Detect untracked directories or symlinks at the receive path.
    entries = await tn._read("filesystem.listdir", ["/mnt/" + PARENT,
        [["name", "=", APP]], {"limit": 2, "select": ["name"]}])
    if entries != []:
        raise ValueError("Destination path already exists.")
    return source


async def preflight():
    checks = {"exact_running_mounts": False, "catalog_values": False,
              "source_leaf_and_absent_target": False, "backup_policy": False,
              "healthy_pools": False, "snapshot_verification_supported": False,
              "source_root_owned": False, "no_prior_attempt": not RECEIPT.exists()}
    try:
        checks["exact_running_mounts"] = await exact_mounts("/mnt/" + SOURCE)
        catalog_user_values(revised_config(await app_config("RUNNING")))
        checks["catalog_values"] = True
        await source_leaf()
        checks["source_leaf_and_absent_target"] = True
        checks["source_root_owned"] = tn._qbit_owned((await tn._dataset_root_stat(SOURCE))["stat"])
        await tn._dataset_root_stat(PARENT)
        latest = await latest_snapshot(SOURCE)
        if latest is not None:
            snap, guid, _ = latest
            checks["snapshot_verification_supported"] = (
                await written_since(SOURCE, snap, guid) is not None)
        checks["backup_policy"] = await backup_policy()
        pools = await tn._read("pool.query", [])
        checks["healthy_pools"] = all(any(p.get("name") == n and p.get("status") == "ONLINE"
              and p.get("healthy") is True for p in pools)
              for n in ("USB_Storage_Space", "NVMe", "Backup"))
    except (RuntimeError, ValueError, TypeError, AttributeError, KeyError):
        pass
    return {"app": APP, "version": VERSION, "source": SOURCE, "target": TARGET,
            "enabled": enabled(), "checks": checks, "preflight_passed": all(checks.values()),
            "coverage": "Read-only. Owner verifies current independent recovery and no other writers. "
                        "Requires recent matching SATA pilot and NVMe parent backup snapshot identities; not a restored copy."}


def save(record, initial=False):
    # Durable attempt fence; no automatic replay after lost response.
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
    except OSError:
        raise RuntimeError("Cannot persist pilot receipt; inspect before retry.") from None
    finally:
        if not initial:
            path.unlink(missing_ok=True)


def load():
    try:
        with RECEIPT.open(encoding="utf-8") as f:
            record = json.load(f)
    except FileNotFoundError:
        return None
    if (not isinstance(record, dict) or record.get("profile") != APP
            or not re.fullmatch(r"before-nvme-qbit-[0-9]{8}T[0-9]{12}Z", record.get("snapshot", ""))):
        raise ValueError("Invalid migration receipt; owner review required.")
    return record


def replication_args(snapshot):
    if not re.fullmatch(r"before-nvme-qbit-[0-9]{8}T[0-9]{12}Z", snapshot):
        raise ValueError("Invalid pilot snapshot name.")
    return {"direction": "PUSH", "transport": "LOCAL", "source_datasets": [SOURCE],
            "target_dataset": TARGET, "recursive": False, "properties": True,
            "replicate": False, "name_regex": "^" + snapshot + "$",
            "allow_from_scratch": False, "only_from_scratch": True,
            "readonly": "IGNORE", "retention_policy": "NONE",
            "exclude_mountpoint_property": True, "mount": True}


async def submit(record, phase, method, params):
    # Internal fixed dispatch only. Every call site constructs exact arguments.
    if method not in {"app.stop", "replication.run_onetime", "app.update", "app.start"}:
        raise ValueError("Unexpected pilot operation.")
    record.update(phase=phase, job_id=None, submitted_at=datetime.now(timezone.utc).isoformat())
    save(record)
    async with asyncio.timeout(30):
        async with tn._ADMIN_SESSION.use(tn._write_credentials()) as session:
            job_id = await session.call(method, params)
    if type(job_id) is not int or job_id < 1:
        raise RuntimeError("Unexpected job ID; inspect before retry.")
    record["job_id"] = job_id
    save(record)
    return {"phase": phase, "job_id": job_id, "state": "SUBMITTED"}


METHODS = {"STOP": "app.stop", "COPY": "replication.run_onetime",
           "SWITCH": "app.update", "START": "app.start"}


async def job_state(record):
    if record is None:
        return "NOT_STARTED"
    jid = record.get("job_id")
    method = METHODS.get(record.get("phase"))
    if type(jid) is not int or jid < 1 or method is None:
        return "UNKNOWN"
    async with asyncio.timeout(20):
        async with tn._ADMIN_SESSION.use(tn._write_credentials()) as session:
            rows = await session.call("core.get_jobs", [[["id", "=", jid]], {"limit": 2}])
    if not isinstance(rows, list) or len(rows) != 1:
        return "UNKNOWN"
    row = rows[0]
    args = row.get("arguments")
    if row.get("id") != jid or row.get("method") != method or not isinstance(args, list) or not args:
        return "UNKNOWN"
    if method == "replication.run_onetime":
        expected = replication_args(record["snapshot"])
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
    start = tn._utc_parse(started)
    submitted = tn._utc_parse(record.get("submitted_at"))
    if not start or not submitted or (start - submitted).total_seconds() < -5:
        return "UNKNOWN"
    return row.get("state") if row.get("state") in {"SUCCESS", "FAILED", "ABORTED", "RUNNING", "WAITING"} else "UNKNOWN"


async def snapshot_guid(dataset, snapshot):
    ident = dataset + "@" + snapshot
    rows = await tn._read("pool.snapshot.query", [[["id", "=", ident]],
        {"limit": 2, "extra": {"properties": ["guid"]}}])
    if not isinstance(rows, list) or len(rows) != 1 or rows[0].get("id") != ident:
        raise ValueError("Expected snapshot not verified.")
    guid = tn._snapshot_number(rows[0], "guid")
    if not guid:
        raise ValueError("Snapshot GUID unavailable.")
    return guid


async def latest_snapshot(dataset):
    """Bounded, exact dataset inventory; compare transaction groups numerically."""
    rows = await tn._read("pool.snapshot.query", [[["dataset", "=", dataset]],
        {"limit": 513, "extra": {"properties": ["guid"]}}])
    if not isinstance(rows, list) or not 1 <= len(rows) <= 512:
        return None
    seen = set()
    txgs = set()
    latest = None
    for row in rows:
        if not isinstance(row, dict):
            return None
        snap = row.get("snapshot_name")
        raw = row.get("createtxg")
        if type(raw) is int and raw > 0:
            txg = raw
        elif isinstance(raw, str) and re.fullmatch(r"[0-9]{1,20}", raw) and int(raw) > 0:
            txg = int(raw)
        else:
            return None
        guid = tn._snapshot_number(row, "guid")
        if (not isinstance(snap, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", snap)
                or row.get("id") != dataset + "@" + snap
                or row.get("dataset") != dataset or not guid
                or snap in seen or txg in txgs):
            return None
        seen.add(snap)
        txgs.add(txg)
        if latest is None or txg > latest[2]:
            latest = (snap, guid, txg)
    return latest


async def written_since(dataset, snapshot, expected_guid=None):
    # TrueNAS 27 exposes standard written but omits written@<snapshot>.
    # It is meaningful only while the exact expected snapshot is the latest.
    before = await latest_snapshot(dataset)
    if (before is None or before[0] != snapshot
            or (expected_guid is not None and before[1] != expected_guid)):
        return None
    rows = await tn._read("pool.dataset.query", [[["id", "=", dataset]],
        {"limit": 2, "extra": {"flat": True, "retrieve_user_props": False,
                               "properties": ["written"]}}])
    if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
            or rows[0].get("id") != dataset or rows[0].get("type") != "FILESYSTEM"):
        return None
    value = rows[0].get("written")
    raw = value.get("rawvalue") if isinstance(value, dict) else None
    if type(raw) is int and raw >= 0:
        written = raw
    elif isinstance(raw, str) and re.fullmatch(r"[0-9]{1,20}", raw):
        written = int(raw)
    else:
        return None
    if await latest_snapshot(dataset) != before:
        return None
    return written


async def unchanged(dataset, snapshot, expected_guid=None):
    return await written_since(dataset, snapshot, expected_guid) == 0


async def verify_copy(record):
    src = await tn._exact_dataset(SOURCE)
    dst = await tn._exact_dataset(TARGET)
    for prop in ("acltype", "aclmode", "xattr", "readonly"):
        if (src.get(prop) or {}).get("value") != (dst.get(prop) or {}).get("value"):
            raise ValueError("Replicated filesystem properties differ.")
    if (dst.get("readonly") or {}).get("value", "").lower() != "off":
        raise ValueError("Destination is not writable.")
    a = (await tn._dataset_root_stat(SOURCE))["stat"]
    b = (await tn._dataset_root_stat(TARGET))["stat"]
    if not tn._qbit_owned(a) or not tn._qbit_owned(b) or any(a.get(k) != b.get(k) for k in ("uid", "gid", "mode", "acl")):
        raise ValueError("Root ownership or permissions differ.")
    snap = record["snapshot"]
    guid = record.get("snapshot_guid")
    if (type(guid) is not int or guid <= 0
            or await snapshot_guid(SOURCE, snap) != guid
            or await snapshot_guid(TARGET, snap) != guid):
        raise ValueError("Recorded or replicated snapshot GUID differs.")
    if not await unchanged(SOURCE, snap, guid) or not await unchanged(TARGET, snap, guid):
        raise ValueError("Cannot verify both datasets unchanged since copy; no cutover.")


async def step(action, confirmation, recovery_reviewed=False):
    if action not in {"stop", "copy", "switch", "start"}:
        raise ValueError("Unknown fixed pilot stage.")
    gate(action, confirmation)
    async with LOCK:
        record = load()
        if action == "stop":
            if recovery_reviewed is not True or record is not None or not (await preflight())["preflight_passed"]:
                raise ValueError("Preflight or owner recovery review incomplete.")
            config = await app_config("RUNNING")
            new_config = revised_config(config)
            if not await exact_mounts("/mnt/" + SOURCE):
                raise ValueError("Running mounts changed.")
            record = {"profile": APP, "snapshot": "before-nvme-qbit-" +
                      datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"),
                      "source_hash": digest(config), "target_hash": digest(new_config),
                      "target_user_hash": digest(catalog_user_values(new_config)),
                      "phase": "PREPARE", "job_id": None}
            save(record, initial=True)
            return await submit(record, "STOP", "app.stop", [APP])
        prior = {"copy": "STOP", "switch": "COPY", "start": "SWITCH"}[action]
        if record is None or record.get("phase") != prior or await job_state(record) != "SUCCESS":
            raise ValueError("Previous stage not verified; no replay.")
        if action == "copy":
            config = await app_config("STOPPED")
            if digest(config) != record["source_hash"] or not await backup_policy():
                raise ValueError("Config or backup policy changed.")
            await source_leaf()
            record.update(phase="SNAPSHOT", job_id=None)
            save(record)
            result = await tn._admin_rpc("pool.snapshot.create", [{"dataset": SOURCE,
                "name": record["snapshot"], "recursive": False}])
            if not isinstance(result, dict) or result.get("id") != SOURCE + "@" + record["snapshot"]:
                raise ValueError("Snapshot creation not verified.")
            record["snapshot_guid"] = await snapshot_guid(SOURCE, record["snapshot"])
            save(record)
            if await tn._app_state(APP) != "STOPPED":
                raise ValueError("App no longer stopped.")
            return await submit(record, "COPY", "replication.run_onetime", [replication_args(record["snapshot"])])
        if action == "switch":
            config = await app_config("STOPPED")
            new_config = revised_config(config)
            if (digest(config) != record["source_hash"] or digest(new_config) != record["target_hash"]
                    or not await backup_policy()):
                raise ValueError("Config or backup policy changed.")
            await verify_copy(record)
            if await tn._app_state(APP) != "STOPPED":
                raise ValueError("App no longer stopped.")
            return await submit(record, "SWITCH", "app.update", [APP, {"values": catalog_user_values(new_config)}])
        if await tn._app_state(APP) == "RUNNING":
            if not await exact_mounts("/mnt/" + TARGET):
                raise ValueError("Running mounts differ; owner inspection required.")
            return {"phase": "SWITCH", "state": "ALREADY_RUNNING", "runtime_mounts_verified": True}
        if not target_config_matches(record, await app_config("STOPPED")):
            raise ValueError("Updated catalog configuration differs.")
        return await submit(record, "START", "app.start", [APP])


async def post_migration_backup(record):
    """Check actual NVMe leaf replica, not just the parent task."""
    if not record or record.get("phase") not in {"SWITCH", "START"}:
        return False
    submitted = tn._utc_parse(record.get("submitted_at"))
    if not submitted:
        return False
    reps = await tn._read("replication.query", [])
    if not isinstance(reps, list):
        return False
    matching = [t for t in reps if isinstance(t, dict)
                and t.get("source_datasets") == [PARENT] and t.get("target_dataset") == BACKUP]
    if len(matching) != 1:
        return False
    t = matching[0]
    state, job = t.get("state"), t.get("job")
    if (t.get("enabled") is not True or t.get("recursive") is not True
            or t.get("auto") is not True or t.get("transport") != "LOCAL"
            or t.get("direction") != "PUSH" or not isinstance(state, dict)
            or state.get("state") != "FINISHED"
            or (job is not None and (not isinstance(job, dict) or job.get("state") != "SUCCESS"))):
        return False
    last = state.get("last_snapshot")
    if not isinstance(last, str) or last.count("@") != 1:
        return False
    dataset, snap = last.split("@")
    if (dataset != PARENT and not dataset.startswith(PARENT + "/")) or not re.fullmatch(
            r"auto-[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}", snap):
        return False
    return await replicated_snapshot(TARGET, BACKUP + "/" + APP, snap,
                                     not_before=submitted.timestamp())


async def status():
    async with LOCK:
        record = load()
        result = {"profile": APP, "phase": record.get("phase") if record else None,
                  "job_id": record.get("job_id") if record else None,
                  "job_state": await job_state(record), "app_state": await tn._app_state(APP),
                  "target_running": await exact_mounts("/mnt/" + TARGET),
                  "coverage": "Job and runtime mounts only. Verify application login, downloads and "
                              "post-migration backup identity is checked separately; no restore test; source retained."}
        result["post_migration_backup_verified"] = False
        if result["target_running"]:
            try:
                result["post_migration_backup_verified"] = await post_migration_backup(record)
            except (RuntimeError, ValueError, TypeError, AttributeError, KeyError):
                pass
        return result


def register(mcp):
    @mcp.tool
    async def truenas_nvme_preflight():
        """Check the fixed qBittorrent NVMe pilot; no changes."""
        async with LOCK:
            return await preflight()

    @mcp.tool
    async def truenas_nvme_step(action: str, confirmation: str, recovery_reviewed: bool = False):
        """Run one fixed qBittorrent NVMe stage: stop, copy, switch, start. Exact nvme:qbittorrent:<action> confirmation. No arbitrary paths, overwrite or deletion."""
        return await step(action, confirmation, recovery_reviewed)

    @mcp.tool
    async def truenas_nvme_status():
        """Inspect pilot job and target runtime mounts without configuration or secrets."""
        return await status()
