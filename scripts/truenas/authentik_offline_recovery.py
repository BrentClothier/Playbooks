#!/usr/bin/env python3
"""Fixed-purpose offline Authentik recovery, executed locally by the owner.

No remote shell, Portainer writes, source container starts, or secret output.
Capture on the old management VM; verify on the independent NAS backup dataset.
The owner must prohibit concurrent stack starts during the capture.
"""
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile
import tempfile

SOURCE = Path("/root/homelab-authentik-recovery")
BACKUP = Path("/mnt/Backup/system")
DEST = BACKUP / "authentik-recovery"
DOCKER = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
ROLES = ("authentik_postgres", "authentik_redis")
FILES = ("postgres.tar", "redis.tar", "runtime.json")
STAMP = re.compile(r"authentik-[0-9]{8}T[0-9]{12}Z")
DIGEST = re.compile(r"(?:postgres|docker.io/library/postgres)@sha256:[0-9a-f]{64}")


def command(args, **kwargs):
    return subprocess.run(args, check=True, stderr=subprocess.DEVNULL,
                          env=ENV, timeout=1800, **kwargs)


def docker_json(args):
    return json.loads(command(DOCKER + args, stdout=subprocess.PIPE).stdout)


def private(path, directory=True):
    if path.resolve() != path:
        raise ValueError("Noncanonical path")
    for parent in path.parents:
        s = parent.lstat()
        if not stat.S_ISDIR(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022:
            raise ValueError("Unsafe ancestor")
    s = path.lstat()
    if (not (stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode))
            or s.st_uid != 0 or s.st_mode & 0o077
            or (not directory and s.st_nlink != 1)):
        raise ValueError("Unsafe private object")


def configuration(path):
    private(path, False)
    if path.stat().st_size > 65536:
        raise ValueError("Oversized configuration")
    data = json.loads(path.read_text())
    required = ("PG_DB", "PG_USER", "PG_PASSWORD", "AUTHENTIK_SECRET_KEY",
                "AUTHENTIK_VERSION", "POSTGRES_IMAGE")
    if not isinstance(data, dict) or any(
            not isinstance(data.get(k), str) or not data[k] for k in required):
        raise ValueError("Incomplete configuration")
    if not re.fullmatch(r"20[0-9]{2}\.[0-9]{1,2}\.[0-9]{1,3}", data["AUTHENTIK_VERSION"]):
        raise ValueError("Unknown release")
    if not DIGEST.fullmatch(data["POSTGRES_IMAGE"]):
        raise ValueError("PostgreSQL image must be pinned")
    for k in ("PG_DB", "PG_USER"):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", data[k]):
            raise ValueError("Unsupported identifier")
    return data


def quiesced_agent_parent(c, m, root):
    # Permit only the observed management agent's parent mount, and only
    # while explicitly stopped. Owner must prevent concurrent starts.
    state = c.get("State") or {}
    config = c.get("Config") or {}
    return (c.get("Name") == "/portainer_agent"
            and config.get("Image") == "portainer/agent:2.45.1"
            and state.get("Status") == "exited"
            and state.get("Running") is False
            and state.get("Restarting") is False
            and state.get("Pid") == 0
            and m.get("Type") == "bind"
            and m.get("Source") == str(root / "volumes")
            and m.get("Destination") == "/var/lib/docker/volumes"
            and not m.get("Name"))


def inventory():
    root = Path(docker_json(["info", "--format", "{{json .DockerRootDir}}"]))
    if root.resolve() != root or not root.is_absolute():
        raise ValueError("Unexpected Docker root")
    paths = {}
    names = ["authentik_" + role for role in ROLES]
    volumes = docker_json(["volume", "inspect", *names])
    if not isinstance(volumes, list) or len(volumes) != len(names):
        raise ValueError("Unexpected volume inventory")
    for role, name in zip(ROLES, names):
        found = [v for v in volumes if v.get("Name") == name]
        if len(found) != 1:
            raise ValueError("Missing volume")
        v = found[0]
        labels = v.get("Labels") or {}
        path = root / "volumes" / name / "_data"
        if (labels.get("com.docker.compose.project") != "authentik"
                or labels.get("com.docker.compose.volume") != role
                or v.get("Driver") != "local" or v.get("Options")
                or v.get("Mountpoint") != str(path)
                or not path.is_dir() or path.resolve() != path):
            raise ValueError("Unexpected volume ownership or path")
        paths[role] = path
    # Any container reference blocks capture, even if it is stopped: this
    # deliberately requires the old Compose stack to have been taken down.
    # Only the exact quiesced Portainer agent parent bind is excepted.
    ids = command(DOCKER + ["ps", "-aq", "--no-trunc"],
                  stdout=subprocess.PIPE, text=True).stdout.splitlines()
    if ids:
        if any(not re.fullmatch(r"[a-f0-9]{64}", i) for i in ids):
            raise ValueError("Unexpected container identifier")
        for c in docker_json(["inspect", *ids]):
            mounts = c.get("Mounts")
            if not isinstance(mounts, list):
                raise ValueError("Unknown mount inventory")
            for m in mounts:
                if quiesced_agent_parent(c, m, root):
                    continue
                source = m.get("Source")
                if m.get("Name") in names or (isinstance(source, str) and any(
                        Path(source) == p or p in Path(source).parents
                        or Path(source) in p.parents for p in paths.values())):
                    raise ValueError("Source volume has a container reference")
    pg = paths[ROLES[0]]
    if (pg / "PG_VERSION").is_symlink() or (pg / "PG_VERSION").read_text().strip() != "16":
        raise ValueError("Unexpected database major")
    if (pg / "postmaster.pid").exists():
        raise ValueError("Database shutdown state requires owner review")
    return paths


def check_tree(path):
    dev = path.stat().st_dev
    for base, dirs, files in os.walk(path, followlinks=False):
        for name in dirs + files:
            p = Path(base) / name
            s = p.lstat()
            if (s.st_dev != dev or os.path.ismount(p)
                    or not (stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode))
                    or (stat.S_ISREG(s.st_mode) and s.st_nlink != 1)):
                raise ValueError("External mount, link or special file")


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check_tar(path, postgres=False):
    seen = set()
    version = False
    with tarfile.open(path, "r:") as tar:
        for m in tar:
            name = m.name
            parts = Path(name).parts
            if (name.startswith("/") or ".." in parts or name in seen
                    or not (m.isdir() or m.isfile())):
                raise ValueError("Unsafe archive member")
            seen.add(name)
            if postgres and name in ("./PG_VERSION", "PG_VERSION"):
                if not m.isfile() or m.size > 8:
                    raise ValueError("Invalid PG_VERSION")
                version = tar.extractfile(m).read().strip() == b"16"
    if not seen or (postgres and not version):
        raise ValueError("Incomplete archive")


def verify_bundle(path):
    private(path)
    if not STAMP.fullmatch(path.name):
        raise ValueError("Unexpected bundle name")
    manifest_path = path / "manifest.json"
    private(manifest_path, False)
    if manifest_path.stat().st_size > 16384:
        raise ValueError("Oversized manifest")
    manifest = json.loads(manifest_path.read_text())
    if (not isinstance(manifest, dict) or set(manifest) != {"format", "files"}
            or manifest["format"] != 1 or set(manifest["files"]) != set(FILES)
            or set(p.name for p in path.iterdir()) != set(FILES) | {"manifest.json"}):
        raise ValueError("Unexpected bundle contents")
    total = 0
    for name in FILES:
        p = path / name
        private(p, False)
        size = p.stat().st_size
        if size <= 0 or manifest["files"][name] != {"bytes": size, "sha256": sha(p)}:
            raise ValueError("Checksum mismatch")
        total += size
    configuration(path / "runtime.json")
    check_tar(path / "postgres.tar", postgres=True)
    check_tar(path / "redis.tar")
    return {"passed": True, "bytes": total, "checksum_verified": True,
            "archive_structure_verified": True, "restore_tested": False}


def capture():
    private(SOURCE)
    config = configuration(SOURCE / "runtime.json")
    image = docker_json(["image", "inspect", config["POSTGRES_IMAGE"]])
    if len(image) != 1 or config["POSTGRES_IMAGE"] not in (image[0].get("RepoDigests") or []):
        raise ValueError("Pinned source image not cached")
    paths = inventory()
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("authentik-%Y%m%dT%H%M%S%fZ")
    # Keep a private staging directory on the source host. Never claim it is
    # an independent backup until a separate NAS copy is verified.
    with tempfile.TemporaryDirectory(prefix=".partial-", dir=SOURCE) as temp:
        stage = Path(temp) / stamp
        stage.mkdir(mode=0o700)
        for role, filename in zip(ROLES, FILES[:2]):
            path = paths[role]
            check_tree(path)
            with (stage / filename).open("xb") as out:
                command(["/usr/bin/tar", "--create", "--file=-", "--numeric-owner",
                         "--one-file-system", "--acls", "--xattrs",
                         "--directory=" + str(path), "."], stdout=out)
                out.flush()
                os.fsync(out.fileno())
        if inventory() != paths:
            raise ValueError("Source inventory changed")
        with (stage / "runtime.json").open("xb") as out:
            out.write((SOURCE / "runtime.json").read_bytes())
            out.flush()
            os.fsync(out.fileno())
        manifest = {"format": 1, "files": {name: {
            "bytes": (stage / name).stat().st_size, "sha256": sha(stage / name)}
            for name in FILES}}
        with (stage / "manifest.json").open("x") as out:
            json.dump(manifest, out)
            out.flush()
            os.fsync(out.fileno())
        result = verify_bundle(stage)
        final = SOURCE / stamp
        if final.exists():
            raise ValueError("Bundle collision")
        os.rename(stage, final)
        fd = os.open(SOURCE, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return dict(result, bundle=stamp, independent_copy_verified=False)


def verify_backup(bundle):
    if not STAMP.fullmatch(bundle) or not os.path.ismount(BACKUP):
        raise ValueError("Expected independent backup mount and exact bundle")
    private(DEST)
    path = DEST / bundle
    if path.stat().st_dev != BACKUP.stat().st_dev:
        raise ValueError("Unexpected nested mount")
    return dict(verify_bundle(path), bundle=bundle,
                independent_copy_verified=True)


def main():
    os.umask(0o077)
    try:
        if os.geteuid() != 0:
            raise ValueError("Owner root execution required")
        if sys.argv[1:] == ["capture"]:
            result = capture()
        elif len(sys.argv) == 3 and sys.argv[1] == "verify-backup":
            result = verify_backup(sys.argv[2])
        else:
            return 2
    except Exception:
        # Never leak raw subprocess errors, paths or private configuration.
        result = {"passed": False, "error": "Recovery preflight or validation failed."}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
