"""Repeatable, default-disabled fixed backup helper invocation.

No arbitrary cron ID/command, update, rollback or credentials. Existing
private helper locks are required; job and archive evidence are separate.
"""
import asyncio
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import truenas_read as tn
from truenas_catalog_upgrade import save

ROOT = Path("/data")
LOCK = asyncio.Lock()
PROFILES = {name: "/mnt/USB_Storage_Space/appdata/backup-runner/" + name + "_db_backup.py"
            for name in ("semaphore", "romm", "authentik", "mealie")}
APP_NAMES = {"authentik": "authentik-catalog"}
EXTRA_HELPERS = {
    "authentik": "/mnt/Backup/system/authentik-recovery/authentik_db_backup.py",
    "mealie": "/mnt/Backup/system/mealie-backup-runner/mealie_db_backup.py",
}
TERMINAL = {"SUCCESS", "FAILED", "ABORTED"}


def spec(profile):
    if profile not in PROFILES:
        raise ValueError("Unknown reviewed routine backup profile.")
    return PROFILES[profile]


def enabled(profile):
    spec(profile)
    return (os.getenv("TRUENAS_ADMIN_ENABLED") == "true"
            and profile in {x.strip() for x in os.getenv("TRUENAS_ROUTINE_BACKUP_PROFILES", "").split(",")})


def path_for(profile):
    spec(profile)
    return ROOT / ("routine-backup-" + profile + ".json")


def load(profile):
    path = path_for(profile)
    if not path.exists() and not path.is_symlink():
        return None
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 8192:
            raise ValueError()
        row = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(row, dict) or row.get("profile") != profile
                or type(row.get("cron_id")) is not int or row["cron_id"] < 1
                or tn._utc_parse(row.get("submitted_at")) is None
                or tn._utc_parse(row.get("previous_archive_utc")) is None
                or not re.fullmatch(r"[0-9a-f]{64}", row.get("plan_id", ""))
                or row.get("state") not in {"PENDING", "SUCCESS", "FAILED", "ABORTED", "COMPLETE"}
                or (row.get("job_id") is not None and
                    (type(row["job_id"]) is not int or row["job_id"] < 1))
                or (row["state"] != "PENDING" and row.get("job_id") is None)
                or (row["state"] == "COMPLETE" and tn._utc_parse(row.get("new_archive_utc")) is None)):
            raise ValueError()
        return row
    except (ValueError, TypeError, KeyError, OSError):
        raise RuntimeError("Routine backup receipt invalid; owner inspection required.") from None


async def safe_cron(profile):
    paths = (spec(profile),) + ((EXTRA_HELPERS[profile],) if profile in EXTRA_HELPERS else ())
    commands = {"/usr/bin/python3" + isolated + " " + path + " backup": path
                for path in paths for isolated in ("", " -I")}
    rows = await tn._read("cronjob.query", [[], {"limit": 101}])
    if not isinstance(rows, list) or len(rows) >= 101:
        raise ValueError("Cron inventory incomplete.")
    matches = [r for r in rows if isinstance(r, dict) and r.get("enabled") is True
               and r.get("user") == "root" and isinstance(r.get("command"), str)
               and r["command"] in commands and type(r.get("id")) is int and r["id"] > 0]
    if len(matches) != 1:
        raise ValueError("Expected one reviewed enabled root cron.")
    path = Path(commands[matches[0]["command"]])
    for item in (path, *path.parents):
        row = await tn._read("filesystem.stat", [str(item)])
        if (not isinstance(row, dict) or row.get("realpath") != str(item)
                or row.get("uid") != 0 or row.get("acl") is not False
                or type(row.get("mode")) is not int or row["mode"] & 0o022
                or row.get("type") != ("FILE" if item == path else "DIRECTORY")
                or (item == path and (row.get("is_mountpoint") is not False
                    or type(row.get("size")) is not int or row["size"] <= 0))):
            raise ValueError("Unsafe backup helper metadata.")
    return matches[0]["id"]


def plan_id(profile, cron, archive):
    return hashlib.sha256(json.dumps([profile, cron, archive], separators=(",", ":")).encode()).hexdigest()


async def preflight(profile):
    spec(profile)
    previous = load(profile)
    checks = {"previous_attempt_clear": previous is None or previous["state"] == "COMPLETE",
              "reviewed_cron": False, "app_running": False, "archive_verified": False,
              "latest_restore_recent": False}
    cron = None
    archive = None
    try:
        cron = await safe_cron(profile)
        checks["reviewed_cron"] = True
        checks["app_running"] = (await tn._installed_app(APP_NAMES.get(profile, profile))).get("state") == "RUNNING"
        evidence = await tn._db_archive_evidence(profile)
        stamp = tn._utc_parse(evidence.get("latest_archive_utc"))
        if evidence.get("archive_metadata_verified") is True and stamp is not None:
            archive = stamp.isoformat()
            checks["archive_verified"] = True
        restore = await tn._db_restore_evidence(profile)
        checks["latest_restore_recent"] = (restore.get("evidence_metadata_verified") is True
                    and restore.get("last_success_within_8d") is True
                    and (restore.get("latest_attempt") or {}).get("state") == "RESTORE_VERIFIED")
    except (ValueError, RuntimeError, OSError, AttributeError, TypeError):
        pass
    ready = all(checks.values())
    key = plan_id(profile, cron, archive) if ready else None
    return {"profile": profile, "enabled": enabled(profile), "checks": checks,
            "cron_id": cron, "previous_archive_utc": archive,
            "preflight_passed": ready, "plan_id": key,
            "confirmation": "backup:" + profile + ":" + key if key else None,
            "coverage": "Protected helper metadata only; installed bytes and recovery review required."}


async def submit(profile, confirmation, helper_reviewed=False):
    if not enabled(profile) or helper_reviewed is not True:
        raise ValueError("Explicit backend opt-in and installed helper review required.")
    tn._write_credentials()
    async with LOCK:
        plan = await preflight(profile)
        if not plan["preflight_passed"] or confirmation != plan["confirmation"]:
            raise ValueError("Fresh exact plan confirmation required.")
        prior = load(profile)
        if prior is not None and prior["plan_id"] == plan["plan_id"]:
            raise ValueError("Previously used backup plan.")
        if await safe_cron(profile) != plan["cron_id"]:
            raise ValueError("Reviewed cron identity changed.")
        path = path_for(profile)
        row = {"profile": profile, "plan_id": plan["plan_id"], "cron_id": plan["cron_id"],
               "previous_archive_utc": plan["previous_archive_utc"],
               "submitted_at": tn._utc_now().isoformat(), "state": "PENDING", "job_id": None}
        # Persist fence before submitting; no replay if call or receipt update fails.
        save(path, row, initial=prior is None)
        jid = await tn._admin_exchange("cronjob.run", [row["cron_id"], True])
        if type(jid) is not int or jid < 1:
            raise RuntimeError("Backup submission outcome unknown.")
        row["job_id"] = jid
        save(path, row)
        return {"profile": profile, "state": "SUBMITTED", "job_id": jid}


async def observed_job(row):
    jid = row.get("job_id")
    if type(jid) is not int:
        return "SUBMISSION_UNKNOWN"
    async with asyncio.timeout(20):
        async with tn._ADMIN_SESSION.use(tn._write_credentials()) as session:
            rows = await session.call("core.get_jobs", [[["id", "=", jid]], {"limit": 2}])
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return "UNKNOWN"
    job = rows[0]
    args = job.get("arguments")
    if (job.get("id") != jid or job.get("method") != "cronjob.run"
            or not isinstance(args, list) or not args or args[0] != row["cron_id"]):
        return "IDENTITY_UNVERIFIED"
    state, started = job.get("state"), job.get("time_started")
    if isinstance(started, dict):
        try:
            millis = started.get("$date")
            if type(millis) not in (int, float):
                return "IDENTITY_UNVERIFIED"
            started = datetime.fromtimestamp(millis / 1000, timezone.utc).isoformat()
        except (ValueError, OverflowError, OSError):
            return "IDENTITY_UNVERIFIED"
    stamp = tn._utc_parse(started)
    if state == "WAITING" and stamp is None:
        return state
    submitted = tn._utc_parse(row["submitted_at"])
    if (stamp is None or (stamp - submitted).total_seconds() < -5
            or state not in TERMINAL | {"WAITING", "RUNNING"}):
        return "IDENTITY_UNVERIFIED"
    return state


async def status(profile):
    async with LOCK:
        row = load(profile)
        if row is None:
            return {"profile": profile, "state": "NOT_STARTED"}
        state = row["state"]
        if state == "PENDING":
            observed = await observed_job(row)
            if observed in TERMINAL:
                row["state"] = observed
                save(path_for(profile), row)
                state = observed
            else:
                state = observed
        if state == "SUCCESS":
            evidence = await tn._db_archive_evidence(profile)
            stamp = tn._utc_parse(evidence.get("latest_archive_utc"))
            submitted = tn._utc_parse(row["submitted_at"])
            prior = tn._utc_parse(row["previous_archive_utc"])
            if (evidence.get("archive_metadata_verified") is True and stamp is not None
                    and stamp > prior and submitted <= stamp <= tn._utc_now()
                    and (tn._utc_now() - stamp).total_seconds() <= 7200):
                row.update(state="COMPLETE", new_archive_utc=stamp.isoformat())
                save(path_for(profile), row)
                state = "COMPLETE"
        return {"profile": profile, "state": state, "job_id": row["job_id"],
                "new_archive_utc": row.get("new_archive_utc"),
                "archive_metadata_corroborated": state == "COMPLETE",
                "coverage": "Tracked job plus newer private archive metadata; not checksum, "
                            "exclusive causal attribution or a restore test. Failure/unknown blocks replay."}


def register(mcp):
    @mcp.tool
    async def truenas_routine_backup_preflight(profile: str):
        """Read fixed backup readiness for Semaphore, RomM, Authentik or Mealie; no job starts."""
        async with LOCK:
            return await preflight(profile)

    @mcp.tool
    async def truenas_routine_backup_run(profile: str, confirmation: str, helper_reviewed: bool = False):
        """Run a reviewed, enabled fixed backup helper with an exact fresh plan and durable attempt fence."""
        return await submit(profile, confirmation, helper_reviewed)

    @mcp.tool
    async def truenas_routine_backup_status(profile: str):
        """Check tracked backup job and corroborating fresh archive metadata; no retry."""
        return await status(profile)
