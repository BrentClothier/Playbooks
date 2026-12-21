#!/usr/bin/env python3
"""Owner-run stopped Audiobookshelf SQLite comparison. Never opens live DB for writing."""
import hashlib
import json
import os
import sqlite3
import re
import sys
import stat
import subprocess
import tempfile
from pathlib import Path

DATASETS = ("USB_Storage_Space/appdata/audiobookshelf/config",
            "NVMe/appdata/audiobookshelf/config")
SNAP = re.compile(r"before-nvme-abs-[0-9]{8}T[0-9]{12}Z")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "HOME": "/root"}
DB = "absdatabase.sqlite"
FILES = (DB, DB + "-wal", DB + "-journal")
MAX_BYTES = 512 * 1024 * 1024


def stopped():
    out = subprocess.run(["/usr/bin/docker", "--host", "unix:///var/run/docker.sock",
                          "ps", "-q", "--filter", "label=com.docker.compose.project=ix-audiobookshelf"],
                         check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         timeout=15, env={"PATH": "/usr/bin:/bin", "HOME": "/root"})
    if out.stdout.strip():
        raise ValueError("Audiobookshelf still running.")


def capture(args):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True,
                          timeout=15, env=ENV).stdout.strip()


def snapshot_name(value):
    if not isinstance(value, str) or not SNAP.fullmatch(value):
        raise ValueError("Expected exact Audiobookshelf migration receipt snapshot name.")
    return value


def snapshot_roots(snapshot):
    """Verify exact snapshot mounts, identity, latest position and no new writes."""
    snapshot_name(snapshot)
    roots, guids = [], []
    for dataset in DATASETS:
        live = Path("/mnt") / dataset
        ident = dataset + "@" + snapshot
        if live.resolve(strict=True) != live:
            raise ValueError("Unexpected live dataset path.")
        if capture(["/usr/bin/findmnt", "-n", "-T", str(live), "-o", "SOURCE,FSTYPE"]) != dataset + " zfs":
            # findmnt may align columns with multiple spaces.
            if capture(["/usr/bin/findmnt", "-n", "-T", str(live), "-o", "SOURCE,FSTYPE"]).split() != [dataset, "zfs"]:
                raise ValueError("Unexpected live dataset mount.")
        names = capture(["/usr/sbin/zfs", "list", "-H", "-p", "-t", "snapshot",
                         "-d", "1", "-s", "createtxg", "-o", "name", dataset]).splitlines()
        exact = [n for n in names if n.startswith(dataset + "@")]
        if not 1 <= len(exact) <= 512 or exact[-1] != ident or len(set(exact)) != len(exact):
            raise ValueError("Receipt snapshot is not the exact latest snapshot.")
        if capture(["/usr/sbin/zfs", "get", "-Hp", "-o", "value", "written@" + snapshot, dataset]) != "0":
            raise ValueError("Dataset changed since receipt snapshot.")
        guid = capture(["/usr/sbin/zfs", "get", "-Hp", "-o", "value", "guid", ident])
        if not re.fullmatch(r"[1-9][0-9]{0,19}", guid):
            raise ValueError("Snapshot GUID unavailable.")
        root = live / ".zfs" / "snapshot" / snapshot
        # Accessing the file metadata triggers ZFS snapshot automount; ismount
        # alone can be false until this point. Do not follow a file symlink.
        (root / DB).lstat()
        fields = capture(["/usr/bin/findmnt", "-n", "-T", str(root),
                          "-o", "SOURCE,FSTYPE,OPTIONS"]).split()
        if (len(fields) != 3 or fields[:2] != [ident, "zfs"]
                or "ro" not in fields[2].split(",") or "rw" in fields[2].split(",")
                or root.resolve(strict=True) != root
                or not (os.statvfs(root).f_flag & os.ST_RDONLY)):
            raise ValueError("Expected exact read-only receipt snapshot mount.")
        roots.append(root)
        guids.append(guid)
    if guids[0] != guids[1]:
        raise ValueError("Receipt snapshot identities differ.")
    return tuple(roots), tuple(guids)


def copy_db(root, scratch):
    root_stat = root.lstat()
    if (not stat.S_ISDIR(root_stat.st_mode) or root.resolve(strict=True) != root
            or not (os.statvfs(root).f_flag & os.ST_RDONLY)):
        raise ValueError("Expected exact read-only snapshot directory.")
    digests = {}
    total = 0
    for name in FILES:
        src = root / name
        try:
            fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            if name == DB:
                raise ValueError("Expected database missing.") from None
            continue
        with os.fdopen(fd, "rb") as f:
            before = os.fstat(f.fileno())
            if (not stat.S_ISREG(before.st_mode) or before.st_dev != root_stat.st_dev
                    or before.st_nlink != 1 or before.st_size > MAX_BYTES
                    or (name == DB and before.st_size < 100)):
                raise ValueError("Unexpected database file metadata.")
            total += before.st_size
            if total > MAX_BYTES:
                raise ValueError("Database exceeds bounded review size.")
            h = hashlib.sha256()
            with (scratch / name).open("xb") as dst:
                remaining = before.st_size
                while remaining:
                    data = f.read(min(1024 * 1024, remaining))
                    if not data:
                        raise ValueError("Database changed during copy.")
                    dst.write(data)
                    h.update(data)
                    remaining -= len(data)
                if f.read(1):
                    raise ValueError("Database grew during copy.")
            after = os.fstat(f.fileno())
            def identity(s):
                return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
            if identity(before) != identity(after) or identity(after) != identity(src.lstat()):
                raise ValueError("Database changed during review.")
            digests[name] = h.hexdigest()
    return digests


def integrity(scratch):
    # Scratch-only recovery (including WAL/journal) is allowed; no source or
    # destination DB is opened by SQLite. Do not print data or diagnostic rows.
    with sqlite3.connect(scratch / DB, timeout=5) as con:
        con.execute("PRAGMA trusted_schema=OFF")
        rows = con.execute("PRAGMA integrity_check").fetchmany(2)
        if rows != [("ok",)]:
            raise ValueError("SQLite integrity check failed.")


def main():
    if os.geteuid() != 0:
        raise SystemExit("Run as owner with sudo.")
    os.umask(0o077)
    if len(sys.argv) != 2:
        raise SystemExit("Usage: audiobookshelf_nvme_sqlite_review.py RECEIPT_SNAPSHOT")
    snapshot = snapshot_name(sys.argv[1])
    stopped()
    roots, guids = snapshot_roots(snapshot)
    with tempfile.TemporaryDirectory(prefix="abs-sqlite-review-") as tmp:
        dirs = [Path(tmp) / str(i) for i in range(2)]
        for d in dirs:
            d.mkdir(mode=0o700)
        observed = [copy_db(root, scratch) for root, scratch in zip(roots, dirs)]
        if observed[0] != observed[1]:
            raise ValueError("Source and target database or sidecars differ.")
        for scratch in dirs:
            integrity(scratch)
        stopped()
        if snapshot_roots(snapshot) != (roots, guids):
            raise ValueError("Snapshot identity changed during review.")
    print(json.dumps({"operation": "audiobookshelf-stopped-sqlite-review",
                      "passed": True, "matching_db_and_sidecars": True,
                      "snapshot_identity_verified": True,
                      "integrity_check": "ok", "application_tested": False}))


if __name__ == "__main__":
    main()
