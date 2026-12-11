"""Fixed host-side gaming power operations. Install reviewed copies on hosts."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import sys
import time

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


def shutdown_guard():
    if os.geteuid() != 0:
        raise PermissionError("Shutdown helper requires root.")
    if gaming_processes():
        return "gaming_or_known_ai_process"
    # Require the NVIDIA query to succeed, even if no compute processes exist.
    if checked(["/usr/bin/nvidia-smi", "--query-compute-apps=pid",
                "--format=csv,noheader,nounits"]).strip():
        return "gpu_compute"
    docker = shutil.which("docker", path=SAFE_ENV["PATH"])
    if docker:
        # Fail closed if the installed daemon cannot be queried. Owner can
        # leave it running with zero containers before remote shutdown.
        if checked([docker, "--host", "unix:///var/run/docker.sock", "ps", "-q"]).strip():
            return "running_containers"
    return None


def shutdown():
    blocker = shutdown_guard()
    if blocker:
        return {"operation": "shutdown", "accepted": False, "blocker": blocker}
    # Do not force, bypass inhibitors, kill games, or use a hardware power cut.
    checked(["/usr/bin/systemctl", "--check-inhibitors=yes", "poweroff"])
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
