#!/usr/bin/env python3
"""Fixed-purpose, read-only database archive retention preview.

No archive contents, filenames, arbitrary paths, deletion or MCP sudo.
A metadata-based candidate is not proof that an archive is safe to delete.
"""
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys

BACKUP = Path("/mnt/Backup/system")
APPS = {
    "semaphore": ("semaphore-db", "semaphore-", ".dump"),
    "romm": ("romm-db", "romm-", ".sql"),
    "authentik": ("authentik-db", "authentik-pg18-", ".dump"),
    "mealie": ("mealie-db", "mealie-pg18-", ".dump"),
}
KEEP_DAYS = 90
KEEP_MONTHS = 12
MIN_DAILY_POINTS = 30
MAX_ENTRIES = 1000
FRESH_HOURS = 36
UTC = dt.timezone.utc


def month_index(value):
    return value.year * 12 + value.month - 1


def preview_plan(records, now):
    """Records are (UTC filename timestamp, logical bytes), newest first internally."""
    ordered = sorted(records, reverse=True)
    if any(stamp > now or size <= 0 for stamp, size in ordered):
        raise ValueError("Invalid archive metadata")
    if len({stamp for stamp, _ in ordered}) != len(ordered):
        raise ValueError("Duplicate archive timestamp")
    days = {stamp.date() for stamp, _ in ordered}
    kept = set()
    seen_days, seen_months = set(), set()
    cutoff = now - dt.timedelta(days=KEEP_DAYS)
    oldest_month = month_index(now) - KEEP_MONTHS + 1
    fresh = bool(ordered) and now - ordered[0][0] <= dt.timedelta(hours=FRESH_HOURS)
    if not fresh:
        status = "BLOCKED_STALE_OR_MISSING"
    elif len(days) < MIN_DAILY_POINTS:
        status = "BLOCKED_INSUFFICIENT_DAILY_POINTS"
    else:
        status = "PREVIEW_ONLY"
    for stamp, size in ordered:
        day, month = stamp.date(), month_index(stamp)
        if (status != "PREVIEW_ONLY" or stamp >= cutoff
                or (day not in seen_days and len(seen_days) < MIN_DAILY_POINTS)
                or (month >= oldest_month and month not in seen_months)):
            kept.add(stamp)
        seen_days.add(day)
        seen_months.add(month)
    candidates = [size for stamp, size in ordered if stamp not in kept]
    return {
        "state": status, "archive_count": len(ordered),
        "distinct_utc_days": len(days), "latest_fresh_within_36h": fresh,
        "keep_count": len(kept), "candidate_count": len(candidates),
        "archive_logical_bytes": sum(size for _, size in ordered),
        "candidate_logical_bytes": sum(candidates),
        "restore_verified": False,
    }


def check_ancestor(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 0
            or info.st_mode & 0o022 or path.resolve() != path):
        raise ValueError("Unsafe backup ancestor")
    return info


def check_private_regular(info, device):
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0
            or info.st_mode & 0o077 or info.st_dev != device
            or info.st_nlink != 1):
        raise ValueError("Unsafe archive or lock")


def identity(info):
    return info.st_dev, info.st_ino


def read_records(fd, device, prefix, suffix, now):
    pattern = re.compile(re.escape(prefix) + r"([0-9]{8}T[0-9]{12}Z)" + re.escape(suffix))
    records = []
    ignored = 0
    with os.scandir(fd) as entries:
        for index, entry in enumerate(entries, 1):
            if index > MAX_ENTRIES:
                raise ValueError("Archive inventory limit exceeded")
            if entry.name == ".lock":
                continue
            match = pattern.fullmatch(entry.name)
            if not match:
                ignored += 1
                continue
            info = entry.stat(follow_symlinks=False)
            check_private_regular(info, device)
            stamp = dt.datetime.strptime(match[1], "%Y%m%dT%H%M%S%fZ").replace(tzinfo=UTC)
            if stamp > now or info.st_size <= 0:
                raise ValueError("Unsafe archive timestamp or size")
            records.append((stamp, info.st_size))
    return records, ignored


def preview_app(app, now):
    dirname, prefix, suffix = APPS[app]
    for path in reversed((BACKUP, *BACKUP.parents)):
        check_ancestor(path)
    if not os.path.ismount(BACKUP):
        raise ValueError("Backup dataset not mounted")
    base = BACKUP.stat()
    dest = BACKUP / dirname
    before = check_ancestor(dest)
    if before.st_mode & 0o077 or before.st_dev != base.st_dev:
        raise ValueError("Unsafe private directory")
    fd = os.open(dest, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if identity(os.fstat(fd)) != identity(before):
            raise ValueError("Directory changed")
        lock = os.open(".lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            locked = os.fstat(lock)
            check_private_regular(locked, base.st_dev)
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            records, ignored = read_records(fd, base.st_dev, prefix, suffix, now)
            if (not os.path.ismount(BACKUP)
                    or identity(check_ancestor(BACKUP)) != identity(base)
                    or identity(check_ancestor(dest)) != identity(before)
                    or identity(os.stat(".lock", dir_fd=fd, follow_symlinks=False)) != identity(locked)):
                raise ValueError("Backup mount or lock changed")
            return {"app": app, **preview_plan(records, now),
                    "ignored_nonmatching_entries": ignored}
        finally:
            os.close(lock)
    finally:
        os.close(fd)


def main():
    if sys.argv[1:] != ["preview"] or os.geteuid() != 0:
        print(json.dumps({"passed": False, "error": "Invalid preview invocation."}), file=sys.stderr)
        return 2
    now = dt.datetime.now(UTC)
    apps = []
    for app in APPS:
        try:
            apps.append(preview_app(app, now))
        except (OSError, ValueError, OverflowError):
            apps.append({"app": app, "state": "UNAVAILABLE_OR_UNSAFE",
                         "candidate_count": None})
    passed = all(item["state"] in ("PREVIEW_ONLY", "BLOCKED_INSUFFICIENT_DAILY_POINTS")
                 for item in apps)
    result = {
        "operation": "database-retention-preview", "passed": passed,
        "observed_at_utc": now.isoformat(), "deletion_enabled": False,
        "policy": {"keep_all_days": KEEP_DAYS, "monthly_points_including_current_month": KEEP_MONTHS,
                   "minimum_distinct_utc_days": MIN_DAILY_POINTS},
        "apps": apps,
        "coverage": "Metadata only; logical bytes are not reclaimable space. No deletion or restore verification.",
    }
    print(json.dumps(result, sort_keys=True), file=sys.stdout if passed else sys.stderr)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
