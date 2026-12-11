"""Fixed host-side gaming power operations. Install reviewed copies on hosts."""
import argparse
import http.client
import ipaddress
import json
import os
import pwd
from pathlib import Path
import re
import shutil
import shlex
import socket
import stat
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

SAFE_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
BLOCK_PREFIXES = ("steam", "wine", "pressure-vessel", "gamescope",
                  "warhammer", "ollama", "llama", "vllm", "comfy", "kobold")


def wake_settings(config):
    if set(config) != {"interface_ipv4", "mac"}:
        raise ValueError("Invalid wake configuration.")
    interface = ipaddress.IPv4Interface(config["interface_ipv4"])
    if interface.network.prefixlen not in range(8, 31) or not interface.ip.is_private:
        raise ValueError("Expected a private LAN interface with broadcast.")
    if interface.ip in (interface.network.network_address, interface.network.broadcast_address):
        raise ValueError("Invalid source address.")
    mac = config["mac"]
    if not isinstance(mac, str) or not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", mac):
        raise ValueError("Invalid MAC.")
    raw = bytes.fromhex(mac.replace(":", ""))
    if raw[0] & 1 or raw == bytes(6):
        raise ValueError("Expected unicast target MAC.")
    return str(interface.ip), str(interface.network.broadcast_address), b"\xff" * 6 + raw * 16


def load_config(path):
    # The owner installs the config and all ancestors outside writable user paths.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "r") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022 or st.st_size > 4096:
            raise ValueError("Unsafe wake configuration.")
        return json.load(f)


def wake(path):
    source, broadcast, packet = wake_settings(load_config(path))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(3)
        sock.bind((source, 0))
        for _ in range(3):
            if sock.sendto(packet, (broadcast, 9)) != len(packet):
                raise RuntimeError("Incomplete magic packet.")
            time.sleep(0.2)
    return {"operation": "wake", "accepted": True}


def checked(argv):
    p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, env=SAFE_ENV, timeout=15,
                       check=False, text=True)
    if p.returncode:
        raise RuntimeError("Workload check failed.")
    return p.stdout


def gaming_processes():
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            name = (entry / "comm").read_text().strip().lower()
        except (FileNotFoundError, ProcessLookupError):
            continue
        if name.startswith(BLOCK_PREFIXES):
            return True
    return False


SYSTEM_SUNSHINE = Path("/var/lib/flatpak/app/dev.lizardbyte.app.Sunshine")


def protected_executable_matches(target, live_stat):
    """Require a root-controlled host path and the same device/inode."""
    for parent in target.parents:
        st = parent.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
            return False
    st = target.lstat()
    return (stat.S_ISREG(st.st_mode) and st.st_uid == 0
            and not st.st_mode & 0o022 and bool(st.st_mode & 0o111)
            and os.path.samestat(st, live_stat))


def system_flatpak_sunshine_matches(live_stat):
    # /app/bin/sunshine is the sandbox-visible path, not a trusted identity.
    # Match only the installed system app's active deployment, never a
    # user-controlled Flatpak tree or a path supplied by the process.
    for arch in ("x86_64", "aarch64"):
        base = SYSTEM_SUNSHINE / arch / "stable"
        try:
            deployment = (base / "active").resolve(strict=True)
            if deployment.parent != base or not re.fullmatch(r"[0-9a-f]{64}", deployment.name):
                continue
            candidate = deployment / "files/bin/sunshine"
            if protected_executable_matches(candidate, live_stat):
                return True
        except OSError:
            continue
    return False


def trusted_sunshine(pid):
    """Only exempt the actual installed executable, never a process name."""
    proc_exe = Path("/proc") / str(pid) / "exe"
    try:
        target = Path(os.readlink(proc_exe))
        if target == Path("/app/bin/sunshine"):
            return system_flatpak_sunshine_matches(proc_exe.stat())
        if target not in (Path("/usr/bin/sunshine"), Path("/usr/local/bin/sunshine")):
            return False
        return protected_executable_matches(target, proc_exe.stat())
    except (OSError, RuntimeError):
        return False


def sunshine_app_idle():
    """Require the local GameStream protocol to report no launched app.

    This is an additional conservative signal, not a complete session API.
    Never follow redirects, send credentials, or contact a non-loopback host.
    """
    conn = http.client.HTTPConnection("127.0.0.1", 47989, timeout=3)
    try:
        conn.request("GET", "/serverinfo")
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError("Sunshine status unavailable.")
        data = response.read(16385)
        if len(data) > 16384 or b"<!" in data:
            raise ValueError("Invalid Sunshine status.")
        root = ET.fromstring(data)
        if root.tag != "root" or root.get("status_code") != "200":
            raise ValueError("Invalid Sunshine status.")
        states = root.findall("state")
        apps = root.findall("currentgame")
        if len(states) != 1 or len(apps) != 1:
            raise ValueError("Incomplete Sunshine status.")
        state, app = states[0].text, apps[0].text
        if state not in ("SUNSHINE_SERVER_FREE", "SUNSHINE_SERVER_BUSY") or not re.fullmatch(r"[0-9]+", app or ""):
            raise ValueError("Unknown Sunshine status.")
        return state == "SUNSHINE_SERVER_FREE" and app == "0"
    except (ET.ParseError, http.client.HTTPException) as exc:
        raise RuntimeError("Sunshine status unavailable.") from exc
    finally:
        conn.close()


def gpu_blocker():
    # Unknown compute processes, missing PIDs and unsupported telemetry
    # never get an exception. Empty compute results preserve the old policy.
    raw = checked(["/usr/bin/nvidia-smi", "--query-compute-apps=pid",
                   "--format=csv,noheader,nounits"]).strip()
    if not raw:
        return None
    pids = [line.strip() for line in raw.splitlines()]
    if any(not re.fullmatch(r"[1-9][0-9]*", pid) for pid in pids):
        return "gpu_compute"
    if not all(trusted_sunshine(pid) for pid in pids):
        return "gpu_compute"
    # Require valid zero active NVENC sessions on every reported GPU.
    # This is a hardware-encoder signal, not proof of no software stream.
    counts = checked(["/usr/bin/nvidia-smi", "--query-gpu=encoder.stats.sessionCount",
                      "--format=csv,noheader,nounits"]).strip().splitlines()
    if not counts or any(not re.fullmatch(r"[0-9]+", count.strip()) for count in counts):
        return "gpu_stream_status_unavailable"
    if any(int(count) != 0 for count in counts):
        return "gpu_encoder_active"
    if not sunshine_app_idle():
        return "sunshine_app_active"
    # Recheck compute identity after the session probes.
    if any(not trusted_sunshine(pid) for pid in pids):
        return "gpu_compute"
    return None


LOGIN1 = ["/usr/bin/busctl", "--system", "--no-pager",
          "--allow-interactive-authorization=no", "call",
          "org.freedesktop.login1", "/org/freedesktop/login1",
          "org.freedesktop.login1.Manager"]
SHUTDOWN_POLICY = Path("/opt/homelab-gaming-power/shutdown-policy.json")


def login1_rows(method, signature, width):
    # busctl's terse output contains the signature, array length and fields.
    # Reject incomplete or unfamiliar representations rather than guessing.
    fields = shlex.split(checked(LOGIN1 + [method]))
    if (len(fields) < 2 or fields[0] != signature
            or not re.fullmatch(r"[0-9]+", fields[1])
            or len(fields) != 2 + int(fields[1]) * width):
        raise ValueError("Invalid logind response.")
    return [fields[i:i + width] for i in range(2, len(fields), width)]


def session_properties(session):
    if not re.fullmatch(r"[A-Za-z0-9]+", session):
        raise ValueError("Invalid session ID.")
    wanted = {"Type", "Class", "Remote", "Service"}
    output = checked(["/usr/bin/loginctl", "--no-pager",
                      "--property=Type", "--property=Class",
                      "--property=Remote", "--property=Service",
                      "show-session", session])
    result = {}
    for line in output.splitlines():
        key, sep, value = line.partition("=")
        if not sep or key not in wanted or key in result:
            raise ValueError("Invalid session properties.")
        result[key] = value
    if set(result) != wanted:
        raise ValueError("Missing session properties.")
    return result


def login_session_blocker():
    # Owner configures a single expected desktop UID privately. No generic
    # account exemption or implicit trust of the first logged-in user.
    policy = load_config(SHUTDOWN_POLICY)
    if (not isinstance(policy, dict) or set(policy) != {"desktop_uid"}
            or type(policy["desktop_uid"]) is not int
            or not 0 < policy["desktop_uid"] < 2**32 - 1):
        raise ValueError("Invalid shutdown policy.")
    try:
        runner = pwd.getpwnam("homelab-shutdown")
    except KeyError as exc:
        raise ValueError("Missing shutdown account.") from exc
    if runner.pw_uid == 0 or runner.pw_uid == policy["desktop_uid"]:
        raise ValueError("Invalid shutdown account.")
    desktop_count = runner_count = 0
    for session, uid, name, seat, _ in login1_rows("ListSessions", "a(susso)", 5):
        if not re.fullmatch(r"[0-9]+", uid):
            raise ValueError("Invalid session UID.")
        if int(uid) == policy["desktop_uid"] and seat == "seat0":
            props = session_properties(session)
            if (props["Type"] not in ("x11", "wayland") or props["Class"] != "user"
                    or props["Remote"] != "no"):
                return "unexpected_login_session"
            desktop_count += 1
        elif (int(uid) == runner.pw_uid and name == runner.pw_name and not seat):
            props = session_properties(session)
            if props["Service"] != "sshd" or props["Remote"] != "yes":
                return "unexpected_login_session"
            runner_count += 1
        else:
            return "unexpected_login_session"
    if desktop_count > 1 or runner_count > 1:
        return "unexpected_login_session"
    return None


def shutdown_inhibitor_blocker():
    for what, _, _, mode, uid, pid in login1_rows("ListInhibitors", "a(ssssuu)", 6):
        if not uid.isdecimal() or not pid.isdecimal() or not what:
            raise ValueError("Invalid inhibitor record.")
        if "shutdown" in what.split(":") and mode != "delay":
            return "shutdown_inhibited"
    # Delay locks are honored by logind itself.
    return None


def shutdown_guard():
    if os.geteuid() != 0:
        raise PermissionError("Shutdown helper requires root.")
    if gaming_processes():
        return "gaming_or_known_ai_process"
    blocker = gpu_blocker()
    if blocker:
        return blocker
    docker = shutil.which("docker", path=SAFE_ENV["PATH"])
    if docker:
        # Fail closed if the installed daemon cannot be queried. Owner can
        # leave it running with zero containers before remote shutdown.
        if checked([docker, "--host", "unix:///var/run/docker.sock", "ps", "-q"]).strip():
            return "running_containers"
    blocker = login_session_blocker()
    if blocker:
        return blocker
    return shutdown_inhibitor_blocker()


def shutdown():
    blocker = shutdown_guard()
    if blocker:
        return {"operation": "shutdown", "accepted": False, "blocker": blocker}
    # logind's native call avoids systemctl's client-side blanket rejection
    # of other login sessions. Flag 1 (SD_LOGIND_ROOT_CHECK_INHIBITORS)
    # makes logind honor inhibitors even for this privileged caller.
    # No force, ignore-inhibitors flag, fallback or session termination.
    try:
        checked(LOGIN1 + ["PowerOffWithFlags", "t", "1"])
    except RuntimeError:
        return {"operation": "shutdown", "accepted": False,
                "blocker": "logind_poweroff_rejected_or_unknown"}
    return {"operation": "shutdown", "accepted": True}


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="operation", required=True)
    sub.add_parser("wake").add_argument("--config", required=True)
    sub.add_parser("shutdown")
    args = parser.parse_args()
    try:
        result = wake(args.config) if args.operation == "wake" else shutdown()
    except (OSError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError):
        result = {"operation": args.operation, "accepted": False,
                  "blocker": "host_preflight_or_execution_failed"}
    print(json.dumps(result, sort_keys=True), flush=True)
    return 0 if result["accepted"] else 1


if __name__ == "__main__":
    sys.exit(main())
