#!/usr/bin/env python3
"""Owner-installed independent, read-only administrative MCP host preflight.

No caller inputs, writes, credentials, shell interpolation or deployment.
Local root execution only; stdout is a fixed boolean projection.
"""
import datetime as dt
import json
import os
import re
import subprocess
import sys

APP = "homelab-mcp"
PROJECT = "ix-homelab-mcp"
SOURCE = "NVMe/appdata/homelab-mcp"
REPLICA = "Backup/NVMe-appdata/homelab-mcp"
SERVICES = {"homelab-mcp", "openai-tunnel-client"}
IMAGE = re.compile(r"ghcr\.io/brentclothier/homelab-mcp@sha256:[0-9a-f]{64}")
TUNNEL = "ghcr.io/openai/tunnel-client@sha256:41d7c85dab37797a3eaa17c41b94a7206dd0bc186fd361034c9ec3863596ff6c"
HEX = re.compile(r"[0-9a-f]{64}")
SNAP = re.compile(r"auto-[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
MID = "/usr/bin/midclt"
DOCKER = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
CHECKS = ("saved_layout", "runtime_matches", "current_image_cached",
          "recovery_pools", "replication_policy", "replica_identities",
          "stable_observation")


def require(value):
    if not value:
        raise ValueError("Preflight evidence unavailable")


def read_json(argv):
    result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, env=ENV, timeout=10, check=False)
    require(result.returncode == 0 and 0 < len(result.stdout) <= 2 * 1024 * 1024)
    return json.loads(result.stdout)


def one(rows, key, value):
    require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict)
            and rows[0].get(key) == value)
    return rows[0]


def config_refs(app):
    require(app.get("id") == APP and app.get("custom_app") is True
            and app.get("state") == "RUNNING")
    cfg = app.get("config")
    require(isinstance(cfg, dict) and set(cfg) <= {"services", "networks", "name", "version"}
            and cfg.get("name", PROJECT) == PROJECT)
    services = cfg.get("services")
    require(isinstance(services, dict) and set(services) == SERVICES)
    for service in services.values():
        require(isinstance(service, dict) and not any(service.get(k) for k in
                ("build", "extends", "provider", "privileged", "devices",
                 "volumes_from", "post_start", "pre_stop", "pid", "ipc",
                 "cap_add", "device_cgroup_rules")))
    refs = {name: value.get("image") for name, value in services.items()}
    require(isinstance(refs[APP], str) and IMAGE.fullmatch(refs[APP])
            and refs["openai-tunnel-client"] == TUNNEL)
    return refs


def app_read():
    return one(read_json([MID, "call", "app.query", json.dumps([["id", "=", APP]]),
                         json.dumps({"limit": 2, "extra": {"retrieve_config": True,
                                                          "include_app_schema": False}})]), "id", APP)


def runtime(app, refs):
    workloads = app.get("active_workloads")
    require(isinstance(workloads, dict))
    rows = workloads.get("container_details")
    require(isinstance(rows, list) and len(rows) == 2)
    ids = {}
    for row in rows:
        require(isinstance(row, dict))
        name = row.get("service_name")
        ident = row.get("id")
        require(name in SERVICES and name not in ids and isinstance(ident, str)
                and HEX.fullmatch(ident) and row.get("state") == "running"
                and row.get("image") == refs[name])
        inspected = one(read_json(DOCKER + ["inspect", ident]), "Id", ident)
        labels = inspected["Config"]["Labels"]
        require(labels.get("com.docker.compose.project") == PROJECT
                and labels.get("com.docker.compose.service") == name
                and inspected["Config"]["Image"] == refs[name]
                and inspected["State"]["Running"] is True
                and inspected["State"]["Restarting"] is False
                and inspected["State"]["Paused"] is False
                and inspected["HostConfig"]["Privileged"] is False)
        mounts = inspected.get("Mounts")
        require(isinstance(mounts, list))
        actual = {(m["Type"], m["Source"], m["Destination"]) for m in mounts}
        expected = {("bind", "/mnt/" + SOURCE + "/data", "/data")} if name == APP else set()
        require(len(mounts) == len(expected) and actual == expected)
        ids[name] = (ident, inspected["Image"], inspected["State"]["StartedAt"])
    return ids


def cached(ref, identity):
    rows = read_json(DOCKER + ["image", "inspect", ref])
    require(isinstance(rows, list) and len(rows) == 1 and rows[0]["Id"] == identity
            and ref in (rows[0].get("RepoDigests") or []))


def pools():
    rows = read_json([MID, "call", "pool.query", "[]", '{"limit":32}'])
    require(isinstance(rows, list) and len(rows) < 32)
    for name in ("NVMe", "Backup"):
        row = one([r for r in rows if isinstance(r, dict) and r.get("name") == name], "name", name)
        require(row.get("status") == "ONLINE" and row.get("healthy") is True)


def replication():
    row = one(read_json([MID, "call", "replication.query", '[["id","=",3]]',
                         '{"limit":2}']), "id", 3)
    require(row.get("enabled") is True and row.get("recursive") is True
            and row.get("auto") is True and row.get("direction") == "PUSH"
            and row.get("transport") == "LOCAL"
            and row.get("source_datasets") == ["NVMe/appdata"]
            and row.get("target_dataset") == "Backup/NVMe-appdata"
            and row.get("state", {}).get("state") == "FINISHED"
            and row.get("job", {}).get("state") == "SUCCESS")
    last = row["state"].get("last_snapshot")
    require(isinstance(last, str) and last.count("@") == 1)
    dataset, name = last.split("@")
    require((dataset == "NVMe/appdata" or dataset.startswith("NVMe/appdata/"))
            and SNAP.fullmatch(name))
    return name


def number(value):
    if type(value) is int and 0 < value <= 2**64 - 1:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value):
        return number(int(value))
    raise ValueError("Invalid snapshot property")


def replica_points(snap, now):
    require(SNAP.fullmatch(snap))
    for leaf in ("", "/data", "/private"):
        pair = []
        for root, readonly in ((SOURCE, "off"), (REPLICA, "on")):
            ds = root + leaf
            row = one(read_json([MID, "call", "pool.dataset.query",
                                 json.dumps([["id", "=", ds]]),
                                 '{"limit":2,"extra":{"flat":true,"retrieve_user_props":false}}']),
                      "id", ds)
            require(row.get("type") == "FILESYSTEM" and row.get("locked") is False
                    and row.get("mountpoint") == "/mnt/" + ds
                    and row.get("readonly", {}).get("rawvalue") == readonly)
            ident = ds + "@" + snap
            point = one(read_json([MID, "call", "pool.snapshot.query",
                                   json.dumps([["id", "=", ident]]),
                                   '{"limit":2,"extra":{"properties":["guid","creation"]}}']),
                        "id", ident)
            props = point["properties"]
            guid, created = (number(props[k]["rawvalue"]) for k in ("guid", "creation"))
            require(0 <= now - created <= 36 * 3600)
            pair.append((guid, created))
        require(pair[0] == pair[1])


def collect():
    checks = dict.fromkeys(CHECKS, False)
    try:
        first = app_read()
        refs = config_refs(first)
        checks["saved_layout"] = True
        ids = runtime(first, refs)
        checks["runtime_matches"] = True
        cached(refs[APP], ids[APP][1])
        checks["current_image_cached"] = True
        pools()
        checks["recovery_pools"] = True
        snap = replication()
        checks["replication_policy"] = True
        replica_points(snap, dt.datetime.now(dt.timezone.utc).timestamp())
        checks["replica_identities"] = True
        after = app_read()
        require(after["config"] == first["config"] and runtime(after, refs) == ids
                and replication() == snap)
        checks["stable_observation"] = True
    except Exception:
        pass
    return {"workflow": "admin_mcp_host_preflight", "version": 1,
            "checks": checks, "passed": all(checks.values()),
            "deployment_authorized": False, "rollback_tested": False}


def main():
    require(os.geteuid() == 0 and len(sys.argv) == 1)
    result = collect()
    print(json.dumps(result, sort_keys=True))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print('{"workflow":"admin_mcp_host_preflight","version":1,"passed":false,"deployment_authorized":false,"rollback_tested":false}')
        sys.exit(1)
