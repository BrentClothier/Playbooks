"""Read-only historical appdata snapshot retention review.

No deletion authorization, no general RPC/filters, no write methods.
"""
import asyncio
from collections import Counter, defaultdict
from datetime import datetime, timezone
import re
import time

import truenas_read as tn

SOURCE = "USB_Storage_Space/appdata"
BACKUP = "Backup/appdata"
ROOTS = {SOURCE: 14, BACKUP: 30}
LIMIT = 20000
PAGE = 2000
PROPERTIES = ["creation", "guid", "clones", "userrefs", "defer_destroy"]
AUTO = re.compile(r"auto-([0-9]{4}-[0-9]{2}-[0-9]{2})_([0-9]{2})-00")


def root_of(ds):
    return next((r for r in ROOTS if ds == r or ds.startswith(r + "/")), None)


def raw(row, key):
    props = row.get("properties")
    prop = props.get(key) if isinstance(props, dict) else None
    return prop.get("rawvalue") if isinstance(prop, dict) else None


def classify_retention(row, now):
    if "retention" not in row:
        return "unknown"
    r = row["retention"]
    if r is None:
        return "no_reported_expiry"
    if not isinstance(r, dict) or r.get("source") not in {"periodic_snapshot_task", "property"}:
        return "unknown"
    stamp = tn._utc_parse(r.get("datetime"))
    if stamp is None:
        return "unknown"
    return "managed_past_due" if stamp.timestamp() <= now else "managed_future"


def dependencies(row):
    # Userrefs catches non-TrueNAS holds as well; missing properties block.
    holds = row.get("holds")
    refs = tn._snapshot_number(row, "userrefs")
    clones = raw(row, "clones")
    deferred = raw(row, "defer_destroy")
    if (isinstance(holds, dict) and holds) or (refs is not None and refs > 0):
        return "held"
    if isinstance(clones, str) and clones not in ("", "-"):
        return "clone_dependency"
    if deferred in ("on", "yes", "1"):
        return "deferred_destroy"
    if not isinstance(holds, dict) or refs != 0 or clones not in ("", "-") or deferred not in ("off", "no", "0"):
        return "dependency_unknown"
    return "no_reported_dependencies"


def snapshot_id(row):
    ident = row.get("id") if isinstance(row, dict) else None
    if not isinstance(ident, str) or len(ident) > 512 or ident.count("@") != 1:
        raise RuntimeError("Invalid snapshot inventory identifier.")
    ds, snap = ident.split("@")
    if not ds or not snap:
        raise RuntimeError("Invalid snapshot identifier.")
    return ds, snap


def policy_context(tasks, reps):
    # Only expected local appdata task topology is accepted. Extra replication
    # tasks (including disabled) intersecting either root require owner review.
    if not isinstance(tasks, list) or not isinstance(reps, list):
        return {"expected_policy": False, "replication_retention": "unknown"}
    def intersects(a, b):
        return isinstance(a, str) and (a == b or a.startswith(b + "/") or b.startswith(a + "/"))
    def related(t):
        srcs = t.get("source_datasets")
        if not isinstance(srcs, list) or not all(isinstance(s, str) for s in srcs):
            return True
        return any(intersects(s, r) for s in [*srcs, t.get("target_dataset")] for r in ROOTS)
    if any(not isinstance(t, dict) for t in tasks + reps):
        return {"expected_policy": False, "replication_retention": "unknown"}
    related_reps = [t for t in reps if related(t)]
    task = related_reps[0] if len(related_reps) == 1 else {}
    state, job = task.get("state"), task.get("job")
    def daily(t, dataset, hour, lifetime, unit):
        s = t.get("schedule")
        return (t.get("dataset") == dataset and t.get("enabled") is True
                and t.get("recursive") is True and t.get("lifetime_value") == lifetime
                and t.get("lifetime_unit") == unit and isinstance(s, dict)
                and s.get("minute") == "0" and s.get("hour") == hour
                and all(s.get(k) == "*" for k in ("dom", "month", "dow"))
                and not t.get("exclude"))
    source_tasks = [t for t in tasks if t.get("enabled") is True and
                    any(intersects(t.get("dataset"), r) for r in ROOTS)]
    expected = (len(source_tasks) == 2
        and any(daily(t, SOURCE, "0", 14, "DAY") for t in source_tasks)
        and any(daily(t, "Backup", "6", 30, "DAY") for t in source_tasks)
        and task.get("source_datasets") == [SOURCE] and task.get("target_dataset") == BACKUP
        and task.get("enabled") is True and task.get("recursive") is True
        and task.get("direction") == "PUSH" and task.get("transport") == "LOCAL"
        and task.get("auto") is True and not task.get("exclude")
        and isinstance(state, dict) and state.get("state") == "FINISHED"
        and (job is None or (isinstance(job, dict) and job.get("state") == "SUCCESS"))
        and task.get("retention_policy") == "CUSTOM"
        and task.get("lifetime_value") == 30 and task.get("lifetime_unit") == "DAY")
    return {"expected_policy": expected,
            "replication_retention": task.get("retention_policy") if task.get("retention_policy") in
                {"SOURCE", "CUSTOM", "NONE"} else "unknown",
            "related_replication_tasks": len(related_reps),
            "related_enabled_snapshot_tasks": len(source_tasks),
            "replication_finished": isinstance(state, dict) and state.get("state") == "FINISHED"}


def audit_rows(rows, now, policy):
    by_ds = defaultdict(dict)
    seen = set()
    for row in rows:
        ds, snap = snapshot_id(row)
        if (ds, snap) in seen:
            raise RuntimeError("Duplicate snapshot identifier.")
        seen.add((ds, snap))
        if root_of(ds):
            by_ds[ds][snap] = row

    # Protect every snapshot at or newer than the newest verified common
    # midnight base. Missing/recreated datasets, missing GUIDs or stale
    # common bases cannot produce review candidates.
    bases = {}
    for ds, snaps in by_ds.items():
        if root_of(ds) != SOURCE:
            continue
        dest = BACKUP + ds[len(SOURCE):]
        other = by_ds.get(dest, {})
        common = []
        for snap, row in snaps.items():
            mate = other.get(snap)
            if not mate or not AUTO.fullmatch(snap) or not snap.endswith("_00-00"):
                continue
            guid = tn._snapshot_number(row, "guid")
            created = tn._snapshot_number(row, "creation")
            if (guid and created and guid == tn._snapshot_number(mate, "guid")
                    and created == tn._snapshot_number(mate, "creation")
                    and 0 <= now - created <= 36 * 3600):
                common.append(created)
        if common:
            bases[ds] = bases[dest] = max(common)

    counts = {r: Counter() for r in ROOTS}
    datasets = {}
    samples = {r: [] for r in ROOTS}
    for ds, snaps in sorted(by_ds.items()):
        root = root_of(ds)
        stats = Counter()
        latest = max((tn._snapshot_number(s, "creation") or 0 for s in snaps.values()), default=0)
        for snap, row in sorted(snaps.items()):
            created = tn._snapshot_number(row, "creation")
            retention = classify_retention(row, now)
            stats["total"] += 1
            stats[retention] += 1
            match = AUTO.fullmatch(snap)
            valid_hour = False
            if match:
                try:
                    datetime.strptime(snap, "auto-%Y-%m-%d_%H-%M")
                    valid_hour = True
                except ValueError:
                    pass
            if not valid_hour or snap.endswith("_00-00") or snap.endswith("_06-00"):
                # Keep midnight daily points and 06:00 Backup-root daily
                # points on both pools; never touch manual/recovery names.
                reason = "preserved_daily_or_manual"
            elif not created or created > now:
                reason = "unknown_creation"
            elif now - created < ROOTS[root] * 86400:
                reason = "within_retention_window"
            elif retention != "no_reported_expiry":
                reason = "managed_or_unknown_retention"
            else:
                stats["aged_unmanaged_hourly"] += 1
                dep = dependencies(row)
                if dep != "no_reported_dependencies":
                    reason = dep
                elif not policy.get("expected_policy"):
                    reason = "policy_review_required"
                elif ds not in bases or created >= bases[ds] or created >= latest:
                    reason = "replication_base_review_required"
                elif not tn._snapshot_number(row, "guid"):
                    reason = "identity_unknown"
                elif root == SOURCE and now - created < 30 * 86400 and (
                        (mate := by_ds.get(BACKUP + ds[len(SOURCE):], {}).get(snap)) is None
                        or tn._snapshot_number(mate, "guid") != tn._snapshot_number(row, "guid")
                        or tn._snapshot_number(mate, "creation") != created):
                    reason = "independent_hourly_copy_unverified"
                else:
                    reason = "review_candidate"
                    if len(samples[root]) < 15:
                        samples[root].append({"snapshot": ds + "@" + snap,
                            "age_days": round((now-created)/86400, 2)})
            stats[reason] += 1
        counts[root].update(stats)
        datasets[ds] = {"dataset": ds, "recent_common_midnight_base": ds in bases, **stats}
    return {"roots": [{"root": r, "nominal_retention_days": ROOTS[r],
                       **counts[r], "candidate_examples": samples[r]} for r in ROOTS],
            "datasets": sorted(datasets.values(), key=lambda s: s["dataset"])[:100],
            "dataset_count": len(datasets), "policy": policy,
            "deletion_authorized": False,
            "coverage": "Read-only review candidates, not safe-to-delete authorization. "
            "Null API retention is not proof replication retention will not act. "
            "Protect all daily/manual snapshots, holds, clone/deferred dependencies, unknowns, "
            "and snapshots at or after a recent GUID-matched common midnight point. "
            "No proof of every external dependency, replication base selection, or restore integrity."}


async def inventory():
    before = await tn._snapshot_inventory_count()
    if before > LIMIT:
        raise RuntimeError("Snapshot inventory exceeds audit limit; no candidates verified.")
    rows = []
    last = None
    while len(rows) < before:
        size = min(PAGE, before - len(rows))
        page = await tn._read("pool.snapshot.query", [[], {
            "limit": size, "offset": len(rows), "order_by": ["id"],
            "extra": {"properties": PROPERTIES, "retention": True, "holds": True}}])
        if not isinstance(page, list) or len(page) != size:
            raise RuntimeError("Snapshot audit page incomplete.")
        for row in page:
            snapshot_id(row)
            ident = row["id"]
            if last is not None and ident <= last:
                raise RuntimeError("Snapshot audit ordering or uniqueness changed.")
            last = ident
        rows.extend(page)
    if await tn._snapshot_inventory_count() != before:
        raise RuntimeError("Snapshot inventory changed during audit.")
    return rows


async def audit():
    try:
        async with asyncio.timeout(120):
            now = time.time()
            tasks = await tn._read("pool.snapshottask.query", [])
            reps = await tn._read("replication.query", [])
            policy = policy_context(tasks, reps)
            rows = await inventory()
            after = policy_context(await tn._read("pool.snapshottask.query", []),
                                   await tn._read("replication.query", []))
            if policy != after:
                raise RuntimeError("Retention policy changed during audit.")
            result = audit_rows(rows, now, policy)
            return {**result, "inventory_complete": True, "scanned": len(rows),
                    "observed_at_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(),
                    "consistency": "Matching counts and policy summary before/after, ordered unique pages; non-atomic."}
    except TimeoutError:
        raise RuntimeError("Retention audit exceeded its time budget; no candidates verified.") from None


def register(mcp):
    @mcp.tool
    async def truenas_snapshot_retention_audit():
        """Read-only audit of historical hourly SATA appdata and Backup replicas. No deletion or schedule changes."""
        return await audit()
