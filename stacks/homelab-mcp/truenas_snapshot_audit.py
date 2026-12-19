"""Read-only historical appdata snapshot retention review.

No deletion authorization, no general RPC/filters, no write methods.
"""
import asyncio
import hashlib
import json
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


def prop(row, key):
    props = row.get("properties")
    item = props.get(key) if isinstance(props, dict) else None
    return item if isinstance(item, dict) else {}


def nonnegative(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value):
        return int(value)
    return None


def clone_present(value):
    if isinstance(value, str):
        return value not in ("", "-")
    if isinstance(value, list) and all(isinstance(x, str) and x for x in value):
        return bool(value)
    return None


def defer_present(value):
    if type(value) is bool:
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        if value.lower() in ("on", "yes", "true", "1"):
            return True
        if value.lower() in ("off", "no", "false", "0"):
            return False
    return None


def consensus(row, key, parser):
    # TrueNAS properties have rawvalue, value and parsed representations.
    # Null/missing alone is never evidence of absence. Reject non-null
    # unknown encodings and conflicting representations, rather than
    # choosing the most convenient representation.
    values = [v for k, v in prop(row, key).items()
              if k in ("rawvalue", "value", "parsed") and v is not None]
    decoded = [parser(v) for v in values]
    if not decoded or any(v is None for v in decoded):
        return None
    if any(v != decoded[0] for v in decoded[1:]):
        return None
    return decoded[0]


def retention_time(value):
    # JSON-RPC can serialize datetimes as ISO strings or extended $date.
    if isinstance(value, dict) and set(value) == {"$date"}:
        ms = value["$date"]
        if type(ms) in (int, float):
            try:
                return datetime.fromtimestamp(ms / 1000, timezone.utc)
            except (ValueError, OverflowError, OSError):
                return None
        value = ms
    return tn._utc_parse(value)


def classify_retention(row, now):
    if "retention" not in row:
        return "unknown"
    r = row["retention"]
    if r is None:
        return "no_reported_expiry"
    if not isinstance(r, dict) or r.get("source") not in {"periodic_snapshot_task", "property"}:
        return "unknown"
    stamp = retention_time(r.get("datetime"))
    if stamp is None:
        return "unknown"
    return "managed_past_due" if stamp.timestamp() <= now else "managed_future"


def dependencies(row):
    holds = row.get("holds")
    refs = consensus(row, "userrefs", nonnegative)
    clones = consensus(row, "clones", clone_present)
    deferred = consensus(row, "defer_destroy", defer_present)
    # Positive or ambiguous evidence always blocks review. In particular,
    # a TrueNAS holds map alone does not account for all ZFS userrefs.
    if (isinstance(holds, dict) and holds) or (refs is not None and refs > 0):
        return "held"
    if clones is True:
        return "clone_dependency"
    if deferred is True:
        return "deferred_destroy"
    if not isinstance(holds, dict) or refs != 0 or clones is not False or deferred is not False:
        return "dependency_unknown"
    return "no_reported_dependencies"


def dependency_shape(row):
    # Bounded diagnostics: describe encodings, not hold tags, arbitrary
    # property values, or clone names. Never use diagnostics to authorize.
    def shape(value, parser):
        if value is None:
            return "null"
        decoded = parser(value)
        if decoded is None:
            status = "unrecognized"
        else:
            status = "positive" if decoded else "zero_or_empty"
        return type(value).__name__ + ":" + status
    out = {}
    holds = row.get("holds")
    out["holds"] = ("missing" if "holds" not in row else
        ("dict:nonempty" if holds else "dict:empty") if isinstance(holds, dict)
        else type(holds).__name__)
    for key, parser in (("userrefs", nonnegative), ("clones", clone_present),
                        ("defer_destroy", defer_present)):
        p = prop(row, key)
        for field in ("rawvalue", "value", "parsed"):
            out[key + "." + field] = shape(p[field], parser) if field in p else "missing"
    return out


def candidate_digest(items):
    return hashlib.sha256(json.dumps(items, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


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


def audit_rows(rows, now, policy, candidate_dataset='', candidate_offset=0):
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
    manifests = {r: [] for r in ROOTS}
    unknown_shapes = {r: Counter() for r in ROOTS}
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
                    if dep == "dependency_unknown":
                        unknown_shapes[root].update(list(dependency_shape(row).items()))
                elif not policy.get("expected_policy"):
                    reason = "policy_review_required"
                elif ds not in bases or created >= bases[ds] or created >= latest:
                    reason = "replication_base_review_required"
                elif not tn._snapshot_number(row, "guid"):
                    reason = "identity_unknown"
                elif root == SOURCE and (
                        (mate := by_ds.get(BACKUP + ds[len(SOURCE):], {}).get(snap)) is None
                        or tn._snapshot_number(mate, "guid") != tn._snapshot_number(row, "guid")
                        or tn._snapshot_number(mate, "creation") != created):
                    reason = "independent_hourly_copy_unverified"
                else:
                    reason = "review_candidate"
                    manifests[root].append({"snapshot": ds + "@" + snap,
                        "guid": str(tn._snapshot_number(row, "guid")), "creation": created})
                    if len(samples[root]) < 15:
                        samples[root].append({"snapshot": ds + "@" + snap,
                            "age_days": round((now-created)/86400, 2)})
            stats[reason] += 1
        counts[root].update(stats)
        datasets[ds] = {"dataset": ds, "recent_common_midnight_base": ds in bases, **stats}
    result = {"roots": [{"root": r, "nominal_retention_days": ROOTS[r],
                       **counts[r], "candidate_examples": samples[r],
                       "candidate_count": len(manifests[r]),
                       "candidate_manifest_sha256": candidate_digest(manifests[r]),
                       "unknown_dependency_encodings": [
                           {"field": f, "encoding": e, "count": n}
                           for (f, e), n in sorted(unknown_shapes[r].items())]} for r in ROOTS],
            "datasets": sorted(datasets.values(), key=lambda s: s["dataset"])[:100],
            "dataset_count": len(datasets), "policy": policy,
            "deletion_authorized": False,
            "coverage": "Read-only review candidates, not safe-to-delete authorization. "
            "Null API retention is not proof replication retention will not act. "
            "Protect all daily/manual snapshots, holds, clone/deferred dependencies, unknowns, "
            "and snapshots at or after a recent GUID-matched common midnight point. "
            "No proof of every external dependency, replication base selection, or restore integrity."}
    if candidate_dataset:
        if candidate_dataset not in by_ds:
            raise ValueError("Exact dataset not in audit inventory.")
        root = root_of(candidate_dataset)
        items = [x for x in manifests[root] if x["snapshot"].split("@")[0] == candidate_dataset]
        result["candidate_page"] = {"dataset": candidate_dataset, "count": len(items),
            "offset": candidate_offset, "limit": 100,
            "dataset_manifest_sha256": candidate_digest(items),
            "root_manifest_sha256": candidate_digest(manifests[root]),
            "items": items[candidate_offset:candidate_offset+100]}
    return result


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


async def audit(candidate_dataset='', candidate_offset=0):
    if (not isinstance(candidate_dataset, str) or len(candidate_dataset) > 240
            or (candidate_dataset and (root_of(candidate_dataset) is None
                or tn._dataset_name(candidate_dataset) != candidate_dataset))
            or type(candidate_offset) is not int or not 0 <= candidate_offset <= LIMIT
            or (not candidate_dataset and candidate_offset)):
        raise ValueError('Expected a fixed audit-root dataset and bounded candidate offset.')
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
            result = audit_rows(rows, now, policy, candidate_dataset, candidate_offset)
            return {**result, "inventory_complete": True, "scanned": len(rows),
                    "observed_at_utc": datetime.fromtimestamp(now, timezone.utc).isoformat(),
                    "consistency": "Matching counts and policy summary before/after, ordered unique pages; non-atomic."}
    except TimeoutError:
        raise RuntimeError("Retention audit exceeded its time budget; no candidates verified.") from None


def register(mcp):
    @mcp.tool
    async def truenas_snapshot_retention_audit(candidate_dataset: str = "", candidate_offset: int = 0):
        """Read-only audit of historical hourly SATA appdata and Backup replicas, with optional exact-dataset candidate page. No deletion or schedule changes."""
        return await audit(candidate_dataset, candidate_offset)
