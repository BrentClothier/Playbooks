#!/usr/bin/env python3
"""Root-owned fixed-operation helper, installed by the TrueNAS owner.

No caller-supplied command, image, network, host path or collection parameters.
The only argument is a fixed private policy path in the exact sudo grant.
"""
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

DOCKER = "/usr/bin/docker"
PROJECT = "ix-humboldt"
JOB = "humboldt-native-legistar"
DB_PATH = "/mnt/NVMe/appdata/humboldt/database"
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": "/root"}
TIMEOUT = 1800


def require(condition):
    if not condition:
        raise ValueError("preflight failed")


def policy(path):
    require(path.is_absolute() and path.resolve(strict=True) == path)
    for parent in path.parents:
        s = parent.stat()
        require(s.st_uid == 0 and stat.S_ISDIR(s.st_mode) and not s.st_mode & 0o022)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "r", encoding="utf-8") as f:
        s = os.fstat(f.fileno())
        require(s.st_uid == 0 and stat.S_ISREG(s.st_mode) and not s.st_mode & 0o077
                and s.st_size <= 4096)
        p = json.load(f)
    require(isinstance(p, dict) and set(p) == {"db_image", "app_image", "ingest_password"})
    for key, component in (("db_image", "db"), ("app_image", "app")):
        require(isinstance(p[key], str) and re.fullmatch(
            rf"ghcr\.io/brentclothier/humboldt-native-{component}@sha256:[0-9a-f]{{64}}", p[key]))
    require(isinstance(p["ingest_password"], str) and re.fullmatch(r"[0-9a-f]{64}", p["ingest_password"]))
    return p


def docker(args, *, env=None, timeout=30):
    return subprocess.run(
        [DOCKER, "--host", "unix:///var/run/docker.sock", *args],
        env=ENV if env is None else env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout,
        check=True,
    ).stdout


def inspect(kind, ref):
    rows = json.loads(docker([kind, "inspect", ref]))
    require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict))
    return rows[0]


def service(name, image):
    ids = docker(["ps", "-aq", "--filter", "label=com.docker.compose.project=" + PROJECT,
                  "--filter", "label=com.docker.compose.service=" + name]).decode().splitlines()
    require(len(ids) == 1 and re.fullmatch(r"[0-9a-f]{12,64}", ids[0]))
    row = inspect("container", ids[0])
    state = row["State"]
    require(state["Running"] is True and state["Health"]["Status"] == "healthy")
    require(row["Image"] == inspect("image", image)["Id"])
    require(not row["HostConfig"]["Privileged"])
    return row


def verified_network(p):
    db = service("db", p["db_image"])
    api = service("api", p["app_image"])
    require(not db["HostConfig"].get("PortBindings"))
    ports = api["HostConfig"]["PortBindings"]
    require(ports == {"8780/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8780"}]})
    mounts = [m for m in db["Mounts"] if m["Destination"] == "/var/lib/postgresql/data"]
    require(len(mounts) == 1 and mounts[0]["Type"] == "bind"
            and mounts[0]["Source"] == DB_PATH and mounts[0]["RW"] is True)
    db_networks = db["NetworkSettings"]["Networks"]
    api_networks = api["NetworkSettings"]["Networks"]
    require(len(db_networks) == 1 and set(db_networks) == set(api_networks))
    db_net = next(iter(db_networks.values()))
    api_net = next(iter(api_networks.values()))
    net_id = db_net["NetworkID"]
    require(re.fullmatch(r"[0-9a-f]{64}", net_id) and net_id == api_net["NetworkID"])
    require("db" in (db_net.get("Aliases") or []))
    net = inspect("network", net_id)
    require(net["Driver"] == "bridge" and net["Scope"] == "local"
            and not net["Internal"])
    require(net["Labels"]["com.docker.compose.project"] == PROJECT
            and net["Labels"]["com.docker.compose.network"] == "backend")
    require(set(net["Containers"]) == {db["Id"], api["Id"]})
    return net_id


def execute(p):
    # An interrupted Docker client may leave a job running. Do not retry or
    # delete it automatically; a fixed name and membership check fail closed.
    require(not docker(["ps", "-a", "--filter", "name=^/" + JOB + "$",
                        "--format", "{{.Names}}"]).strip())
    net = verified_network(p)
    env = {**ENV, "DATABASE_HOST": "db", "DATABASE_PORT": "5432",
           "DATABASE_NAME": "humboldt", "DATABASE_USER": "humboldt_ingest",
           "DATABASE_PASSWORD": p["ingest_password"]}
    command = ["run", "--rm", "--pull=never", "--name", JOB,
               "--label", "org.humboldt.fixed-job=legistar", "--network", net,
               "--read-only", "--tmpfs", "/tmp:rw,nosuid,nodev,size=64m",
               "--user", "65534:65534", "--cap-drop=ALL",
               "--security-opt", "no-new-privileges:true",
               "--memory", "1g", "--cpus", "2", "--pids-limit", "128",
               "--log-driver", "none"]
    for key in ("DATABASE_HOST", "DATABASE_PORT", "DATABASE_NAME", "DATABASE_USER", "DATABASE_PASSWORD"):
        command.extend(["--env", key])
    command.extend(["--entrypoint", "python", p["app_image"], "-m", "humboldt_etl.native_job"])
    out = docker(command, env=env, timeout=TIMEOUT)
    require(len(out) <= 4096)
    data = json.loads(out)
    require(isinstance(data, dict) and set(data) == {"outcome", "meetings_seen", "meetings_written"}
            and data["outcome"] == "completed")
    for key in ("meetings_seen", "meetings_written"):
        require(type(data[key]) is int and data[key] > 0)
    require(data["meetings_seen"] == data["meetings_written"])
    return data


def main():
    result = {"outcome": "blocked"}
    try:
        require(os.geteuid() == 0 and len(sys.argv) == 2)
        path = Path(sys.argv[1])
        p = policy(path)
        fd = os.open(path.parent / "legistar.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+") as f:
            s = os.fstat(f.fileno())
            require(s.st_uid == 0 and stat.S_ISREG(s.st_mode) and not s.st_mode & 0o077)
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # Once execution is attempted, an error is not evidence of no writes.
            result = {"outcome": "unverified"}
            result = execute(p)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        pass
    print(json.dumps(result, sort_keys=True))
    return 0 if result["outcome"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
