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
PROBE = """import errno,socket,sys
try:
    socket.create_connection((sys.argv[1],int(sys.argv[2])),timeout=3).close()
except TimeoutError:
    sys.exit(10)
except OSError as e:
    sys.exit(10 if e.errno in (
        errno.ECONNREFUSED,errno.EHOSTUNREACH,errno.ENETUNREACH,
        errno.ETIMEDOUT,errno.EACCES,errno.EPERM) else 11)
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


def ipv6(value):
    ip = ipaddress.IPv6Address(value)
    require(not ip.is_unspecified and not ip.is_multicast and not ip.is_link_local
            and not ip.is_loopback and ip.ipv4_mapped is None and ip.scope_id is None)
    return str(ip)


def ipv6_layout(cs, net, name, members):
    # TrueNAS can create dual-stack internal bridges by default. Require
    # actual assigned unicast addresses, not merely an enabled flag.
    enabled = net.get("EnableIPv6")
    if type(enabled) is not bool:
        return False
    try:
        values = [attachments(cs[k])[PREFIX + name].get("GlobalIPv6Address") for k in members]
        if not enabled:
            return not any(values)
        return len({ipv6(value) for value in values}) == len(members)
    except (ValueError, TypeError, KeyError):
        return False


def boundary_checks(cs, nets):
    checks = {}
    for name, (internal, members) in NETWORKS.items():
        net = nets[name]
        checks["network_" + name] = (
            net["Name"] == PREFIX + name and net["Internal"] is internal
            and net["Driver"] == "bridge" and ipv6_layout(cs, net, name, members)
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
    ip = str(ipaddress.ip_address(ip))
    result = command(DOCKER + ["exec", "--user", "10001:10001", c["Id"],
                     "python", "-I", "-c", PROBE, ip, str(port)])
    require(result.returncode in (0, 10))
    return result.returncode == 0


def host_reachable(ip, port):
    try:
        with socket.create_connection((str(ipaddress.ip_address(ip)), port), timeout=3):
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


# A bound IPv6 socket proves the assigned address and AF_INET6 are usable
# inside the exact existing container. It does not open a listener.
BIND6 = """import socket,sys
with socket.socket(socket.AF_INET6,socket.SOCK_STREAM) as s:
    s.bind((sys.argv[1],0))
"""


def source_ipv6(c, address):
    require(HEX.fullmatch(c["Id"]))
    result = command(DOCKER + ["exec", "--user", "10001:10001", c["Id"],
                     "python", "-I", "-c", BIND6, ipv6(address)])
    return result.returncode == 0


def resolved_ipv6(host, port):
    # A numeric IPv4 endpoint has no AAAA lookup.
    try:
        numeric = ipaddress.ip_address(host)
    except ValueError:
        numeric = None
    if isinstance(numeric, ipaddress.IPv4Address):
        return []
    if isinstance(numeric, ipaddress.IPv6Address):
        return [ipv6(str(numeric))]
    try:
        rows = socket.getaddrinfo(host, port, family=socket.AF_INET6, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        # No AAAA is not a failed isolation test, provided IPv4 resolution
        # was independently checked. Temporary DNS errors remain unverified.
        if exc.errno in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", socket.EAI_NONAME)):
            return []
        raise
    ips = sorted({ipv6(r[4][0]) for r in rows})
    require(1 <= len(ips) <= 4)
    return ips


def lan_ipv6(lan):
    # Match only the existing owner-selected IPv4 interface. No arbitrary
    # network discovery, no link-local probes or user-supplied IPv6 targets.
    rows = json.loads(output(["/usr/sbin/ip", "-j", "address", "show"]))
    require(isinstance(rows, list) and len(rows) <= 256)
    interfaces = [r for r in rows if any(a.get("family") == "inet" and a.get("local") == lan
                                         for a in r.get("addr_info", []))]
    require(len(interfaces) == 1)
    ips = sorted({ipv6(a["local"]) for a in interfaces[0]["addr_info"]
                  if a.get("family") == "inet6" and a.get("scope") == "global"
                  and not a.get("tentative") and not a.get("dadfailed")})
    require(len(ips) <= 4)
    return ips


def restricted_ipv6(p, addresses, port):
    require(len(addresses) <= 4)
    if not addresses:
        return "NO_TARGET"
    reachable = False
    unavailable = False
    for address in addresses:
        baseline = host_reachable(address, port)
        # Even when a host baseline is absent, a successful source probe
        # is a real violation. A negative probe alone cannot prove blocking.
        reachable |= probe(p, address, port)
        unavailable |= not baseline
    if reachable:
        return "REACHABLE"
    return "BASELINE_UNAVAILABLE" if unavailable else "BLOCKED"


EXTERNAL_IPV6 = "2606:4700:4700::1111"


def admin_ipv6_listener(c):
    # Read the existing admin network namespace's kernel TCP table. No
    # entering its mount namespace, no executable from the admin image.
    pid = c["State"]["Pid"]
    require(type(pid) is int and pid > 1)
    with open("/proc/" + str(pid) + "/net/tcp6", "rb") as f:
        data = f.read(1024 * 1024 + 1)
    require(0 < len(data) <= 1024 * 1024)
    rows = data.decode("ascii").splitlines()
    require(rows and rows[0].split()[:4] == ["sl", "local_address", "remote_address", "st"])
    found = False
    for row in rows[1:]:
        fields = row.split()
        require(len(fields) >= 4 and re.fullmatch(r"[0-9A-Fa-f]{32}:[0-9A-Fa-f]{4}", fields[1])
                and re.fullmatch(r"[0-9A-Fa-f]{2}", fields[3]))
        if fields[1].upper().endswith(":1F40") and fields[3].upper() == "0A":
            found = True
    return found


def external_route(c=None):
    # One fixed read-only kernel route lookup. Only a recognized kernel
    # unreachable response qualifies; failed nsenter or ip is not evidence.
    args = ["/usr/sbin/ip", "-6", "route", "get", EXTERNAL_IPV6]
    if c is not None:
        pid = c["State"]["Pid"]
        require(type(pid) is int and pid > 1)
        args = ["/usr/bin/nsenter", "-t", str(pid), "-n", "--"] + args
    result = subprocess.run(args, env=ENV, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            check=False, timeout=10)
    if (result.returncode == 2 and not result.stdout.strip()
            and result.stderr.strip() == b"RTNETLINK answers: Network is unreachable"):
        return "NO_ROUTE"
    if result.returncode == 0 and result.stdout.strip() and not result.stderr.strip():
        return "ROUTE_AVAILABLE"
    return "UNVERIFIED"


def unavailable_admin(p, a, addresses):
    before = admin_ipv6_listener(a)
    result = restricted_ipv6(p, addresses, 8000)
    after = admin_ipv6_listener(a)
    if result == "REACHABLE":
        return result
    if before != after:
        return "UNVERIFIED"
    if result == "BASELINE_UNAVAILABLE" and not before and not after:
        return "NO_LISTENER"
    # Contradictory positive baseline with no observed listener cannot
    # certify the expected service. Preserve NO_TARGET for empty addresses.
    if result == "BLOCKED" and not before:
        return "UNVERIFIED"
    return result


def unavailable_external(p):
    before = (external_route(), external_route(p))
    result = restricted_ipv6(p, [EXTERNAL_IPV6], 443)
    after = (external_route(), external_route(p))
    if result == "REACHABLE":
        return result
    if before != after or "UNVERIFIED" in before:
        return "UNVERIFIED"
    if result == "BASELINE_UNAVAILABLE" and before == ("NO_ROUTE", "NO_ROUTE"):
        return "NO_ROUTE"
    if result == "BLOCKED" and before[0] == "NO_ROUTE":
        return "UNVERIFIED"
    return result


def ipv6_connectivity_checks(cs, nets, lan):
    if not any(n["EnableIPv6"] for n in nets.values()):
        return {"ipv6_scope": "NO_CONFIGURED_IPV6"}
    p, d, a = (cs[k] for k in ("pctx", "diagnostics", "admin"))
    # Test the existing execution pair and every assigned PCTX address.
    # Require both internal bridges to be covered in dual-stack mode.
    if not all(nets[n]["EnableIPv6"] for n in ("execution", "ingress")):
        return {"ipv6_scope": "UNVERIFIED"}
    execution = PREFIX + "execution"
    di = ipv6(attachments(d)[execution]["GlobalIPv6Address"])
    p_addresses = sorted({ipv6(n["GlobalIPv6Address"]) for n in attachments(p).values()})
    if not all(source_ipv6(p, ip) for ip in p_addresses) or not source_ipv6(d, di):
        return {"ipv6_scope": "UNVERIFIED"}
    checks = {"ipv6_source_addresses": True,
              "ipv6_raw_peer_unreachable": not any(probe(d, ip, 18080) for ip in p_addresses)}
    admin = sorted({ipv6(n["GlobalIPv6Address"]) for n in attachments(a).values()
                    if n.get("GlobalIPv6Address")})
    env = dict(v.split("=", 1) for v in d["Config"]["Env"])
    url = urlsplit(env["DIAGNOSTICS_TRUENAS_URL"])
    require(url.scheme in ("https", "wss") and url.hostname and not url.username
            and not url.password and not url.query and not url.fragment)
    port = url.port or 443
    checks["ipv6_admin"] = unavailable_admin(p, a, admin)
    checks["ipv6_nas_api"] = restricted_ipv6(p, resolved_ipv6(url.hostname, port), port)
    checks["ipv6_nas_lan_https"] = restricted_ipv6(p, lan_ipv6(lan), 443)
    checks["ipv6_external"] = unavailable_external(p)
    return checks


def assessment(checks):
    if not checks:
        return "UNVERIFIED"
    if any(value is False or value == "REACHABLE" for value in checks.values()):
        return "FAIL"
    if all(value is True or value in ("BLOCKED", "NO_TARGET", "NO_CONFIGURED_IPV6", "NO_LISTENER", "NO_ROUTE")
           for value in checks.values()):
        return "PASS"
    return "UNVERIFIED"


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
            checks.update(ipv6_connectivity_checks(cs, nets, lan))
        require(identity(inspect(), network_inventory()) == before)
        state = assessment(checks)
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
