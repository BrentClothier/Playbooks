#!/usr/bin/env python3
"""Owner-installed, fixed-purpose local Authentik logical backup.

No MCP sudo grant. No secrets, database contents, or raw subprocess output
are emitted. Catalog validation is not a restore test.
"""
import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

SOURCE = Path("/mnt/USB_Storage_Space/appdata/authentik-catalog/database")
BACKUP = Path("/mnt/Backup/system")
DEST = BACKUP / "authentik-db"
PROJECT = "ix-authentik-catalog"
IMAGE_PATTERN = re.compile(r"(?:docker\.io/library/)?postgres:18\.[0-9]+-trixie@sha256:[0-9a-f]{64}")
PG_MAJOR = 18
DOCKER = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}


def run(args, **kwargs):
    return subprocess.run(DOCKER + args, check=True, stderr=subprocess.DEVNULL,
                          env=ENV, timeout=600, **kwargs)


def capture(args):
    return run(args, stdout=subprocess.PIPE, text=True).stdout.strip()


def check_mount(path):
    if path.resolve() != path or not path.is_dir() or not os.path.ismount(path):
        raise ValueError("Expected canonical dataset mount")


def private_dir(path):
    # All path components must be protected before writing credential-bearing data.
    for parent in path.parents:
        s = parent.stat()
        if parent.resolve() != parent or s.st_uid != 0 or s.st_mode & 0o022:
            raise ValueError("Unsafe backup ancestor")
    path.mkdir(mode=0o700, exist_ok=True)
    s = path.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o077:
        raise ValueError("Unsafe backup directory")


def container_id():
    ids = capture(["ps", "--no-trunc", "--filter", "label=com.docker.compose.project=" + PROJECT,
                   "--filter", "label=com.docker.compose.service=postgres",
                   "--format", "{{.ID}}"]).splitlines()
    if len(ids) != 1 or not re.fullmatch(r"[0-9a-f]{64}", ids[0]):
        raise ValueError("Expected one running PostgreSQL service")
    cid = ids[0]
    if not IMAGE_PATTERN.fullmatch(capture(["inspect", "--format", "{{.Config.Image}}", cid])):
        raise ValueError("Unexpected database image")
    mounts = json.loads(capture(["inspect", "--format", "{{json .Mounts}}", cid]))
    matches = [m for m in mounts if m.get("Destination") == "/var/lib/postgresql"]
    if (len(matches) != 1 or matches[0].get("Type") != "bind"
            or matches[0].get("Source") != str(SOURCE) or matches[0].get("RW") is not True):
        raise ValueError("Unexpected database mount")
    return cid


def verify_database(cid):
    # Trust the owner-reviewed catalog image selection, not a fixed digest.
    # Check both local client tools and the actual authenticated server major.
    for tool in ("pg_dump", "pg_restore"):
        version = capture(["exec", "--user", "999:999", cid, tool, "--version"])
        if not re.fullmatch(re.escape(tool) + r" \(PostgreSQL\) 18(?:\.[0-9]+)?(?: [^\r\n]+)?", version):
            raise ValueError("Unexpected PostgreSQL client major")
    version = capture(["exec", "--user", "999:999", cid, "sh", "-c",
        'test "$POSTGRES_USER" = authentik && test "$POSTGRES_DB" = authentik && '
        'test -n "$POSTGRES_PASSWORD" && export PGPASSWORD="$POSTGRES_PASSWORD" && '
        'exec psql --no-psqlrc --no-password --tuples-only --no-align '
        '--host=127.0.0.1 --port="${PGPORT:-5432}" '
        '--username="$POSTGRES_USER" --dbname="$POSTGRES_DB" '
        '--command="SHOW server_version_num"'])
    if not re.fullmatch(r"[0-9]{6}", version) or int(version) // 10000 != PG_MAJOR:
        raise ValueError("Unexpected PostgreSQL server major")


def create_archive(cid, dest, before_publish):
    # Publish a unique final name by hard link only after a successful dump,
    # header/catalog check and mount revalidation. Never replace an archive.
    with tempfile.NamedTemporaryFile(dir=dest, prefix=".partial-", delete=False) as out:
        tmp = Path(out.name)
        try:
            run(["exec", "--user", "999:999", cid, "sh", "-c",
                 'test "$POSTGRES_USER" = authentik && test "$POSTGRES_DB" = authentik && '
                 'test -n "$POSTGRES_PASSWORD" && export PGPASSWORD="$POSTGRES_PASSWORD" && '
                 'exec pg_dump --format=custom --no-password --host=127.0.0.1 '
                 '--port="${PGPORT:-5432}" --username="$POSTGRES_USER" --dbname="$POSTGRES_DB"'],
                stdout=out)
            out.flush()
            os.fsync(out.fileno())
            size = out.tell()
            if not size:
                raise ValueError("Empty archive")
            with tmp.open("rb") as inp:
                run(["exec", "-i", "--user", "999:999", cid,
                     "pg_restore", "--list"], stdin=inp, stdout=subprocess.DEVNULL)
            before_publish()
            stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            final = dest / ("authentik-pg18-" + stamp + ".dump")
            os.link(tmp, final)
            fd = os.open(dest, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            return size
        finally:
            tmp.unlink(missing_ok=True)


def backup():
    if os.geteuid() != 0:
        raise ValueError("Local root execution required")
    os.umask(0o077)
    check_mount(SOURCE)
    check_mount(BACKUP)
    device = BACKUP.stat().st_dev
    source_device = SOURCE.stat().st_dev
    if source_device == device:
        raise ValueError("Backup must be on separate dataset")
    private_dir(DEST)
    if DEST.stat().st_dev != device:
        raise ValueError("Unexpected nested backup mount")
    def revalidate():
        check_mount(SOURCE)
        check_mount(BACKUP)
        private_dir(DEST)
        if (SOURCE.stat().st_dev != source_device or BACKUP.stat().st_dev != device
                or DEST.stat().st_dev != device or container_id() != cid):
            raise ValueError("Backup mount changed")
    fd = os.open(DEST / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        s = os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o077:
            raise ValueError("Unsafe lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        cid = container_id()
        verify_database(cid)
        size = create_archive(cid, DEST, revalidate)
        return {"operation": "authentik-db-backup", "passed": True,
                "bytes": size, "catalog_validated": True, "restore_tested": False}
    finally:
        os.close(fd)


def main():
    if sys.argv[1:] != ["backup"]:
        print(json.dumps({"operation": "authentik-db-backup", "passed": False,
                          "error": "Invalid backup invocation."}, sort_keys=True), file=sys.stderr)
        return 2
    try:
        result = backup()
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        result = {"operation": "authentik-db-backup", "passed": False,
                  "error": "Local preflight, dump or catalog validation failed."}
    # TrueNAS cron can suppress successful stdout while mailing failure stderr.
    print(json.dumps(result, sort_keys=True),
          file=sys.stdout if result["passed"] else sys.stderr)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
