"""Fixed on-demand snapshots with existing automatic local replication.

No arbitrary task IDs, policy edits, deletion, or
replay of ambiguous requests. Existing retention can expire older copies;
owner must review policy before each run. SATA has a separately confirmed fixed
scheduled replication phase. Snapshot evidence is crash-consistent.
"""
import asyncio
import hashlib
import json
import os
import re
from datetime import datetime, timezone

import truenas_read as tn
from truenas_routine_backup import LOCK, ROOT
from truenas_catalog_upgrade import save
from truenas_nvme import replicated_snapshot

PROFILES = {
    "nvme-appdata": (7, 3, "NVMe/appdata", "Backup/NVMe-appdata", True, 30, "DAY", "SOURCE", "4", "15"),
    "personal": (5, 2, "USB_Storage_Space/Personal", "Backup/Personal", False, 2, "WEEK", "CUSTOM", "4", "30"),
    "sata-appdata": (3, 1, "USB_Storage_Space/appdata", "Backup/appdata", True, 14, "DAY", "CUSTOM", "0", "0"),
}
SATA = "sata-appdata"
SATA_REPLICATION_SCHEDULE = {"hour": "4", "minute": "0", "dom": "*", "month": "*",
                             "dow": "*", "begin": "00:00", "end": "23:59"}
AUTO = re.compile(r"auto-[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}")


def spec(profile):
    if profile not in PROFILES:
        raise ValueError("Unknown fixed automatic snapshot/replication profile.")
    return PROFILES[profile]


def enabled(profile):
    spec(profile)
    return (os.getenv("TRUENAS_ADMIN_ENABLED") == "true"
            and profile in {x.strip() for x in os.getenv("TRUENAS_SNAPSHOT_BACKUP_PROFILES", "").split(",")})


def path_for(profile):
    spec(profile)
    return ROOT / ("snapshot-backup-" + profile + ".json")


def load(profile):
    path = path_for(profile)
    if not path.exists() and not path.is_symlink():
        return None
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 32768:
            raise ValueError()
        row = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(row, dict) or row.get("profile") != profile
                or row.get("state") not in ({"PENDING", "ACCEPTED", "COMPLETE",
                    "REPLICATION_PENDING", "REPLICATION_SUBMITTED"} if profile == SATA else
                    {"PENDING", "ACCEPTED", "COMPLETE"})
                or tn._utc_parse(row.get("submitted_at")) is None
                or not AUTO.fullmatch(row.get("previous_snapshot", ""))
                or not re.fullmatch(r"[0-9a-f]{64}", row.get("plan_id", ""))
                or not re.fullmatch(r"[0-9a-f]{64}", row.get("policy_hash", ""))
                or (row["state"] == "COMPLETE" and not AUTO.fullmatch(row.get("snapshot", "")))
                or (row["state"] in {"REPLICATION_PENDING", "REPLICATION_SUBMITTED"} and (
                    not AUTO.fullmatch(row.get("snapshot", ""))
                    or tn._utc_parse(row.get("replication_submitted_at")) is None
                    or not re.fullmatch(r"[0-9a-f]{64}", row.get("replication_plan_id", ""))
                    or not isinstance(row.get("source_points"), list)
                    or not 1 <= len(row["source_points"]) <= 65
                    or any(not isinstance(p, list) or len(p) != 3 or not isinstance(p[0], str)
                           or type(p[1]) is not int or p[1] <= 0
                           or type(p[2]) is not int or p[2] <= 0 for p in row["source_points"])
                    or (row["state"] == "REPLICATION_SUBMITTED" and
                        (type(row.get("replication_job_id")) is not int or row["replication_job_id"] < 1))))):
            raise ValueError()
        return row
    except (ValueError, TypeError, KeyError, OSError):
        raise RuntimeError("Snapshot backup receipt invalid; owner review required.") from None


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def one(rows, ident):
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("id") != ident:
        raise ValueError("Expected exact existing task.")
    return rows[0]


def checked_policy(profile, task, rep):
    sid, rid, src, dst, recursive, lifetime, unit, retention, hour, minute = spec(profile)
    schedule = task.get("schedule")
    assoc = rep.get("periodic_snapshot_tasks")
    ids = [x.get("id") if isinstance(x, dict) else x for x in assoc] if isinstance(assoc, list) else []
    if (task.get("id") != sid or task.get("dataset") != src
            or task.get("enabled") is not True or task.get("recursive") is not recursive
            or task.get("exclude") != [] or task.get("lifetime_value") != lifetime
            or task.get("lifetime_unit") != unit
            or task.get("naming_schema") != "auto-%Y-%m-%d_%H-%M"
            or not isinstance(schedule, dict) or any(schedule.get(k) != v for k, v in
                {"hour": hour, "minute": minute, "dom": "*", "month": "*", "dow": "*",
                 "begin": "00:00", "end": "23:59"}.items())
            or rep.get("id") != rid or rep.get("source_datasets") != [src]
            or rep.get("target_dataset") != dst or rep.get("enabled") is not True
            or rep.get("recursive") is not recursive or rep.get("exclude") != []
            or rep.get("direction") != "PUSH" or rep.get("transport") != "LOCAL"
            or rep.get("auto") is not True or ids != [sid]
            or (rep.get("schedule") != SATA_REPLICATION_SCHEDULE if profile == SATA
                else rep.get("schedule") is not None) or rep.get("restrict_schedule") is not None
            or rep.get("allow_from_scratch") is not False
            or rep.get("only_from_scratch") is True
            or rep.get("retention_policy") != retention
            or (retention == "CUSTOM" and
                (rep.get("lifetime_value") != 30 or rep.get("lifetime_unit") != "DAY"))):
        raise ValueError("Existing snapshot or automatic replication policy changed.")
    # Bind confirmation to settings, not volatile state or expanded task objects.
    task_cfg = {k: v for k, v in task.items() if k not in {"state", "job"}}
    rep_cfg = {k: v for k, v in rep.items() if k not in {"state", "job", "periodic_snapshot_tasks"}}
    rep_cfg["periodic_snapshot_tasks"] = ids
    return digest([task_cfg, rep_cfg])


async def policy(profile):
    sid, rid, src, dst, recursive, *_ = spec(profile)
    task = one(await tn._read("pool.snapshottask.query", [[["id", "=", sid]], {"limit": 2}]), sid)
    rep = one(await tn._read("replication.query", [[["id", "=", rid]], {"limit": 2}]), rid)
    policy_hash = checked_policy(profile, task, rep)
    pools = await tn._read("pool.query", [])
    if not isinstance(pools, list) or not all(any(
            isinstance(p, dict) and p.get("name") == name and p.get("status") == "ONLINE"
            and p.get("healthy") is True for p in pools)
            for name in (src.split("/")[0], "Backup")):
        raise ValueError("Expected healthy source and independent backup pools.")
    async def datasets(root):
        rows = await tn._read("pool.dataset.query", [[["id", "^", root + "/"]],
                  {"limit": 65, "extra": {"flat": True, "retrieve_user_props": False}}])
        if not isinstance(rows, list) or len(rows) >= 65:
            raise ValueError("Dataset inventory incomplete.")
        names = [root]
        if recursive:
            for row in rows:
                name = row.get("id") if isinstance(row, dict) else None
                if (not isinstance(name, str) or not name.startswith(root + "/")
                        or tn._dataset_name(name) != name or name in names):
                    raise ValueError("Unexpected dataset inventory.")
                names.append(name)
        for name in names:
            row = await tn._exact_dataset(name)
            available = (row.get("available") or {}).get("rawvalue")
            if row.get("encrypted") is not False or int(available or 0) < 2 * 1024**3:
                raise ValueError("Dataset encryption or capacity not verified.")
        return sorted(names)
    source = await datasets(src)
    target = await datasets(dst)
    if target != sorted(dst + x[len(src):] for x in source):
        raise ValueError("Source and replica dataset inventory differs.")
    return task, rep, digest([policy_hash, source, target]), source


def last_snapshot(profile, task, rep):
    _, _, src, *_ = spec(profile)
    ts, rs = task.get("state"), rep.get("state")
    if not isinstance(ts, dict) or not isinstance(rs, dict):
        return None
    if ts.get("state") != "FINISHED" or rs.get("state") != "FINISHED":
        return None
    for job in (task.get("job"), rep.get("job")):
        if job is not None and (not isinstance(job, dict) or job.get("state") != "SUCCESS"):
            return None
    left, right = ts.get("last_snapshot"), rs.get("last_snapshot")
    if not isinstance(left, str) or not isinstance(right, str) or left.count("@") != 1 or right.count("@") != 1:
        return None
    dataset, snap = left.split("@")
    rds, rsnap = right.split("@")
    if (dataset != src or snap != rsnap or not AUTO.fullmatch(snap)
            or not (rds == src or rds.startswith(src + "/"))):
        return None
    return snap


async def evidence(profile, names, snap, not_before=None):
    _, _, src, dst, *_ = spec(profile)
    return all([await replicated_snapshot(name, dst + name[len(src):], snap, not_before)
                for name in names])


async def preflight(profile):
    spec(profile)
    prior = load(profile)
    checks = {"previous_attempt_clear": prior is None or prior["state"] == "COMPLETE",
              "policy_verified": False, "recent_replicated_baseline": False,
              "minute_clear": False}
    if profile == SATA:
        checks["visible_maintenance_clear"] = False
    snap = key = policy_hash = None
    try:
        task, rep, policy_hash, names = await policy(profile)
        checks["policy_verified"] = True
        if profile == SATA:
            checks["visible_maintenance_clear"] = await visible_maintenance_clear()
        snap = last_snapshot(profile, task, rep)
        if snap and await evidence(profile, names, snap):
            checks["recent_replicated_baseline"] = True
            src = spec(profile)[2]
            ident = src + "@" + snap
            rows = await tn._read("pool.snapshot.query", [[["id", "=", ident]], {"limit": 2,
                            "extra": {"properties": ["creation"]}}])
            stamp = tn._snapshot_number(one(rows, ident), "creation")
            checks["minute_clear"] = bool(stamp and datetime.now(timezone.utc).timestamp() - stamp >= 60)
        if all(checks.values()):
            key = digest([profile, policy_hash, snap])
    except (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError):
        pass
    return {"profile": profile, "enabled": enabled(profile), "checks": checks,
            "preflight_passed": key is not None, "previous_snapshot": snap,
            "plan_id": key, "policy_hash": policy_hash,
            "confirmation": "snapshot-backup:" + profile + ":" + key if key else None,
            "coverage": "Exact existing task and matching recent source/replica identities; existing retention applies. Not a restore test."}


async def submit(profile, confirmation, policy_reviewed=False):
    if not enabled(profile) or policy_reviewed is not True:
        raise ValueError("Backend opt-in and owner review of existing retention/replication required.")
    tn._write_credentials()
    async with LOCK:
        plan = await preflight(profile)
        if not plan["preflight_passed"] or confirmation != plan["confirmation"]:
            raise ValueError("Fresh exact plan confirmation required.")
        prior = load(profile)
        if prior is not None and prior["plan_id"] == plan["plan_id"]:
            raise ValueError("Previously used snapshot backup plan.")
        row = {"profile": profile, "state": "PENDING", "plan_id": plan["plan_id"],
               "policy_hash": plan["policy_hash"], "previous_snapshot": plan["previous_snapshot"],
               "submitted_at": tn._utc_now().isoformat()}
        save(path_for(profile), row, initial=prior is None)
        # TrueNAS 27 periodic snapshot task run is not a job. Null means
        # accepted, not completed; SATA replication is a separate confirmed phase.
        result = await tn._admin_exchange("pool.snapshottask.run", [spec(profile)[0]])
        if result is not None:
            raise RuntimeError("Unexpected submission response; inspect, never replay.")
        row["state"] = "ACCEPTED"
        save(path_for(profile), row)
        return {"profile": profile, "state": "ACCEPTED", "replication_verified": False}


async def visible_maintenance_clear():
    """Session-visible only; owner must also exclude external maintenance."""
    rows = await tn._read("core.get_jobs", [[["state", "in", ["RUNNING", "WAITING"]]],
                                           {"limit": 65}])
    if not isinstance(rows, list) or len(rows) >= 65:
        return False
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("method"), str):
            return False
        if row["method"].startswith(("replication.", "pool.", "zfs.", "cronjob.", "app.")):
            return False
    return True


async def sata_source_points(names, snap, submitted_at):
    """Exact newer snapshot identities for every recursive source dataset."""
    after = tn._utc_parse(submitted_at).timestamp()
    points = []
    for name in names:
        ident = name + "@" + snap
        rows = await tn._read("pool.snapshot.query", [[["id", "=", ident]], {"limit": 2,
                               "extra": {"properties": ["guid", "creation"]}}])
        row = one(rows, ident)
        guid = tn._snapshot_number(row, "guid")
        stamp = tn._snapshot_number(row, "creation")
        if (not guid or not stamp or stamp < int(after)
                or not 0 <= tn._utc_now().timestamp() - stamp <= 36 * 3600):
            raise ValueError("New source recovery point not verified.")
        points.append([name, guid, stamp])
    return points


async def sata_replication_plan(row, task, rep, policy_hash, names):
    if row["state"] != "ACCEPTED" or row["policy_hash"] != policy_hash:
        return None
    ts, rs = task.get("state"), rep.get("state")
    if (not isinstance(ts, dict) or not isinstance(rs, dict)
            or ts.get("state") != "FINISHED" or rs.get("state") != "FINISHED"):
        return None
    for job in (task.get("job"), rep.get("job")):
        if job is not None and (not isinstance(job, dict) or job.get("state") != "SUCCESS"):
            return None
    src = spec(SATA)[2]
    left, right = ts.get("last_snapshot"), rs.get("last_snapshot")
    if not isinstance(left, str) or not isinstance(right, str) or left.count("@") != 1 or right.count("@") != 1:
        return None
    ds, snap = left.split("@")
    rds, baseline = right.split("@")
    if (ds != src or not AUTO.fullmatch(snap) or snap == row["previous_snapshot"]
            or baseline != row["previous_snapshot"]
            or not (rds == src or rds.startswith(src + "/"))):
        return None
    if not await evidence(SATA, names, baseline) or not await visible_maintenance_clear():
        return None
    points = await sata_source_points(names, snap, row["submitted_at"])
    key = digest([SATA, row["plan_id"], policy_hash, snap, points, rep.get("job")])
    return {"snapshot": snap, "replication_plan_id": key,
            "replication_confirmation": "snapshot-replicate:" + SATA + ":" + key,
            "_source_points": points}


async def replicate(profile, confirmation, policy_reviewed=False):
    if profile != SATA or not enabled(profile) or policy_reviewed is not True:
        raise ValueError("Only explicitly enabled SATA replication with owner policy review is supported.")
    tn._write_credentials()
    async with LOCK:
        row = load(profile)
        if row is None or row["state"] != "ACCEPTED":
            raise ValueError("Expected accepted snapshot and clear replication attempt.")
        task, rep, policy_hash, names = await policy(profile)
        plan = await sata_replication_plan(row, task, rep, policy_hash, names)
        if plan is None or confirmation != plan["replication_confirmation"]:
            raise ValueError("Fresh exact SATA replication confirmation required.")
        # Persist before dispatch. Unknown response or crash blocks replay.
        row.update(state="REPLICATION_PENDING", snapshot=plan["snapshot"],
                   replication_plan_id=plan["replication_plan_id"],
                   source_points=plan["_source_points"],
                   replication_submitted_at=tn._utc_now().isoformat())
        save(path_for(profile), row)
        jid = await tn._admin_exchange("replication.run", [spec(SATA)[1]])
        if type(jid) is not int or jid < 1:
            raise RuntimeError("Unexpected replication job response; inspect, never replay.")
        row.update(state="REPLICATION_SUBMITTED", replication_job_id=jid)
        save(path_for(profile), row)
        return {"profile": profile, "state": row["state"], "snapshot": row["snapshot"],
                "replication_job_id": jid, "replication_verified": False}


async def sata_job_state(row):
    jid = row["replication_job_id"]
    # Read only our exact submitted job using the same existing admin scope.
    async with asyncio.timeout(20):
        async with tn._ADMIN_SESSION.use(tn._write_credentials()) as session:
            rows = await session.call("core.get_jobs", [[["id", "=", jid]], {"limit": 2}])
    job = one(rows, jid)
    if job.get("method") != "replication.run" or job.get("arguments") != [spec(SATA)[1]]:
        return "IDENTITY_UNVERIFIED"
    state, started = job.get("state"), job.get("time_started")
    if isinstance(started, dict):
        millis = started.get("$date")
        if type(millis) not in (int, float):
            return "IDENTITY_UNVERIFIED"
        started = datetime.fromtimestamp(millis / 1000, timezone.utc).isoformat()
    stamp = tn._utc_parse(started)
    if state == "WAITING" and stamp is None:
        return state
    if (stamp is None or (stamp - tn._utc_parse(row["replication_submitted_at"])).total_seconds() < -5
            or state not in {"SUCCESS", "FAILED", "ABORTED", "RUNNING", "WAITING"}):
        return "IDENTITY_UNVERIFIED"
    return state


async def status(profile):
    async with LOCK:
        row = load(profile)
        if row is None:
            return {"profile": profile, "state": "NOT_STARTED"}
        replication_plan = None
        observed_job = None
        if row["state"] == "ACCEPTED":
            try:
                task, rep, policy_hash, names = await policy(profile)
                snap = last_snapshot(profile, task, rep)
                after = tn._utc_parse(row["submitted_at"]).timestamp()
                if (policy_hash == row["policy_hash"] and snap and snap != row["previous_snapshot"]
                        and await evidence(profile, names, snap, int(after) - 1)):
                    row.update(state="COMPLETE", snapshot=snap)
                    save(path_for(profile), row)
                elif profile == SATA:
                    plan = await sata_replication_plan(row, task, rep, policy_hash, names)
                    if plan is not None:
                        replication_plan = {k: v for k, v in plan.items() if k != "_source_points"}
            except (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError, OverflowError):
                pass
        elif profile == SATA and row["state"] == "REPLICATION_SUBMITTED":
            try:
                observed_job = await sata_job_state(row)
                if observed_job == "SUCCESS":
                    task, rep, policy_hash, names = await policy(profile)
                    snap = last_snapshot(profile, task, rep)
                    after = tn._utc_parse(row["submitted_at"]).timestamp()
                    if (policy_hash == row["policy_hash"] and snap == row["snapshot"]
                            and await sata_source_points(names, snap, row["submitted_at"]) == row["source_points"]
                            and await evidence(profile, names, snap, int(after) - 1)):
                        row["state"] = "COMPLETE"
                        save(path_for(profile), row)
            except (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError):
                pass
        state = row["state"]
        if state == "PENDING":
            state = "SUBMISSION_UNKNOWN"
        elif state == "REPLICATION_PENDING":
            state = "REPLICATION_SUBMISSION_UNKNOWN"
        return {"profile": profile, "state": state,
                **({"replication_plan": replication_plan, "replication_job_id": row.get("replication_job_id"),
                    "replication_job_state": observed_job} if profile == SATA else {}),
                "snapshot": row.get("snapshot"), "replication_verified": row["state"] == "COMPLETE",
                "coverage": "Accepted non-job request plus newer matching source/replica identities; not exclusive causal attribution, application-consistent backup or restore. No automatic retry."}


def register(mcp):
    @mcp.tool
    async def truenas_snapshot_backup_preflight(profile: str):
        """Read fixed NVMe appdata, SATA appdata or Personal snapshot/replication readiness."""
        async with LOCK:
            return await preflight(profile)

    @mcp.tool
    async def truenas_snapshot_backup_run(profile: str, confirmation: str, policy_reviewed: bool = False):
        """Run an enabled fixed existing snapshot task; explicit retention review required. SATA may require a separate replication phase."""
        return await submit(profile, confirmation, policy_reviewed)

    @mcp.tool
    async def truenas_snapshot_backup_replicate(profile: str, confirmation: str, policy_reviewed: bool = False):
        """Run only fixed SATA replication task 1 after a verified newer snapshot and separate exact confirmation."""
        return await replicate(profile, confirmation, policy_reviewed)

    @mcp.tool
    async def truenas_snapshot_backup_status(profile: str):
        """Verify newer snapshot identities across source and independent replica; no retry."""
        return await status(profile)
