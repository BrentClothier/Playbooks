#!/usr/bin/env python3
"""Owner-run isolated verification of latest four production logical dumps.

No production container commands, host binds, published ports, credentials,
archive writes, or automatic image pulls. Test data exists only in tmpfs.
Successful import and table scans do not prove application recovery.
"""
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import uuid

BACKUP = Path("/mnt/Backup/system")
PG18 = "postgres:18.7-trixie@sha256:64c8b0d31e4ab6ea665e8426ea406a94bf52de3c05b3a4a8bf713704eefa9328"
PROFILES = {
    "semaphore": ("semaphore-", ".dump", "postgres:16.16-trixie@sha256:73e58c1416f6a41db12def341b6ae0b2da6f279e7a8474c866ea7f81c5634986", 16),
    "romm": ("romm-", ".sql", "mariadb:13.0.2@sha256:54f493ea0d60b621a5bff84e5b20100f8b86b6efa6b79158e04756c5194a5e4d", 13),
    "authentik": ("authentik-pg18-", ".dump", PG18, 18),
    "mealie": ("mealie-pg18-", ".dump", PG18, 18),
}
DOCKER = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
LABEL = "homelab.logical-restore-test"
CID = re.compile(r"[0-9a-f]{64}")
MAX_ARCHIVE = 512 * 1024 * 1024
MAX_ENTRIES = 1000
MAX_TABLES = 2000


def docker(args, *, stdin=None, capture=False, timeout=60):
    result = subprocess.run(DOCKER + args, stdin=stdin,
                            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, env=ENV, check=True, timeout=timeout)
    return result.stdout.decode("utf-8").strip() if capture else None


def private_regular(s, device):
    if (not stat.S_ISREG(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o077
            or s.st_nlink != 1 or s.st_dev != device):
        raise ValueError("Unsafe archive or lock")


def directory(path, private=False):
    s = path.lstat()
    if (not stat.S_ISDIR(s.st_mode) or s.st_uid != 0
            or s.st_mode & (0o077 if private else 0o022)
            or path.resolve() != path):
        raise ValueError("Unsafe directory")
    return s


def identity(s):
    return s.st_dev, s.st_ino


def archive_identity(s):
    return identity(s), s.st_size, s.st_mtime_ns, s.st_ctime_ns


def latest_name(fd, prefix, suffix, now):
    pattern = re.compile(re.escape(prefix) + r"([0-9]{8}T[0-9]{12}Z)" + re.escape(suffix))
    candidates = []
    with os.scandir(fd) as entries:
        for index, entry in enumerate(entries, 1):
            if index > MAX_ENTRIES:
                raise ValueError("Archive inventory limit")
            match = pattern.fullmatch(entry.name)
            if match:
                stamp = dt.datetime.strptime(match[1], "%Y%m%dT%H%M%S%fZ").replace(tzinfo=dt.timezone.utc)
                if stamp > now:
                    raise ValueError("Future archive")
                candidates.append((stamp, entry.name))
    if not candidates:
        raise ValueError("No matching archive")
    stamp, name = max(candidates)
    if now - stamp > dt.timedelta(hours=36):
        raise ValueError("Latest archive stale")
    return stamp, name


@contextlib.contextmanager
def archive(app):
    prefix, suffix, _, _ = PROFILES[app]
    for path in reversed((BACKUP, *BACKUP.parents)):
        directory(path)
    if not os.path.ismount(BACKUP):
        raise ValueError("Backup mount missing")
    base = directory(BACKUP)
    dest = BACKUP / (app + "-db")
    ds = directory(dest, private=True)
    if ds.st_dev != base.st_dev:
        raise ValueError("Unexpected backup mount")
    fd = os.open(dest, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if identity(os.fstat(fd)) != identity(ds):
            raise ValueError("Directory changed")
        lock = os.open(".lock", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
        try:
            locked = os.fstat(lock)
            private_regular(locked, base.st_dev)
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            stamp, name = latest_name(fd, prefix, suffix, dt.datetime.now(dt.timezone.utc))
            archive_fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
            with os.fdopen(archive_fd, "rb") as inp:
                before = os.fstat(inp.fileno())
                private_regular(before, base.st_dev)
                if not 0 < before.st_size <= MAX_ARCHIVE:
                    raise ValueError("Archive outside test size bound")
                yield inp, stamp, before.st_size
                if (archive_identity(os.fstat(inp.fileno())) != archive_identity(before)
                        or archive_identity(os.stat(name, dir_fd=fd, follow_symlinks=False)) != archive_identity(before)
                        or not os.path.ismount(BACKUP)
                        or identity(directory(BACKUP)) != identity(base)
                        or identity(directory(dest, private=True)) != identity(ds)
                        or identity(os.stat(".lock", dir_fd=fd, follow_symlinks=False)) != identity(locked)):
                    raise ValueError("Archive or mount changed")
        finally:
            os.close(lock)
    finally:
        os.close(fd)


def digest(inp):
    inp.seek(0)
    h = hashlib.sha256()
    while chunk := inp.read(1024 * 1024):
        h.update(chunk)
    inp.seek(0)
    return h.digest()


def local_image(app):
    _, _, ref, major = PROFILES[app]
    # Digest references resolve by repository, not a mutable version tag.
    lookup = ref.split(":")[0] + "@" + ref.split("@")[1] if "@" in ref else ref
    info = json.loads(docker(["image", "inspect", lookup], capture=True))
    if len(info) != 1:
        raise ValueError("Expected one cached image")
    img = info[0]
    ident = img.get("Id", "")
    # Reviewed linux/amd64 image configuration IDs for the Dec 16 builds.
    expected_ids = {
        "semaphore": "sha256:ed7ec702e8139f8857382358c4cdd18602c4f57bfc30e03d7f53ddc1ca3fe4e5",
        "romm": "sha256:9606a92b7a4a4fb20c177fbb90fd08d7b60b8aa7a25c22107c6fafcc7d430c2f",
    }
    if app in expected_ids and ident != expected_ids[app]:
        raise ValueError("Reviewed image configuration ID mismatch")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", ident):
        raise ValueError("Unexpected image ID")
    if "@sha256:" in ref:
        # Docker may normalize the registry and library prefix.
        repo, wanted = ref.split("@")
        allowed = {repo + "@" + wanted, "docker.io/library/" + repo.split(":")[0] + "@" + wanted,
                   repo.split(":")[0] + "@" + wanted}
        if not allowed.intersection(img.get("RepoDigests") or []):
            raise ValueError("Cached digest not verified")
    elif ref not in (img.get("RepoTags") or []):
        raise ValueError("Cached tag not verified")
    expected = "/var/lib/mysql" if app == "romm" else (
        "/var/lib/postgresql" if major >= 18 else "/var/lib/postgresql/data")
    if set((img.get("Config") or {}).get("Volumes") or {}) - {expected}:
        raise ValueError("Unexpected declared image volume")
    return ident, expected


def create_args(app, image, data, token):
    args = ["create", "--name", "homelab-restore-" + token,
            "--label", LABEL + "=" + token, "--pull=never", "--network=none",
            "--read-only", "--security-opt=no-new-privileges", "--log-driver=none",
            "--memory=3g", "--memory-swap=3g", "--cpus=1", "--pids-limit=256",
            "--tmpfs", data + ":rw,nosuid,nodev,size=2g",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m,mode=1777"]
    if app == "romm":
        return args + ["--tmpfs", "/run/mysqld:rw,nosuid,nodev,size=16m",
                       "-e", "MARIADB_ALLOW_EMPTY_ROOT_PASSWORD=1",
                       image, "--skip-networking", "--event-scheduler=OFF"]
    return args + ["--tmpfs", "/var/run/postgresql:rw,nosuid,nodev,size=16m",
                   "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
                   "-e", "POSTGRES_USER=restorecheck", "-e", "POSTGRES_DB=" + app,
                   image, "-c", "listen_addresses=", "-c", "archive_mode=off"]


def inspect_owned(cid, token):
    info = json.loads(docker(["inspect", cid], capture=True))
    if (len(info) != 1 or info[0].get("Id") != cid
            or info[0].get("Config", {}).get("Labels", {}).get(LABEL) != token):
        raise ValueError("Scratch identity not verified")
    return info[0]


def verify_isolation(info, image, data):
    host = info["HostConfig"]
    if (info.get("Image") != image or host.get("NetworkMode") != "none"
            or host.get("Privileged") or host.get("Binds") or host.get("PortBindings")
            or host.get("VolumesFrom") or host.get("Devices") or host.get("DeviceRequests")
            or host.get("PublishAllPorts") or not host.get("ReadonlyRootfs")
            or data not in (host.get("Tmpfs") or {})
            or any(m.get("Type") != "tmpfs" for m in info.get("Mounts", []))):
        raise ValueError("Scratch isolation check failed")


@contextlib.contextmanager
def scratch(app):
    image, data = local_image(app)
    token = uuid.uuid4().hex
    cid = docker(create_args(app, image, data, token), capture=True)
    if not CID.fullmatch(cid):
        raise ValueError("Unexpected scratch container ID")
    try:
        verify_isolation(inspect_owned(cid, token), image, data)
        docker(["start", cid])
        verify_isolation(inspect_owned(cid, token), image, data)
        yield cid
    finally:
        # Remove only the exact container created by this invocation.
        inspect_owned(cid, token)
        docker(["rm", "-f", "-v", cid])


def query(cid, app, sql):
    if app == "romm":
        return docker(["exec", cid, "mariadb", "-uroot", "--protocol=socket",
                       "--batch", "--skip-column-names", "--raw", "-e", sql], capture=True)
    return docker(["exec", cid, "psql", "-X", "-w", "-U", "restorecheck",
                   "-d", app, "-At", "-v", "ON_ERROR_STOP=1", "-c", sql], capture=True)


def ready(cid, app):
    process = "mariadbd" if app == "romm" else "postgres"
    for _ in range(60):
        try:
            # Entrypoint's temporary initialization server is not PID 1.
            if (docker(["exec", cid, "cat", "/proc/1/comm"], capture=True, timeout=5) == process
                    and query(cid, app, "SELECT 1") == "1"):
                version = query(cid, app, "SELECT VERSION()" if app == "romm" else "SHOW server_version_num")
                expected = PROFILES[app][3]
                if (app == "romm" and not version.startswith(str(expected) + ".")) or (
                        app != "romm" and (not version.isdecimal() or int(version) // 10000 != expected)):
                    raise ValueError("Unexpected database major")
                return
        except subprocess.CalledProcessError:
            pass
        time.sleep(2)
    raise ValueError("Scratch database readiness timeout")


def restore_args(cid, app):
    if app == "romm":
        return ["exec", "-i", cid, "mariadb", "-uroot", "--protocol=socket", "--binary-mode"]
    return ["exec", "-i", cid, "pg_restore", "-w", "-U", "restorecheck", "-d", app,
            "--exit-on-error", "--single-transaction", "--no-owner", "--no-acl"]


def inventory(cid, app):
    if app == "romm":
        names = query(cid, app, "SELECT TABLE_NAME FROM information_schema.TABLES "
                      "WHERE TABLE_SCHEMA='romm' AND TABLE_TYPE='BASE TABLE' ORDER BY TABLE_NAME")
        prefix, quote = "romm.", chr(96)
    else:
        names = query(cid, app, "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
        prefix, quote = "public.", '"'
    tables = names.splitlines()
    if not 0 < len(tables) <= MAX_TABLES or len(tables) != len(set(tables)):
        raise ValueError("Unexpected restored table inventory")
    total = 0
    deadline = time.monotonic() + 180
    for name in tables:
        if time.monotonic() > deadline:
            raise ValueError("Table inventory time budget exceeded")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise ValueError("Unsupported table identifier")
        count = query(cid, app, "SELECT count(*) FROM " + prefix + quote + name + quote)
        if not count.isdecimal():
            raise ValueError("Unexpected table count")
        total += int(count)
    if total <= 0:
        raise ValueError("Restored database contains no rows")
    return len(tables), total


def verify(app):
    stage = "archive"
    try:
        with archive(app) as (inp, stamp, size):
            before = digest(inp)
            stage = "scratch"
            with scratch(app) as cid:
                stage = "readiness"
                ready(cid, app)
                stage = "import"
                docker(restore_args(cid, app), stdin=inp, timeout=900)
                stage = "inventory"
                tables, rows = inventory(cid, app)
                stage = "cleanup"
            stage = "archive_recheck"
            if digest(inp) != before:
                raise ValueError("Archive changed during restore")
        return {"app": app, "passed": True, "restore_tested": True,
                "archive_utc": stamp.isoformat(), "archive_bytes": size,
                "tables_read": tables, "rows_counted": rows,
                "archive_stable_during_test": True, "application_tested": False,
                "grants_tested": False}
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return {"app": app, "passed": False, "restore_tested": False, "failed_stage": stage}


def main():
    os.umask(0o077)
    if os.geteuid() != 0 or len(sys.argv) != 3 or sys.argv[1] != "restore-test" or sys.argv[2] not in PROFILES:
        print(json.dumps({"passed": False, "error": "Invalid restore invocation."}), file=sys.stderr)
        return 2
    # Keep the host responsive; only one test at a time is intended.
    try:
        available = next(int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()
                         if line.startswith("MemAvailable:"))
        if available < 4 * 1024 * 1024:
            raise ValueError("Insufficient memory headroom")
    except (OSError, ValueError, StopIteration):
        print(json.dumps({"passed": False, "error": "Host memory preflight failed."}), file=sys.stderr)
        return 1
    # Lock the reviewed installed script inode, without creating any new files.
    try:
        fd = os.open(__file__, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            s = os.fstat(fd)
            if not stat.S_ISREG(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022:
                raise ValueError("Unsafe installed helper")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = verify(sys.argv[2])
        finally:
            os.close(fd)
    except (OSError, ValueError):
        result = {"passed": False, "error": "Restore runner busy or unsafe installation."}
    print(json.dumps(result, sort_keys=True), file=sys.stdout if result["passed"] else sys.stderr)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
