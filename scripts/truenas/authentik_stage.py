#!/usr/bin/env python3
"""Owner-run, one-time staging of a verified Authentik recovery bundle."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import authentik_offline_recovery as recovery

ROOT = Path("/mnt/USB_Storage_Space/appdata/authentik")
PG = "postgres@sha256:933463a6c8eba2b9f5cd414138738cd8d5519cd2c471214c222652f547a66a32"
APP = "ghcr.io/goauthentik/server@sha256:377ee38726785f98aafc3665202ad198a366fa979b0f61c0660a9c05e3a9b1b3"
LEGACY = Path("/mnt/USB_Storage_Space/subvol-105-disk-1/data/apps/auth/authentik")


def mounted_empty(path, parent=False):
    s = path.lstat()
    if (path.resolve() != path or not os.path.ismount(path)
            or not stat.S_ISDIR(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022):
        raise ValueError("Unsafe destination")
    expected = {"database", "media", "templates"} if parent else set()
    if {p.name for p in path.iterdir()} != expected:
        raise ValueError("Destination not empty")


def envfile(path, values):
    if any(not v or any(c in v for c in ("\n", "\r", "\x00")) for v in values.values()):
        raise ValueError("Unsupported raw environment value")
    with path.open("x") as f:
        for k, v in values.items():
            f.write(k + "=" + v + "\n")
        f.flush()
        os.fsync(f.fileno())


def stage(bundle):
    if os.geteuid() != 0 or not recovery.STAMP.fullmatch(bundle):
        raise ValueError("Owner invocation required")
    recovery.verify_backup(bundle)
    source = recovery.DEST / bundle
    config = recovery.configuration(source / "runtime.json")
    if config["AUTHENTIK_VERSION"] != "2026.5.3" or config["POSTGRES_IMAGE"].removeprefix("docker.io/library/") != PG:
        raise ValueError("Unexpected recovered version")
    dump = recovery.BACKUP / "authentik-logical" / (bundle + ".dump")
    recovery.private(dump, False)
    if dump.stat().st_size <= 0:
        raise ValueError("Expected tested dump missing")
    mounted_empty(ROOT, True)
    for child in ("database", "media", "templates"):
        mounted_empty(ROOT / child)
    for old in (LEGACY / "data/media", LEGACY / "config/custom-templates"):
        if old.resolve() != old or not old.is_dir() or any(old.iterdir()):
            raise ValueError("Legacy files need separate preservation")
    ids = recovery.command(recovery.DOCKER + ["ps", "-aq"], stdout=subprocess.PIPE, text=True).stdout.splitlines()
    if ids:
        for container in recovery.docker_json(["inspect", *ids]):
            for m in container.get("Mounts", []):
                p = Path(m["Source"]) if m.get("Source") else None
                if p and (p == ROOT or ROOT in p.parents or p in ROOT.parents):
                    raise ValueError("Destination has container reference")
    for image in (PG, APP):
        info = recovery.docker_json(["image", "inspect", image])
        if len(info) != 1 or image not in info[0].get("RepoDigests", []):
            raise ValueError("Pinned image missing")
    values = {
        "AUTHENTIK_POSTGRESQL__NAME": config["PG_DB"],
        "AUTHENTIK_POSTGRESQL__USER": config["PG_USER"],
        "AUTHENTIK_POSTGRESQL__PASSWORD": config["PG_PASSWORD"],
        "AUTHENTIK_SECRET_KEY": config["AUTHENTIK_SECRET_KEY"],
    }
    pg_values = {"POSTGRES_DB": config["PG_DB"], "POSTGRES_USER": config["PG_USER"],
                 "POSTGRES_PASSWORD": config["PG_PASSWORD"]}
    if any(any(c in v for c in ("\n", "\r", "\x00")) for v in (*values.values(), *pg_values.values())):
        raise ValueError("Unsupported environment value")
    private = ROOT / "private"
    private.mkdir(mode=0o700)
    envfile(private / "authentik.env", values)
    envfile(private / "database.env", pg_values)
    recovery.check_tar(source / "postgres.tar", postgres=True)
    recovery.command(["/usr/bin/tar", "--extract", "--numeric-owner", "--acls", "--xattrs",
                      "--file", str(source / "postgres.tar"), "--directory", str(ROOT / "database")],
                     stdout=subprocess.DEVNULL)
    recovery.check_tree(ROOT / "database")
    for child in ("media", "templates"):
        os.chown(ROOT / child, 1000, 1000)
        os.chmod(ROOT / child, 0o750)
    (ROOT / "media/media").mkdir(mode=0o750)
    os.chown(ROOT / "media/media", 1000, 1000)
    with (private / "stage.json").open("x") as out:
        json.dump({"bundle": bundle, "physical_sha256": recovery.sha(source / "postgres.tar"),
                   "logical_sha256": recovery.sha(dump)}, out)
        out.flush()
        os.fsync(out.fileno())
    print(json.dumps({"passed": True, "staged": True, "application_tested": False}))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        if len(sys.argv) != 2:
            raise ValueError("Expected bundle name")
        stage(sys.argv[1])
    except Exception:
        print(json.dumps({"passed": False, "error": "Staging failed; inspect privately before retry; do not overwrite."}))
        sys.exit(1)
