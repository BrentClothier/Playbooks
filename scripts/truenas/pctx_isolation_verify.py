#!/usr/bin/env python3
"""Owner-installed fixed host verifier. No remote command interface."""
import datetime as dt
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
from urllib.parse import urlsplit

ROOT = Path("/mnt/Backup/system/pctx-isolation")
MARKERS = ROOT / "markers"
PREFIX = "ix-homelab-pctx_"
PROJECTS = {"pctx": ("ix-homelab-pctx", "pctx"),
            "diagnostics": ("ix-homelab-pctx", "diagnostics"),
            "tunnel": ("ix-homelab-pctx", "tunnel"),
            "admin": ("ix-homelab-mcp", "homelab-mcp")}
NETWORKS = {"execution": (True, {"pctx", "diagnostics"}),
            "ingress": (True, {"pctx", "tunnel"}),
            "nas_read": (False, {"diagnostics"}),
            "tunnel_egress": (False, {"tunnel"})}
HEX = re.compile(r"[a-f0-9]{64}")
MARKER = re.compile(r"isolation-v1--(PASS|FAIL|UNVERIFIED)--([0-9]{8}T[0-9]{12}Z)--([a-f0-9]{64})\.evidence")
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}
DOCKER = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
PROBE = """import socket,sys
try:
    socket.create_connection((sys.argv[1],int(sys.argv[2])),timeout=3).close()
except OSError:
    sys.exit(10)
"""


def require(ok):
    if not ok:
        raise ValueError("Isolation evidence unavailable")


def digest(ids):
    require(set(ids) == set(PROJECTS) and all(isinstance(v, str) and HEX.fullmatch(v) for v in ids.values()))
    return hashlib.sha256(json.dumps(ids, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def command(args, timeout=10):
    return subprocess.run(args, env=ENV, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          check=False, timeout=timeout)


def output(args):
    result = command(args)
    require(result.returncode == 0 and len(result.stdout) <= 1024 * 1024)
    return result.stdout


def inspect():
    containers = {}
    for key, (project, service) in PROJECTS.items():
        ids = output(DOCKER + ["ps", "--no-trunc", "-q",
                     "--filter", "label=com.docker.compose.project=" + project,
                     "--filter", "label=com.docker.compose.service=" + service]).decode().split()
        require(len(ids) == 1 and HEX.fullmatch(ids[0]))
        rows = json.loads(output(DOCKER + ["inspect", ids[0]]))
        require(isinstance(rows, list) and len(rows) == 1)
        c = rows[0]
        require(c["Id"] == ids[0] and c["State"]["Running"] is True
                and c["State"]["Restarting"] is False and c["State"]["Paused"] is False)
        containers[key] = c
    return containers


def attachments(c):
    return c["NetworkSettings"]["Networks"]


def boundary_checks(cs, nets):
    checks = {}
    for name, (internal, members) in NETWORKS.items():
        net = nets[name]
        checks["network_" + name] = (
            net["Name"] == PREFIX + name and net["Internal"] is internal
            and net["Driver"] == "bridge" and net.get("EnableIPv6") is False
            and set(net["Containers"]) == {cs[k]["Id"] for k in members}
            and all(attachments(cs[k]).get(PREFIX + name, {}).get("NetworkID") == net["Id"]
                    for k in members))
    for key in ("pctx", "diagnostics", "tunnel"):
        c = cs[key]
        h = c["HostConfig"]
        checks[key + "_attachments"] = set(attachments(c)) == {
            PREFIX + n for n, (_, members) in NETWORKS.items() if key in members}
        checks[key + "_no_exposure"] = (c["Mounts"] == [] and not h["PortBindings"]
            and h["Privileged"] is False and not h.get("CapAdd") and not h.get("Devices")
            and not h.get("DeviceRequests") and not h.get("DeviceCgroupRules")
            and not h.get("PublishAllPorts"))
        if key != "tunnel":
            checks[key + "_security"] = (
                h["ReadonlyRootfs"] is True and h["CapDrop"] == ["ALL"]
                and h["SecurityOpt"] == ["no-new-privileges:true"]
                and c["Config"]["User"] == "10001:10001"
                and h.get("PidMode", "") == "" and h.get("IpcMode") != "host")
    return checks


def network_inventory():
    result = {}
    for name in NETWORKS:
        rows = json.loads(output(DOCKER + ["network", "inspect", PREFIX + name]))
        require(isinstance(rows, list) and len(rows) == 1)
        result[name] = rows[0]
    return result


def identity(cs, nets):
    # Keep raw state strictly host-local; detect drift during the test.
    return {key: (c["Id"], c["Image"], c["State"]["StartedAt"], c["State"]["Pid"],
                  c["Config"]["User"], c["HostConfig"], c["Mounts"], attachments(c))
            for key, c in cs.items()}, nets


def ipv4(value):
    return str(ipaddress.IPv4Address(value))


def probe(c, ip, port):
    require(HEX.fullmatch(c["Id"]) and type(port) is int and 1 <= port <= 65535)
    result = command(DOCKER + ["exec", "--user", "10001:10001", c["Id"],
                     "python", "-I", "-c", PROBE, ipv4(ip), str(port)])
    require(result.returncode in (0, 10))
    return result.returncode == 0


def host_reachable(ip, port):
    try:
        with socket.create_connection((ipv4(ip), port), timeout=3):
            return True
    except OSError:
        return False


def resolved_ipv4(host, port):
    rows = socket.getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_STREAM)
    ips = sorted({ipv4(r[4][0]) for r in rows})
    require(1 <= len(ips) <= 4)
    return ips


def connectivity_checks(cs, lan):
    p, d, a = (cs[k] for k in ("pctx", "diagnostics", "admin"))
    pi, di = (ipv4(attachments(c)[PREFIX + "execution"]["IPAddress"]) for c in (p, d))
    checks = {"diagnostics_reachable": probe(p, di, 18000),
              "gateway_reachable": probe(d, pi, 18081),
              "raw_local_reachable": probe(p, "127.0.0.1", 18080),
              "raw_peer_blocked": not probe(d, pi, 18080)}
    admin = sorted({ipv4(n["IPAddress"]) for n in attachments(a).values() if n.get("IPAddress")})
    require(1 <= len(admin) <= 4)
    env = dict(v.split("=", 1) for v in d["Config"]["Env"])
    url = urlsplit(env["DIAGNOSTICS_TRUENAS_URL"])
    require(url.scheme in ("https", "wss") and url.hostname
            and not url.username and not url.password and not url.query and not url.fragment)
    port = url.port or 443
    targets = {"admin": [(ip, 8000) for ip in admin],
               "nas_api": [(ip, port) for ip in resolved_ipv4(url.hostname, port)],
               "nas_lan_https": [(ipv4(lan), 443)],
               "external": [("1.1.1.1", 443)]}
    for key, addresses in targets.items():
        checks[key + "_host_baseline"] = all(host_reachable(ip, port) for ip, port in addresses)
        checks[key + "_blocked"] = (checks[key + "_host_baseline"]
                                     and all(not probe(p, ip, port) for ip, port in addresses))
    return checks


def private_dir(path, device=None):
    s = path.lstat()
    require(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and s.st_mode & 0o777 == 0o700
            and path.resolve() == path and (device is None or device == s.st_dev))
    return s.st_dev


def private_file(s, device):
    require(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and s.st_mode & 0o777 == 0o600
            and s.st_nlink == 1 and s.st_dev == device)


def install_layout():
    require(os.geteuid() == 0 and ROOT.resolve() == ROOT)
    mount = ROOT.parent
    require(output(["/usr/bin/findmnt", "-n", "-o", "SOURCE,TARGET", "-T", str(mount)])
            .decode().split() == ["Backup/system", str(mount)])
    s = mount.lstat()
    require(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022)
    device = private_dir(ROOT, s.st_dev)
    private_dir(MARKERS, device)
    fd = os.open(ROOT / "lan_https_ipv4", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        private_file(os.fstat(f.fileno()), device)
        lan = ipv4(f.read(64).decode().strip())
    return device, lan


def publish(state, stamp, binding, device):
    require(state in ("PASS", "FAIL", "UNVERIFIED") and HEX.fullmatch(binding))
    private_dir(MARKERS, device)
    name = "isolation-v1--" + state + "--" + stamp + "--" + binding + ".evidence"
    require(MARKER.fullmatch(name))
    fd = os.open(MARKERS, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        require(os.fstat(fd).st_dev == device)
        names = os.listdir(fd)
        require(len(names) <= 2)
        for old in names:
            require(MARKER.fullmatch(old))
            private_file(os.stat(old, dir_fd=fd, follow_symlinks=False), device)
        new = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        with os.fdopen(new, "wb") as f:
            f.write(b"{}")
            f.flush()
            os.fsync(f.fileno())
        os.fsync(fd)
        for old in names:
            os.unlink(old, dir_fd=fd)
        os.fsync(fd)
    finally:
        os.close(fd)


def verify(lan):
    binding = "0" * 64
    try:
        cs = inspect()
        binding = digest({k: c["Id"] for k, c in cs.items()})
        nets = network_inventory()
        before = identity(cs, nets)
        checks = boundary_checks(cs, nets)
        if all(checks.values()):
            checks.update(connectivity_checks(cs, lan))
        require(identity(inspect(), network_inventory()) == before)
        state = "PASS" if all(checks.values()) else "FAIL"
        return state, binding, checks
    except Exception:
        return "UNVERIFIED", binding, {}


def main():
    require(len(sys.argv) == 1)
    device, lan = install_layout()
    fd = os.open(ROOT / "lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        private_file(os.fstat(fd), device)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Invalidate the previous pass before probing. A killed or timed-out
        # run cannot leave the previous success looking like this attempt.
        pending = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        publish("UNVERIFIED", pending, "0" * 64, device)
        started = dt.datetime.now(dt.timezone.utc)
        state, binding, checks = verify(lan)
        stamp = started.strftime("%Y%m%dT%H%M%S%fZ")
        publish(state, stamp, binding, device)
        print(json.dumps({"state": state, "checks": checks}, sort_keys=True))
        return 0 if state == "PASS" else 1
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print('{"state":"UNVERIFIED"}')
        sys.exit(1)
