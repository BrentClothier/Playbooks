"""Fixed unprivileged Mint readiness probe. No power or workload commands."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "SYSTEMD_PAGER": "cat"}
BOOT_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
SYSTEM_STATES = {"initializing", "starting", "running", "degraded",
                 "maintenance", "stopping", "offline", "unknown"}


def systemctl(*args):
    if args not in (("is-system-running",), ("is-active", "multi-user.target")):
        raise ValueError("Unreviewed systemctl query")
    p = subprocess.run(["/usr/bin/systemctl", *args], stdin=subprocess.DEVNULL,
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                       env=ENV, timeout=4, check=False)
    if len(p.stdout) > 128:
        raise ValueError("Unexpected systemd response")
    return p.returncode, p.stdout.decode("ascii").strip()


def observe():
    if os.geteuid() == 0:
        raise ValueError("Status must run unprivileged")
    boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if not BOOT_ID.fullmatch(boot_id):
        raise ValueError("Invalid boot identity")
    rc, state = systemctl("is-system-running")
    if state not in SYSTEM_STATES or (rc == 0) != (state == "running"):
        raise ValueError("Ambiguous systemd response")
    active_rc, active = systemctl("is-active", "multi-user.target")
    if active not in {"active", "inactive", "activating", "deactivating", "failed",
                      "reloading", "maintenance", "unknown"} or (active_rc == 0) != (active == "active"):
        raise ValueError("Ambiguous target response")
    if Path("/proc/sys/kernel/random/boot_id").read_text().strip() != boot_id:
        raise ValueError("Boot identity changed")
    return {"schema": 1, "operation": "status", "boot_id": boot_id,
            "system_state": state, "multi_user_active": active == "active"}


def main():
    try:
        if len(sys.argv) != 1:
            raise ValueError("No arguments accepted")
        print(json.dumps(observe(), sort_keys=True))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError):
        print('{"schema":1,"operation":"status","error":"probe_unavailable"}')
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
