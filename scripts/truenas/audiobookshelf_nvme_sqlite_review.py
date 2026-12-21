#!/usr/bin/env python3
"""Owner-run stopped Audiobookshelf SQLite comparison. Never opens live DB for writing."""
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import tempfile
from pathlib import Path

ROOTS = (Path("/mnt/USB_Storage_Space/appdata/audiobookshelf/config"),
         Path("/mnt/NVMe/appdata/audiobookshelf/config"))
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


def copy_db(root, scratch):
    root_stat = root.lstat()
    if (not stat.S_ISDIR(root_stat.st_mode) or root.resolve(strict=True) != root
            or not os.path.ismount(root)):
        raise ValueError("Expected exact mounted config dataset.")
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
    stopped()
    with tempfile.TemporaryDirectory(prefix="abs-sqlite-review-") as tmp:
        dirs = [Path(tmp) / str(i) for i in range(2)]
        for d in dirs:
            d.mkdir(mode=0o700)
        observed = [copy_db(root, scratch) for root, scratch in zip(ROOTS, dirs)]
        if observed[0] != observed[1]:
            raise ValueError("Source and target database or sidecars differ.")
        for scratch in dirs:
            integrity(scratch)
        stopped()
    print(json.dumps({"operation": "audiobookshelf-stopped-sqlite-review",
                      "passed": True, "matching_db_and_sidecars": True,
                      "integrity_check": "ok", "application_tested": False}))


if __name__ == "__main__":
    main()
