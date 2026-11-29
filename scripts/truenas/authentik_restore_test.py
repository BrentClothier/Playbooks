#!/usr/bin/env python3
"""Owner-run isolated PostgreSQL restore from a verified Authentik bundle.

No original database mounts, network access, production changes or secret output.
Run from a reviewed root-owned installation beside authentik_offline_recovery.py.
"""
import contextlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid

import authentik_offline_recovery as recovery

SCRATCH = Path("/mnt/USB_Storage_Space/appdata/authentik-recovery")
OUT = recovery.BACKUP / "authentik-logical"
DOCKER = recovery.DOCKER
DATA = "/var/lib/postgresql/data"
CID = re.compile(r"[a-f0-9]{64}")
LABEL = "homelab.authentik.isolated-restore"


def docker(args, **kwargs):
    return recovery.command(DOCKER + args, **kwargs)


def output(args):
    return docker(args, stdout=subprocess.PIPE).stdout.decode().strip()


def mount(path):
    if path.resolve() != path or not os.path.ismount(path):
        raise ValueError("Expected canonical dataset mount")


def checked_image(image):
    if not recovery.DIGEST.fullmatch(image):
        raise ValueError("Unpinned PostgreSQL image")
    info = recovery.docker_json(["image", "inspect", image])
    if len(info) != 1 or image not in (info[0].get("RepoDigests") or []):
        raise ValueError("Matching image must already be cached")
    # Determine numeric account from the exact image, without source mounts.
    ids = output(["run", "--rm", "--pull=never", "--network=none",
                  "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                  "--user=postgres", "--entrypoint=id", image, "-u"])
    gids = output(["run", "--rm", "--pull=never", "--network=none",
                   "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                   "--user=postgres", "--entrypoint=id", image, "-g"])
    if not ids.isdecimal() or not gids.isdecimal() or int(ids) == 0 or int(gids) == 0:
        raise ValueError("Unexpected PostgreSQL identity")
    return int(ids), int(gids)


def container_args(image, data, hba, name, command):
    # Only new scratch directories are mounted. No ports or Docker socket.
    return ["create", "--name", name, "--label", LABEL + "=true",
            "--pull=never", "--network=none", "--read-only",
            "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--user=postgres", "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m",
            "--mount", f"type=bind,src={data},dst={DATA}",
            "--mount", f"type=bind,src={hba},dst=/recovery-hba.conf,readonly",
            "--entrypoint", command[0], image, *command[1:]]


@contextlib.contextmanager
def container(image, data, hba, command):
    name = "authentik-recovery-" + uuid.uuid4().hex
    cid = output(container_args(image, data, hba, name, command))
    if not CID.fullmatch(cid):
        raise ValueError("Unexpected container ID")
    try:
        yield cid
    finally:
        # Only remove the exact newly created container, never by project/name.
        info = recovery.docker_json(["inspect", cid])
        if (len(info) != 1 or info[0].get("Id") != cid
                or info[0].get("Config", {}).get("Labels", {}).get(LABEL) != "true"):
            raise ValueError("Scratch container identity changed")
        if info[0].get("State", {}).get("Running"):
            docker(["stop", "--time=30", cid], stdout=subprocess.DEVNULL)
        docker(["rm", "-v", cid], stdout=subprocess.DEVNULL)


def server_args():
    return ["postgres", "-D", DATA, "-c", "listen_addresses=",
            "-c", "unix_socket_directories=/tmp",
            "-c", "hba_file=/recovery-hba.conf", "-c", "ssl=off",
            "-c", "shared_preload_libraries=", "-c", "archive_mode=off"]


def psql(cid, user, db, sql):
    return output(["exec", cid, "psql", "-X", "-w", "-h", "/tmp",
                   "-U", user, "-d", db, "-At", "-v", "ON_ERROR_STOP=1",
                   "-c", sql])


def ready(cid, user, db):
    for _ in range(60):
        try:
            if psql(cid, user, db, "SELECT 1") == "1":
                return
        except subprocess.CalledProcessError:
            pass
        time.sleep(2)
    raise ValueError("Isolated database did not become ready")


def inventory(cid, user, db):
    # Compare public table names and exact row counts privately. No row data
    # or table names leave the helper. Extension objects/grants are not tested.
    names = psql(cid, user, db,
                 "SELECT quote_ident(tablename) FROM pg_tables "
                 "WHERE schemaname='public' ORDER BY tablename")
    tables = names.splitlines()
    if not tables or len(tables) > 2000:
        raise ValueError("Unexpected database table count")
    counts = {}
    for name in tables:
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", name):
            raise ValueError("Unsupported table identifier")
        value = psql(cid, user, db, "SELECT count(*) FROM public." + name)
        if not value.isdecimal():
            raise ValueError("Unexpected row count")
        counts[name] = int(value)
    return counts


def prepare_data(path, uid, gid):
    path.mkdir(mode=0o700)
    os.chown(path, uid, gid)


def restore(bundle):
    recovery.verify_backup(bundle)
    source = recovery.DEST / bundle
    config = recovery.configuration(source / "runtime.json")
    image, user, db = (config[k] for k in ("POSTGRES_IMAGE", "PG_USER", "PG_DB"))
    mount(SCRATCH)
    mount(recovery.BACKUP)
    recovery.private(SCRATCH)
    recovery.private(OUT)
    backup_dev = recovery.BACKUP.stat().st_dev
    if OUT.stat().st_dev != backup_dev or SCRATCH.stat().st_dev == backup_dev:
        raise ValueError("Scratch and independent backup must be separate")
    uid, gid = checked_image(image)
    with tempfile.TemporaryDirectory(prefix="restore-", dir=SCRATCH) as temp:
        work = Path(temp)
        old, fresh = work / "physical", work / "logical"
        hba = work / "pg_hba.conf"
        hba.write_text("local all all trust\n")
        hba.chmod(0o444)  # no secrets; only mounted inside isolated containers
        prepare_data(old, uid, gid)
        prepare_data(fresh, uid, gid)
        recovery.check_tar(source / "postgres.tar", postgres=True)
        recovery.command(["/usr/bin/tar", "--extract", "--numeric-owner",
                          "--acls", "--xattrs", "--file", str(source / "postgres.tar"),
                          "--directory", str(old)], stdout=subprocess.DEVNULL)
        recovery.check_tree(old)
        if old.stat().st_uid != uid or old.stat().st_gid != gid:
            raise ValueError("Source ownership does not match image")
        if (old / "postmaster.pid").exists():
            raise ValueError("Unexpected source PID file")
        dump = work / "authentik.dump"
        with container(image, old, hba, server_args()) as cid:
            docker(["start", cid], stdout=subprocess.DEVNULL)
            ready(cid, user, db)
            before = inventory(cid, user, db)
            with dump.open("xb") as out:
                docker(["exec", cid, "pg_dump", "-w", "-h", "/tmp",
                        "-U", user, "-d", db, "-Fc"], stdout=out)
                out.flush()
                os.fsync(out.fileno())
            if not dump.stat().st_size:
                raise ValueError("Empty logical dump")
        # initdb needs no password in this networkless disposable test;
        # server startup always overrides HBA with socket-only local trust.
        with container(image, fresh, hba,
                       ["initdb", "-D", DATA, "-U", user,
                        "--auth-local=trust", "--auth-host=trust"]) as cid:
            docker(["start", "-a", cid], stdout=subprocess.DEVNULL)
            if output(["inspect", "--format={{.State.ExitCode}}", cid]) != "0":
                raise ValueError("Fresh database initialization failed")
        with container(image, fresh, hba, server_args()) as cid:
            docker(["start", cid], stdout=subprocess.DEVNULL)
            ready(cid, user, "postgres")
            if db != "postgres":
                docker(["exec", cid, "createdb", "-w", "-h", "/tmp", "-U", user, db],
                       stdout=subprocess.DEVNULL)
            with dump.open("rb") as inp:
                docker(["exec", "-i", cid, "pg_restore", "-w", "-h", "/tmp",
                        "-U", user, "-d", db, "--exit-on-error", "--single-transaction",
                        "--no-owner", "--no-acl"], stdin=inp, stdout=subprocess.DEVNULL)
            after = inventory(cid, user, db)
            if before != after:
                raise ValueError("Restored table/row inventory mismatch")
        # Publish only a tested dump, never modify original archive or overwrite.
        mount(recovery.BACKUP)
        recovery.private(OUT)
        if OUT.stat().st_dev != backup_dev:
            raise ValueError("Backup mount changed")
        final = OUT / (bundle + ".dump")
        with tempfile.NamedTemporaryFile(dir=OUT, prefix=".partial-", delete=False) as out:
            tmp = Path(out.name)
            try:
                with dump.open("rb") as inp:
                    import shutil
                    shutil.copyfileobj(inp, out)
                out.flush()
                os.fsync(out.fileno())
                if recovery.sha(tmp) != recovery.sha(dump):
                    raise ValueError("Logical archive checksum mismatch")
                os.link(tmp, final)
                fd = os.open(OUT, os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            finally:
                tmp.unlink(missing_ok=True)
        return {"passed": True, "restore_tested": True,
                "tables": len(before), "rows": sum(before.values()),
                "bytes": dump.stat().st_size, "bundle": bundle,
                "application_tested": False, "grants_tested": False}


def main():
    os.umask(0o077)
    if len(sys.argv) != 3 or sys.argv[1] != "restore-test":
        return 2
    try:
        if os.geteuid() != 0 or not recovery.STAMP.fullmatch(sys.argv[2]):
            raise ValueError("Invalid owner invocation")
        result = restore(sys.argv[2])
    except Exception:
        result = {"passed": False, "error": "Isolated recovery or validation failed."}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
