"""Fixed read-only recovery evidence aggregation on the administrative MCP.

No caller-selected paths, profile list, raw metadata, execution or approval.
Reuse existing bounded readers and exact replica identity helper.
"""
import asyncio
from datetime import datetime, timezone
import math

import truenas_read as tn
from truenas_rolling_update import replication_evidence

SOURCE = "NVMe/appdata"
DESTINATION = "Backup/NVMe-appdata"
# Fixed application aliases and expected appdata mounts reviewed against
# deployed runtime inventory. Include parent for configuration/metadata.
PROFILES = {
    "semaphore": ("semaphore", (("config", "/persistent"),
                                ("database", "/var/lib/postgresql/data"))),
    "romm": ("romm", (("database", "/var/lib/mysql"),
                      ("redis", "/redis-data"), ("resources", "/romm/resources"))),
    "authentik": ("authentik-catalog", (("certs", "/certs"), ("media", "/data"),
                                      ("templates", "/templates"),
                                      ("database", "/var/lib/postgresql"))),
    "mealie": ("mealie", (("data", "/app/data"),
                         ("database", "/var/lib/postgresql"))),
}
RESTORE_STATES = frozenset(("RESTORE_VERIFIED", "MEMORY_PREFLIGHT_BLOCKED",
                            "RESTORE_FAILED", "HELPER_FAILED", "INVALID_RESULT",
                            "SCRATCH_PRESENT"))
ARCHIVE_STATES = frozenset(("METADATA_VERIFIED", "DIRECTORY_NOT_VERIFIED",
                           "INVENTORY_INCOMPLETE", "NO_MATCHING_ARCHIVES",
                           "LATEST_ARCHIVE_NOT_VERIFIED", "UNAVAILABLE"))
MARKER_STATES = frozenset(("METADATA_VERIFIED", "NO_LATEST_EVIDENCE",
                          "UNAVAILABLE_OR_INCONSISTENT"))
COVERAGE = ("Four fixed database archive/restore metadata readers, reported app mounts, "
            "and recent exact NVMe source/replica parent and expected leaf identities. "
            "Non-atomic observations; separate HA destination evidence only. "
            "No archive contents, checksum, new restore, full dataset inventory, external "
            "or managed-volume coverage, offsite, live-data equality, full application "
            "recovery, grants, saved configuration or rollback proof. "
            "Not a maintenance gate; no writes authorized.")


def state(value, allowed):
    return value if isinstance(value, str) and value in allowed else "UNKNOWN"


def flag(value):
    return value if type(value) is bool else None


def number(value):
    return value if (type(value) in (int, float) and 0 <= value <= 2**64
                     and math.isfinite(value)) else None


def stamp(value):
    parsed = tn._utc_parse(value) if isinstance(value, str) and len(value) <= 40 else None
    return parsed.isoformat() if parsed is not None else None


def archive_projection(row):
    if not isinstance(row, dict):
        row = {}
    return {"state": state(row.get("state"), ARCHIVE_STATES),
            "metadata_verified": flag(row.get("archive_metadata_verified")),
            "fresh_within_36h": flag(row.get("fresh_within_36h")),
            "observed_at": stamp(row.get("observed_at")),
            "latest_archive_utc": stamp(row.get("latest_archive_utc")),
            "age_hours": number(row.get("age_hours")),
            "latest_bytes": number(row.get("latest_bytes")),
            "matching_archive_count": number(row.get("matching_archive_count"))}


def marker(row):
    if not isinstance(row, dict):
        return None
    return {"state": state(row.get("state"), RESTORE_STATES),
            "checked_at_utc": stamp(row.get("checked_at_utc")),
            "archive_utc": stamp(row.get("archive_utc")),
            "age_hours": number(row.get("age_hours"))}


def restore_projection(row):
    if not isinstance(row, dict):
        row = {}
    return {"state": state(row.get("state"), MARKER_STATES),
            "metadata_verified": flag(row.get("evidence_metadata_verified")),
            "observed_at": stamp(row.get("observed_at")),
            "latest_attempt": marker(row.get("latest_attempt")),
            "last_success": marker(row.get("last_success")),
            "last_success_within_8d": flag(row.get("last_success_within_8d"))}


def mount_projection(profile, raw):
    app, expected = PROFILES[profile]
    pairs = {("/mnt/" + SOURCE + "/" + app + "/" + leaf, target)
             for leaf, target in expected}
    found = set()
    outside = set()
    unknown = 0
    valid = isinstance(raw, dict) and raw.get("app") == app
    rows = raw.get("containers") if valid else None
    volumes = raw.get("volumes") if valid else None
    complete = (isinstance(rows, list) and 0 < len(rows) <= 100
                and isinstance(volumes, list) and len(volumes) <= 200)
    if complete:
        groups = [volumes]
        for row in rows:
            mounts = row.get("mounts") if isinstance(row, dict) else None
            if not isinstance(mounts, list) or len(mounts) > 200:
                complete = False
                continue
            groups.append(mounts)
        # Require expected pairs in both container and volume views.
        seen_by_group = []
        for group in groups:
            seen = set()
            for m in group:
                if not isinstance(m, dict) or not isinstance(m.get("destination"), str):
                    unknown += 1
                    complete = False
                    continue
                src, dst, kind = m.get("source"), m["destination"], m.get("type")
                if kind == "bind" and isinstance(src, str):
                    pair = (src, dst)
                    if pair in pairs:
                        seen.add(pair)
                    else:
                        outside.add(("bind", src, dst))
                elif kind == "volume":
                    outside.add(("volume", "", dst))
                else:
                    unknown += 1
                    complete = False
            seen_by_group.append(seen)
        runtime_seen = set().union(*seen_by_group[1:])
        found = seen_by_group[0] & runtime_seen
    return {"reported_running": (raw.get("state") == "RUNNING") if valid and isinstance(raw.get("state"), str) else None,
            "inventory_complete": complete, "expected_mount_count": len(pairs),
            "matched_expected_mount_count": len(found) if complete else None,
            "expected_mounts_observed": found == pairs if complete else None,
            "outside_reviewed_mount_count": len(outside) if complete else None,
            "unknown_mount_count": unknown if complete else None,
            "outside_mounts_recovery_verified": False}


async def replica(profile):
    app, expected = PROFILES[profile]
    leaves = (app,) + tuple(app + "/" + leaf for leaf, _ in expected)
    return await replication_evidence({"datasets": leaves}, source=SOURCE,
                                      destination=DESTINATION, task_id=3)


def assess(archive, restore, mounts, replicated):
    # An explicit observed failure remains visible even when other reads failed.
    latest = (restore["latest_attempt"] or {}).get("state")
    if (archive["state"] == "NO_MATCHING_ARCHIVES"
            or archive["metadata_verified"] is True and archive["fresh_within_36h"] is False
            or restore["metadata_verified"] is True and latest in RESTORE_STATES - {"RESTORE_VERIFIED"}
            or restore["metadata_verified"] is True and restore["last_success_within_8d"] is False):
        return "PROTECTION_GAP_OR_BLOCKED"
    if (archive["metadata_verified"] is True and archive["fresh_within_36h"] is True
            and archive["latest_archive_utc"] is not None
            and restore["metadata_verified"] is True and latest == "RESTORE_VERIFIED"
            and restore["last_success_within_8d"] is True
            and (restore["last_success"] or {}).get("state") == "RESTORE_VERIFIED"
            and (restore["last_success"] or {}).get("checked_at_utc") is not None
            and mounts["reported_running"] is True
            and mounts["expected_mounts_observed"] is True and replicated is True):
        return "FRESH_DATABASE_AND_EXPECTED_REPLICA_EVIDENCE"
    return "INCOMPLETE_OR_UNVERIFIED"


async def collect(*, budget=50, per_read=12):
    started = datetime.now(timezone.utc)
    deadline = asyncio.get_running_loop().time() + budget
    async def bounded(fn, *args):
        left = deadline - asyncio.get_running_loop().time()
        if left <= 0:
            return None
        try:
            async with asyncio.timeout(min(left, per_read)):
                return await fn(*args)
        except Exception:
            # Do not expose upstream messages or retry uncertain reads.
            return None

    items = []
    for profile, (app, _) in PROFILES.items():
        archive = archive_projection(await bounded(tn._db_archive_evidence, profile))
        restore = restore_projection(await bounded(tn._db_restore_evidence, profile))
        mounts = mount_projection(profile, await bounded(tn._app_mounts, app))
        replicated = flag(await bounded(replica, profile))
        items.append({"profile": profile, "application": app, "archive": archive,
                      "restore": restore, "mounts": mounts,
                      "expected_parent_and_leaf_replica_verified": replicated,
                      "assessment": assess(archive, restore, mounts, replicated),
                      "full_application_recovery_verified": False,
                      "maintenance_authorized": False})
    raw = await bounded(tn._ha_backup_evidence)
    ha = archive_projection(raw)
    ha["fresh_within_36h"] = flag(raw.get("mtime_fresh_within_36h")) if isinstance(raw, dict) else None
    ha["latest_archive_utc"] = stamp(raw.get("latest_mtime_utc")) if isinstance(raw, dict) else None
    ha["age_hours"] = number(raw.get("mtime_age_hours")) if isinstance(raw, dict) else None
    ha["matching_archive_count"] = number(raw.get("automatic_archive_count")) if isinstance(raw, dict) else None
    ha["latest_mtime_utc"] = ha.pop("latest_archive_utc")
    ha["mtime_fresh_within_36h"] = ha.pop("fresh_within_36h")
    ha["mtime_age_hours"] = ha.pop("age_hours")
    ha["automatic_archive_count"] = ha.pop("matching_archive_count")
    ha["manager_correlation_verified"] = False
    ha["full_restore_verified"] = False
    complete = all(i["archive"]["metadata_verified"] is True
                   and i["restore"]["metadata_verified"] is True
                   and i["mounts"]["inventory_complete"] is True
                   and i["expected_parent_and_leaf_replica_verified"] is not None for i in items)
    complete = complete and ha["metadata_verified"] is True
    return {"workflow": "recovery_readiness_audit", "version": 1,
            "status": "complete" if complete else "partial",
            "started_at": started.isoformat(),
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "items": items, "homeassistant_destination": ha,
            "coverage": COVERAGE, "maintenance_authorized": False,
            "full_recovery_verified": False}


def register(mcp):
    @mcp.tool
    async def truenas_recovery_readiness_audit():
        """Read fixed four-app recovery evidence and HA destination metadata; no maintenance authority."""
        return await collect()
