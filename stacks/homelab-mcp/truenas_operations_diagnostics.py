"""Bounded operational diagnostics. No mutation, arbitrary RPC or file content."""
import math
import time
from datetime import datetime, timezone

import truenas_read as tn
from truenas_rolling_update import replication_evidence

GUARD = 4 * 1024**3
MAX_SAMPLES = 20000
SATA = "USB_Storage_Space/appdata"
NVME = "NVMe/appdata"
ABS = "audiobookshelf"
ABS_KEEP = {
    "/podcasts": "/mnt/" + SATA + "/audiobookshelf/podcasts",
    "/mnt/shared/audiobooks": "/mnt/USB_Storage_Space/subvol-105-disk-1/data/audiobooks",
}
MIGRATIONS = {
    ABS: {"move": {"config": "/config", "metadata": "/metadata"},
          "keep": ABS_KEEP},
}
MEDIA = "USB_Storage_Space/subvol-105-disk-1"


def valid_samples(row, field, start, end):
    """Parse bounded reported samples without filling missing observations."""
    if not isinstance(row, dict) or not isinstance(row.get("data"), list):
        return None
    data = row["data"]
    if len(data) > MAX_SAMPLES:
        raise ValueError("Reporting sample limit exceeded.")
    samples = {}
    for raw in data:
        sample = tn._latest_sample(raw, row.get("legend"))
        if not sample:
            continue
        stamp, value = sample.get("time"), sample.get(field)
        if (type(stamp) not in (int, float) or not math.isfinite(stamp)
                or not start <= stamp <= end or type(value) not in (int, float)
                or not math.isfinite(value) or value < 0):
            continue
        if stamp in samples and samples[stamp] != value:
            raise ValueError("Conflicting reporting samples.")
        samples[stamp] = value
    return samples


def sample_summary(row, field, start, end, threshold=None):
    """Summarize valid in-window samples; counts are not elapsed time."""
    samples = valid_samples(row, field, start, end)
    if not samples:
        return None
    latest = max(samples)
    values = list(samples.values())
    return {
        "valid_samples": len(values), "returned_samples": len(row["data"]),
        "min_bytes": min(values), "max_bytes": max(values),
        "mean_bytes": sum(values) / len(values),
        "latest_bytes": samples[latest], "latest_epoch": latest,
        "latest_age_seconds": end - latest,
        "samples_below_guard": (sum(v < threshold for v in values)
                                if threshold is not None else None),
        "latest_meets_guard": (samples[latest] >= threshold
                               if threshold is not None and end - latest <= 120 else None),
    }



# This is a scheduling diagnostic, not an alternative memory admission rule.
# Allow up to two minutes between observations or at the window boundaries;
# averaged reporting points cannot establish a continuous minimum.
MAX_OBSERVATION_GAP = 120


def memory_window(samples, start, end):
    times = sorted(t for t in samples if start <= t < end)
    values = [samples[t] for t in times]
    gaps = [b - a for a, b in zip(times, times[1:])]
    if times:
        gaps.extend((times[0] - start, end - times[-1]))
    largest = max(gaps) if gaps else None
    covered = bool(times and largest <= MAX_OBSERVATION_GAP)
    below = sum(v < GUARD for v in values)
    return {
        "start_utc": datetime.fromtimestamp(start, timezone.utc).isoformat(),
        "end_utc": datetime.fromtimestamp(end, timezone.utc).isoformat(),
        "valid_samples": len(values),
        "min_reported_bytes": min(values) if values else None,
        "samples_below_guard": below if values else None,
        "largest_observation_gap_seconds": largest,
        "observation_coverage_ok": covered,
        "all_reported_samples_meet_guard": (below == 0 if covered else None),
    }


def memory_windows(samples, start, end):
    if samples is None:
        return None
    # Use full UTC hours only; do not mistake a partial hour for a safe hour.
    first = ((start + 3599) // 3600) * 3600
    hourly = [memory_window(samples, t, t + 3600)
              for t in range(first, end - 3599, 3600)]
    return {
        "recent_15_minutes": memory_window(samples, max(start, end - 900), end),
        "full_utc_hours": hourly,
        "observed_candidate_hours": sum(w["all_reported_samples_meet_guard"] is True
                                        for w in hourly),
        "max_observation_gap_seconds": MAX_OBSERVATION_GAP,
        "coverage": "Observed reporting windows only, not guaranteed continuous headroom, "
                    "a future schedule recommendation, or a restore authorization. "
                    "No ARC bytes are added to available memory.",
    }


async def memory_readiness(hours):
    if type(hours) is not int or not 1 <= hours <= 24:
        raise ValueError("Hours must be 1-24.")
    end = int(time.time())
    start = end - hours * 3600
    graphs = [{"name": name, "identifier": None} for name in ("memory", "arcsize")]
    rows = await tn._read("reporting.get_data", [graphs,
                         {"start": start, "end": end, "aggregate": True}])
    if not isinstance(rows, list) or len(rows) > 2:
        raise ValueError("Unexpected memory reporting result.")
    result = {}
    windows = None
    for name, field, threshold in (("memory", "available", GUARD),
                                    ("arcsize", "size", None)):
        matching = [r for r in rows if isinstance(r, dict) and r.get("name") == name]
        result[name] = sample_summary(matching[0], field, start, end, threshold) if len(matching) == 1 else None
        if name == "memory" and len(matching) == 1:
            windows = memory_windows(valid_samples(matching[0], field, start, end), start, end)
    return {"observed_at": datetime.now(timezone.utc).isoformat(),
            "hours_requested": hours, "restore_guard_bytes": GUARD,
            "available_memory": result["memory"], "arc": result["arcsize"],
            "available_memory_windows": windows,
            "restore_execution_authorized": False,
            "coverage": "Reported samples only; not continuous durations, actual restore preflight, "
                        "OOM, swap or per-process attribution. ARC size is not application memory pressure."}


def acl_bits(ace):
    p = ace.get("perms")
    if not isinstance(p, dict) or any(type(p.get(k)) is not bool
                                      for k in ("READ", "WRITE", "EXECUTE")):
        raise ValueError("Unexpected POSIX ACL permissions.")
    return sum(v for k, v in (("READ", 4), ("WRITE", 2), ("EXECUTE", 1)) if p[k])


def acl_text(bits):
    return "".join(c if bits & n else "-" for c, n in zip("rwx", (4, 2, 1)))


def posix_entries(acl, default=False):
    entries = {}
    for ace in acl.get("entries", []):
        if ace.get("default") is not default:
            continue
        tag, ident = ace.get("tag"), ace.get("id")
        if tag in ("USER_OBJ", "GROUP_OBJ", "MASK", "OTHER"):
            key = (tag, -1)
        elif tag in ("USER", "GROUP") and type(ident) is int and ident >= 0:
            key = (tag, ident)
        else:
            raise ValueError("Unsupported POSIX ACL entry.")
        if key in entries:
            raise ValueError("Duplicate POSIX ACL entry.")
        entries[key] = acl_bits(ace)
    if entries:
        if not all((k, -1) in entries for k in ("USER_OBJ", "GROUP_OBJ", "OTHER")):
            raise ValueError("Incomplete POSIX ACL.")
        if any(k[0] in ("USER", "GROUP") for k in entries) and ("MASK", -1) not in entries:
            raise ValueError("Missing named-entry ACL mask.")
    return entries


def acl_effective(entries, key):
    value = entries[key]
    if key[0] in ("USER", "GROUP", "GROUP_OBJ"):
        return value & entries.get(("MASK", -1), 7)
    return value


def direct_access(entries, uid, owner):
    # Cannot derive group access without trusted group membership and Samba policy.
    key = ("USER_OBJ", -1) if owner == uid else ("USER", uid)
    return acl_effective(entries, key) if key in entries else None


def grant_directory(entries, uid, owner=None):
    if not entries:
        raise ValueError("No ACL to amend.")
    out = dict(entries)
    if uid == owner:
        out[("USER_OBJ", -1)] = 7
    else:
        mask = entries.get(("MASK", -1), entries[("GROUP_OBJ", -1)])
        exposed = 7 & ~mask
        for key in entries:
            if key[0] in ("USER", "GROUP", "GROUP_OBJ") and key != ("USER", uid):
                out[key] &= ~exposed
        out[("USER", uid)] = 7
        out[("MASK", -1)] = 7
    for key in entries:
        if key in (("MASK", -1), ("USER", uid)) or (owner == uid and key == ("USER_OBJ", -1)):
            continue
        if acl_effective(out, key) != acl_effective(entries, key):
            raise ValueError("Proposed change affects other effective ACL entries.")
    return out


def acl_projection(entries):
    return [{"tag": k[0], "id": k[1], "permissions": acl_text(v)}
            for k, v in sorted(entries.items())]


async def media_acl_preview(relative_dir, uid):
    if type(uid) is not int or not 1 <= uid <= 2**31-2:
        raise ValueError("Positive numeric non-root UID required.")
    if not isinstance(relative_dir, str) or not (relative_dir == "data"
                                                  or relative_dir.startswith("data/")):
        raise ValueError("Only directories within the Media share are supported.")
    # Existing dataset allowlist and symlink/mount checks apply to every prefix.
    await tn._diagnostic_directory(MEDIA, relative_dir, max_depth=12)
    ancestors = []
    parts = relative_dir.split("/")
    for i in range(1, len(parts) + 1):
        name = "/".join(parts[:i])
        acl = await tn._directory_acl(MEDIA, name, max_depth=12)
        if acl.get("acltype") != "POSIX1E" or acl.get("truncated") is not False:
            raise ValueError("Expected complete POSIX ACL.")
        access = posix_entries(acl)
        if not access:
            raise ValueError("Missing access ACL.")
        bits = direct_access(access, uid, acl.get("uid"))
        ancestors.append({"relative_dir": name, "direct_effective": acl_text(bits)
                          if bits is not None else None,
                          "direct_traverse": bool(bits & 1) if bits is not None else None})
    defaults = posix_entries(acl, default=True)
    proposed = grant_directory(access, uid, acl.get("uid"))
    return {"uid": uid, "relative_dir": relative_dir, "ancestors": ancestors,
            "access_before": acl_projection(access), "access_preview": acl_projection(proposed),
            "default_before": acl_projection(defaults) if defaults else None,
            "default_preview": acl_projection(grant_directory(defaults, uid)) if defaults else None,
            "default_acl_absent": not defaults, "write_authorized": False,
            "coverage": "Single directory preview and ancestor direct-user ACLs only; "
                        "no group membership, SMB access, file/delete test, recursive change or new default ACL."}


def dataset_used(row):
    prop = row.get("used")
    if not isinstance(prop, dict):
        return None
    try:
        value = int(prop.get("rawvalue"))
        return value if value >= 0 else None
    except (ValueError, TypeError):
        return None


async def migration_preview(profile):
    if profile not in MIGRATIONS:
        raise ValueError("Unknown migration planning profile.")
    spec = MIGRATIONS[profile]
    app = await tn._installed_app(profile)
    raw = await tn._app_mounts(profile)
    expected = {dest: "/mnt/" + SATA + "/" + profile + "/" + child
                for child, dest in spec["move"].items()}
    expected.update(spec["keep"])
    rows = raw.get("containers")
    mounts_ok = False
    if isinstance(rows, list) and len(rows) == 1 and rows[0].get("service") == profile:
        mounts = rows[0].get("mounts")
        if isinstance(mounts, list) and len(mounts) == len(expected):
            actual = {m.get("destination"): m.get("source") for m in mounts if m.get("type") == "bind"}
            mounts_ok = actual == expected
    leaves = []
    for child, dest in spec["move"].items():
        source = SATA + "/" + profile + "/" + child
        target = NVME + "/" + profile + "/" + child
        src = await tn._exact_dataset(source)
        children = await tn._read("pool.dataset.query", [[["id", "^", source + "/"]],
                   {"limit": 1, "extra": {"flat": True, "retrieve_user_props": False}}])
        target_row = await tn._exact_dataset(target, required=False)
        props = await tn._dataset_root_stat(source)
        leaves.append({"source": source, "target": target, "container_mount": dest,
                       "source_is_leaf": children == [],
                       "target_dataset_absent": target_row is None,
                       "source_root": props["stat"],
                       "used_bytes": dataset_used(src)})
    pools = await tn._read("pool.query", [])
    healthy = isinstance(pools, list) and all(any(
        p.get("name") == name and p.get("status") == "ONLINE" and p.get("healthy") is True
        for p in pools if isinstance(p, dict)) for name in ("USB_Storage_Space", "NVMe", "Backup"))
    try:
        replica = await replication_evidence({"datasets": tuple(profile + "/" + child
                                              for child in spec["move"])})
    except (ValueError, RuntimeError, OSError):
        replica = False
    return {"profile": profile, "running": app.get("state") == "RUNNING",
            "exact_current_mounts": mounts_ok, "healthy_pools": healthy,
            "recent_matching_source_replicas": replica, "leaves": leaves,
            "unchanged_mounts": spec["keep"], "execution_ready": False,
            "blockers": ["SQLITE_CONSISTENCY_UNVERIFIED", "TARGET_PARENT_AND_REPLICA_POLICY_UNVERIFIED",
                         "APP_SPECIFIC_SWITCH_WORKFLOW_NOT_IMPLEMENTED"],
            "coverage": "Read-only candidate plan. No datasets created, source stopped, "
                        "replication submitted, configuration changed or SQLite content read."}


def register(mcp):
    @mcp.tool
    async def truenas_restore_memory_readiness(hours: int = 24):
        """Summarize available memory and ARC samples against the existing 4 GiB restore guard."""
        return await memory_readiness(hours)

    @mcp.tool
    async def truenas_media_acl_preview(relative_dir: str, uid: int):
        """Preview a named non-root POSIX directory ACL grant inside Media; no permission changes."""
        return await media_acl_preview(relative_dir, uid)

    @mcp.tool
    async def truenas_nvme_migration_preview(profile: str):
        """Plan fixed candidate NVMe appdata leaf migrations; no changes."""
        return await migration_preview(profile)
