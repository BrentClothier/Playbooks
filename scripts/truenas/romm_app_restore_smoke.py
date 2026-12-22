#!/usr/bin/env python3
"""Owner-only first-stage RomM application recovery smoke test.

Restore a recent logical archive into disposable MariaDB, then boot the exact
cached RomM image with a deliberately reduced recovery configuration. No
production mounts, ports, external network, OIDC or actual library restoration.
"""
import contextlib
import datetime as dt
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import uuid

ROOT = Path("/mnt/Backup/system")
BUNDLES = ROOT / "romm-config-recovery"
INSTALLED = ROOT / "database_restore_verify.py"
HELPERS = {"romm_recovery_diagnostic": "5ec715061fdc19a36cfac15837a5f53b12afedc9",
           "database_restore_verify": "2413c0fb4b42da63366cfe6924d9a023dfa32671"}
NAMES = {"compose-original.json", "compose-pinned.json", "runtime-images.json",
         "romm.env", "database.env"}
BUNDLE_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-[a-z0-9_]{8}")
CID = re.compile(r"[0-9a-f]{64}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
LABEL = "homelab.romm-app-recovery-test"
DOCKER = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
ENV = {"PATH": "/usr/bin:/bin", "HOME": "/root", "LC_ALL": "C"}
# Exact images observed in the successful owner capture and reviewed registry.
IMAGES = {
    "romm": ("rommapp/romm:latest@sha256:2a25d29b01e74189b6d64565a9a71ca4c5bd578a2acf45abdc13477599da7076",
             "sha256:6403190f8eceb0ad0e2b6f8f67db0cd257b366517a19e6a606d90ca6652acb51"),
    "romm-db": ("mariadb:13.0@sha256:54f493ea0d60b621a5bff84e5b20100f8b86b6efa6b79158e04756c5194a5e4d",
                "sha256:9606a92b7a4a4fb20c177fbb90fd08d7b60b8aa7a25c22107c6fafcc7d430c2f"),
}
APP_VOLUME_PATHS = {"/romm", "/romm/assets", "/romm/config", "/romm/library",
                    "/romm/resources", "/romm/sync", "/redis-data"}
MEMORY_BYTES = 1536 * 1024 * 1024
MAX_FILE = 1024 * 1024


def blob(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


def stable_private_file(path, limit=MAX_FILE, device=None):
    if path.resolve(strict=True) != path:
        raise ValueError("Noncanonical private file")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as inp:
        before = os.fstat(inp.fileno())
        identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or before.st_mode & 0o077
                or before.st_nlink != 1 or not 0 < before.st_size <= limit
                or (device is not None and before.st_dev != device)):
            raise ValueError("Unsafe private file")
        data = inp.read(limit + 1)
        if (len(data) != before.st_size or identity(os.fstat(inp.fileno())) != identity(before)
                or identity(path.lstat()) != identity(before)):
            raise ValueError("Private file changed")
        return data


def private_dir(path, device=None, private=True):
    s = path.lstat()
    if (path.resolve(strict=True) != path or not stat.S_ISDIR(s.st_mode)
            or s.st_uid != 0 or s.st_mode & (0o077 if private else 0o022)
            or (device is not None and s.st_dev != device)):
        raise ValueError("Unsafe directory")
    return s


def load_helpers():
    directory = Path(__file__).absolute().parent
    private_dir(directory)
    loaded = {}
    for name, expected in HELPERS.items():
        path = directory / (name + ".py")
        data = stable_private_file(path)
        if blob(data) != expected:
            raise ValueError("Helper revision mismatch")
        # Execute the exact verified bytes, not a subsequent mutable path read.
        spec = importlib.util.spec_from_loader(name, loader=None)
        module = importlib.util.module_from_spec(spec)
        module.__file__ = str(path)
        exec(compile(data, str(path), "exec"), module.__dict__)
        loaded[name] = module
    return loaded["romm_recovery_diagnostic"], loaded["database_restore_verify"]


def load_bundle(name, diag):
    if not BUNDLE_ID.fullmatch(name):
        raise ValueError("Invalid exact bundle identifier")
    root = private_dir(ROOT, private=False)
    diag.mounted_dataset(ROOT, diag.mount_rows())
    if not os.path.ismount(ROOT):
        raise ValueError("Independent backup mount missing")
    for p in ROOT.parents:
        private_dir(p, private=False)
    private_dir(BUNDLES, root.st_dev)
    directory = BUNDLES / name
    private_dir(directory, root.st_dev)
    if {p.name for p in directory.iterdir()} != NAMES | {"manifest.json"}:
        raise ValueError("Unexpected bundle members")
    manifest = json.loads(stable_private_file(directory / "manifest.json", device=root.st_dev))
    if (manifest.get("schema") != 1 or manifest.get("operation") != "romm-private-config-capture"
            or set(manifest.get("files", {})) != NAMES):
        raise ValueError("Invalid completion manifest")
    payload = {n: stable_private_file(directory / n, device=root.st_dev) for n in NAMES}
    for n, data in payload.items():
        if manifest["files"][n] != {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}:
            raise ValueError("Bundle integrity mismatch")
    original = json.loads(payload["compose-original.json"])
    pinned = json.loads(payload["compose-pinned.json"])
    identities = json.loads(payload["runtime-images.json"])
    if set(original["services"]) != set(IMAGES) or set(identities) != set(IMAGES):
        raise ValueError("Unexpected service inventory")
    expected = json.loads(payload["compose-original.json"])
    for service, (pin, image) in IMAGES.items():
        row = identities[service]
        if (row["retained_pin"] != pin or row["image_config_id"] != image
                or not CID.fullmatch(row["container_id"])):
            raise ValueError("Bundle image identity differs from reviewed pair")
        expected["services"][service]["image"] = pin
    if pinned != expected:
        raise ValueError("Pinned Compose differs beyond image refs")
    app = diag.expected_env("romm", original["services"]["romm"], payload["romm.env"])
    db = diag.expected_env("romm-db", original["services"]["romm-db"], payload["database.env"])
    # Use only the necessary saved credentials and signing key; never pass
    # provider tokens, URLs, custom executable settings or production Compose.
    if (app["DB_NAME"] != "romm" or db["MARIADB_DATABASE"] != "romm"
            or app["DB_USER"] != db["MARIADB_USER"]
            or app["DB_PASSWD"] != db["MARIADB_PASSWORD"]
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", app["DB_USER"])
            or app["DB_USER"].lower() == "root"):
        raise ValueError("Unexpected database credential relationship")
    app_env = {k: app[k] for k in ("DB_NAME", "DB_USER", "DB_PASSWD", "ROMM_AUTH_SECRET_KEY")}
    app_env.update(DB_HOST="127.0.0.1", DB_PORT="3306", ROMM_PORT="8080",
                   OIDC_ENABLED="false", OIDC_AUTOLOGIN="false",
                   ENABLE_RESCAN_ON_FILESYSTEM_CHANGE="false",
                   ENABLE_SYNC_FOLDER_WATCHER="false", ENABLE_SYNC_PUSH_PULL="false",
                   ENABLE_SCHEDULED_RESCAN="false", WEB_SERVER_CONCURRENCY="1",
                   SCAN_WORKERS="1")
    db_env = {k: db[k] for k in ("MARIADB_ROOT_PASSWORD", "MARIADB_DATABASE",
                                "MARIADB_USER", "MARIADB_PASSWORD")}
    return app_env, db_env


def docker(args, *, values=None, stdin=None, capture=False, timeout=60):
    # Values supplied to Docker by key only, not in argv; all output private.
    result = subprocess.run(DOCKER + args, env=dict(ENV, **(values or {})), stdin=stdin,
                            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, check=True, timeout=timeout)
    if not capture:
        return None
    if len(result.stdout) > 1024 * 1024:
        raise ValueError("Output limit")
    return result.stdout.decode("utf-8").strip()


def cached_image(service, diag):
    pin, ident = IMAGES[service]
    lookup = pin.split(":")[0] + "@" + pin.split("@")[1]
    info = json.loads(docker(["image", "inspect", lookup], capture=True))
    if not isinstance(info, list) or len(info) != 1:
        raise ValueError("Cached image unavailable")
    img = info[0]
    if (img.get("Id") != ident or img.get("Os") != "linux"
            or img.get("Architecture") != "amd64"
            or lookup not in {diag.canonical_ref(x) for x in img.get("RepoDigests") or []}):
        raise ValueError("Cached image identity mismatch")
    volumes = set((img.get("Config") or {}).get("Volumes") or {})
    if volumes - ({"/var/lib/mysql"} if service == "romm-db" else APP_VOLUME_PATHS):
        raise ValueError("Unexpected image-declared volume")
    return ident, volumes


def container_args(service, token, image, declared, db_cid=None):
    args = ["create", "--name", "homelab-romm-test-" + service + "-" + token,
            "--label", LABEL + "=" + token, "--pull=never",
            "--restart=no", "--no-healthcheck", "--security-opt=no-new-privileges",
            "--log-driver=none", "--memory=1536m", "--memory-swap=1536m",
            "--cpus=1", "--pids-limit=256", "--ipc=private",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m,mode=1777"]
    if service == "romm-db":
        paths = {"/var/lib/mysql": "1g", "/run/mysqld": "16m"}
        args += ["--network=none", "--read-only"]
        command = ["--bind-address=127.0.0.1", "--event-scheduler=OFF"]
    elif service == "romm" and isinstance(db_cid, str) and CID.fullmatch(db_cid):
        # The only shared namespace belongs to our network-none scratch DB.
        # The app's disposable writable image layer permits startup scripts.
        args += ["--network=container:" + db_cid]
        paths = {"/romm": "192m", "/redis-data": "128m"}
        # Explicit tmpfs covers every declared VOLUME (no anonymous disks).
        for path in declared - set(paths):
            paths[path] = "32m"
        command = []
    else:
        raise ValueError("Invalid scratch service")
    if declared - set(paths):
        raise ValueError("Uncovered image volume")
    for path, size in sorted(paths.items()):
        args += ["--tmpfs", path + ":rw,nosuid,nodev,size=" + size]
    return args, command, set(paths) | {"/tmp"}


def owned(cid, token):
    if not CID.fullmatch(cid):
        raise ValueError("Invalid scratch ID")
    info = json.loads(docker(["inspect", cid], capture=True))
    if (not isinstance(info, list) or len(info) != 1 or info[0].get("Id") != cid
            or info[0].get("Config", {}).get("Labels", {}).get(LABEL) != token):
        raise ValueError("Scratch ownership unavailable")
    return info[0]


def isolated(info, image, mode, paths):
    host = info["HostConfig"]
    if (info.get("Image") != image or host.get("NetworkMode") != mode
            or host.get("Privileged") or host.get("Binds") or host.get("PortBindings")
            or host.get("VolumesFrom") or host.get("Devices") or host.get("DeviceRequests")
            or host.get("PublishAllPorts") or host.get("CapAdd") or host.get("PidMode") == "host"
            or host.get("IpcMode") != "private" or host.get("Memory") != MEMORY_BYTES
            or not any(x in ("no-new-privileges", "no-new-privileges:true")
                       for x in host.get("SecurityOpt") or [])
            or host.get("PidsLimit") != 256 or host.get("NanoCpus") != 1000000000
            or host.get("MemorySwap") != MEMORY_BYTES
            or host.get("RestartPolicy", {}).get("Name") not in ("no", "")
            or host.get("LogConfig", {}).get("Type") != "none"
            or set(host.get("Tmpfs") or {}) != paths
            or any(m.get("Type") != "tmpfs" or m.get("Destination") not in paths
                   for m in info.get("Mounts", []))
            or (mode == "none" and not host.get("ReadonlyRootfs"))):
        raise ValueError("Scratch isolation verification failed")


@contextlib.contextmanager
def scratch(service, token, image, declared, values, db_cid=None):
    args, command, paths = container_args(service, token, image, declared, db_cid)
    for key in sorted(values):
        args += ["--env", key]
    cid = docker(args + [image] + command, values=values, capture=True)
    if not CID.fullmatch(cid):
        raise ValueError("Unexpected scratch container identity")
    mode = "none" if service == "romm-db" else "container:" + db_cid
    try:
        isolated(owned(cid, token), image, mode, paths)
        if service == "romm":
            # Revalidate DB identity and network before attaching.
            dbinfo = owned(db_cid, token)
            if dbinfo["HostConfig"].get("NetworkMode") != "none" or not dbinfo["State"]["Running"]:
                raise ValueError("Scratch network owner unavailable")
        docker(["start", cid])
        isolated(owned(cid, token), image, mode, paths)
        if docker(["exec", cid, "ls", "-1", "/sys/class/net"], capture=True, timeout=5) != "lo":
            raise ValueError("Unexpected scratch network interface")
        yield cid
    finally:
        owned(cid, token)
        docker(["rm", "-f", "-v", cid])


ROOT_SQL = ('export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"; '
            'exec mariadb -uroot --protocol=socket --batch --skip-column-names --raw "$@"')
USER_SQL = ('export MYSQL_PWD="$MARIADB_PASSWORD"; '
            'exec mariadb --user="$MARIADB_USER" --host=127.0.0.1 --protocol=tcp '
            '--database=romm --batch --skip-column-names --raw "$@"')


def sql(cid, statement, user=False):
    return docker(["exec", cid, "sh", "-c", USER_SQL if user else ROOT_SQL, "sh", "-e", statement],
                  capture=True, timeout=20)


def wait_db(cid):
    for _ in range(60):
        try:
            if (docker(["exec", cid, "cat", "/proc/1/comm"], capture=True, timeout=5) == "mariadbd"
                    and sql(cid, "SELECT 1") == "1"
                    and sql(cid, "SELECT 1", user=True) == "1"):
                return
        except subprocess.SubprocessError:
            pass
        time.sleep(2)
    raise ValueError("Scratch database readiness timeout")


def inventory(cid):
    names = sql(cid, "SELECT TABLE_NAME FROM information_schema.TABLES WHERE "
                "TABLE_SCHEMA='romm' AND TABLE_TYPE='BASE TABLE' ORDER BY TABLE_NAME").splitlines()
    if not 0 < len(names) <= 2000 or len(set(names)) != len(names):
        raise ValueError("Unexpected restored table inventory")
    total = 0
    deadline = time.monotonic() + 180
    for name in names:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) or time.monotonic() > deadline:
            raise ValueError("Table scan bound")
        count = sql(cid, "SELECT COUNT(*) FROM romm." + chr(96) + name + chr(96), user=True)
        if not count.isdecimal():
            raise ValueError("Unexpected table result")
        total += int(count)
    if total <= 0:
        raise ValueError("Restored database empty")
    return len(names), total


def wait_app(cid, token):
    for _ in range(60):
        if not owned(cid, token)["State"]["Running"]:
            raise ValueError("Scratch app exited")
        try:
            status = docker(["exec", cid, "curl", "--noproxy", "*", "--silent",
                             "--max-time", "5", "--output", "/dev/null", "--write-out",
                             "%{http_code} %{content_type}", "http://127.0.0.1:8080/api/heartbeat"],
                            capture=True, timeout=8)
            if status.split(";", 1)[0].strip().lower() == "200 application/json":
                return
        except subprocess.SubprocessError:
            pass
        time.sleep(3)
    raise ValueError("Scratch app heartbeat timeout")


@contextlib.contextmanager
def restore_lock():
    for p in (ROOT, *ROOT.parents):
        private_dir(p, private=False)
    if not os.path.ismount(ROOT):
        raise ValueError("Backup mount absent")
    fd = os.open(INSTALLED, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        s = os.fstat(fd)
        if (not stat.S_ISREG(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022
                or s.st_nlink != 1 or s.st_dev != ROOT.stat().st_dev
                or not 0 < s.st_size <= MAX_FILE):
            raise ValueError("Unsafe installed restore helper")
        with os.fdopen(os.dup(fd), "rb") as f:
            if blob(f.read(MAX_FILE + 1)) != HELPERS["database_restore_verify"]:
                raise ValueError("Installed restore helper revision mismatch")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if docker(["ps", "-aq", "--filter", "label=" + LABEL], capture=True):
            raise ValueError("Previous scratch test requires owner review")
        if docker(["ps", "-aq", "--filter", "label=homelab.logical-restore-test"], capture=True):
            raise ValueError("Existing isolated database test")
        yield
    finally:
        os.close(fd)


def memory_gate():
    available = next(int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()
                     if line.startswith("MemAvailable:"))
    if available < 4 * 1024 * 1024:
        raise ValueError("Host memory preflight failed")


def run(bundle, diag, verifier):
    result = {"operation": "romm-isolated-app-smoke-test", "passed": False,
              "database_restored": False, "application_heartbeat_verified": False,
              "full_application_restore_verified": False, "execution_ready": False,
              "library_assets_config_recovered": False, "oidc_tested": False,
              "saved_compose_deployed": False, "cleanup_verified": False}
    stage = "bundle"
    try:
        app_env, db_env = load_bundle(bundle, diag)
        stage = "cached_images"
        db_image, db_vols = cached_image("romm-db", diag)
        app_image, app_vols = cached_image("romm", diag)
        stage = "restore_lock"
        with restore_lock():
            stage = "memory_preflight"
            memory_gate()
            stage = "archive"
            token = uuid.uuid4().hex
            with verifier.archive("romm") as (inp, stamp, size):
                before = verifier.digest(inp)
                stage = "scratch_database"
                with scratch("romm-db", token, db_image, db_vols, db_env) as db:
                    stage = "database_readiness"
                    wait_db(db)
                    stage = "database_import"
                    docker(["exec", "-i", db, "sh", "-c", ROOT_SQL, "sh", "--binary-mode"],
                           stdin=inp, timeout=900)
                    stage = "database_inventory"
                    tables, rows = inventory(db)
                    result.update(database_restored=True, archive_utc=stamp.isoformat(),
                                  archive_bytes=size, tables_read=tables, rows_counted=rows)
                    stage = "scratch_application"
                    with scratch("romm", token, app_image, app_vols, app_env, db) as app:
                        stage = "application_heartbeat"
                        wait_app(app, token)
                        if sql(db, "SELECT 1", user=True) != "1":
                            raise ValueError("Scratch DB login failed after startup")
                        result["application_heartbeat_verified"] = True
                        stage = "application_cleanup"
                    stage = "database_cleanup"
                stage = "archive_recheck"
                if verifier.digest(inp) != before:
                    raise ValueError("Archive changed during test")
            stage = "cleanup_verification"
            if docker(["ps", "-aq", "--filter", "label=" + LABEL], capture=True):
                raise ValueError("Scratch cleanup incomplete")
            result.update(passed=True, cleanup_verified=True, archive_stable_during_test=True)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, StopIteration,
            OverflowError, subprocess.SubprocessError):
        result["failed_stage"] = stage
        # A blocked or failed test is not an application corruption finding.
    result["coverage"] = ("Exact cached images, verified saved private configuration, recent logical dump, "
        "saved DB credentials and signing key, loopback-only application heartbeat. Empty scratch library, "
        "assets, config, resources and Redis; OIDC/external providers disabled or omitted. "
        "No original Compose deployment, login, game/save recovery or offsite proof. "
        "Disposable app writable layer has no disk quota; duration and tmpfs are bounded. "
        "No production write or update authority.")
    return result


def main():
    os.umask(0o077)
    if os.geteuid() != 0 or len(sys.argv) != 3 or sys.argv[1] != "smoke-test" or not BUNDLE_ID.fullmatch(sys.argv[2]):
        print(json.dumps({"passed": False, "error": "Explicit root smoke-test invocation required"}))
        return 2
    try:
        diag, verifier = load_helpers()
        result = run(sys.argv[2], diag, verifier)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        result = {"passed": False, "failed_stage": "verified_helpers", "execution_ready": False}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
