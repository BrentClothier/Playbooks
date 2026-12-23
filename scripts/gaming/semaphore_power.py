"""Semaphore client for two independently restricted gaming power SSH keys."""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

USERS = {"wake": "homelab-wake", "shutdown": "homelab-shutdown"}
BLOCKERS = {"gaming_or_known_ai_process", "gpu_compute", "running_containers",
            "host_preflight_or_execution_failed", "gpu_stream_status_unavailable",
            "gpu_encoder_active", "sunshine_app_active", "unexpected_login_session",
            "shutdown_inhibited", "logind_poweroff_rejected_or_unknown"}


def settings(env):
    op = env.get("HOMELAB_POWER_OPERATION")
    if op not in USERS:
        raise ValueError("Unknown operation.")
    return (op, *connection_settings(env, "HOMELAB_POWER"))


def connection_settings(env, prefix):
    host = env.get(prefix + "_HOST", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", host) or ".." in host:
        raise ValueError("Invalid runner host.")
    public = env.get(prefix + "_HOST_KEY", "")
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{40,100}={0,2}", public):
        raise ValueError("Expected pinned ed25519 host key.")
    encoded = env.get(prefix + "_KEY_B64", "")
    if not 1 <= len(encoded) <= 16384:
        raise ValueError("Missing runner key.")
    key = base64.b64decode(encoded, validate=True)
    if not key.startswith(b"-----BEGIN OPENSSH PRIVATE KEY-----\n") or not key.rstrip().endswith(b"-----END OPENSSH PRIVATE KEY-----"):
        raise ValueError("Expected OpenSSH private key.")
    return host, public, key


def ssh_request(host, public, key, user, command_name, timeout):
    # Only fixed internal operation pairs, never arbitrary remote commands.
    if (user, command_name) not in {(u, "power") for u in USERS.values()} | {("homelab-status", "status")}:
        raise ValueError("Unreviewed runner operation.")
    with tempfile.TemporaryDirectory(prefix="power-ssh-") as tmp:
        private = Path(tmp) / "identity"
        fd = os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key)
        known = Path(tmp) / "known_hosts"
        known.write_text(host + " " + public + "\n")
        command = ["ssh", "-F", "/dev/null", "-T", "-o", "BatchMode=yes",
                   "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
                   "-o", "StrictHostKeyChecking=yes", "-o", "HostKeyAlgorithms=ssh-ed25519",
                   "-o", "GlobalKnownHostsFile=/dev/null", "-o", "UserKnownHostsFile=" + str(known),
                   "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no",
                   "-o", "ClearAllForwardings=yes", "-o", "ControlMaster=no",
                   "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=10",
                   "-o", "ServerAliveCountMax=2", "-i", str(private), "-l", user,
                   host, command_name]
        p = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, timeout=timeout,
                           env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, check=False)
    if len(p.stdout) > 4096:
        raise ValueError("Unexpected runner response.")
    return p


def run(env, expected):
    op, host, public, key = settings(env)
    if op != expected:
        raise ValueError("Task operation mismatch.")
    p = ssh_request(host, public, key, USERS[op], "power", 90)
    result = json.loads(p.stdout)
    if not isinstance(result, dict) or result.get("operation") != op or type(result.get("accepted")) is not bool:
        raise ValueError("Unexpected runner result.")
    # A shutdown can interrupt its own SSH exit-status exchange. Preserve
    # the host acknowledgement separately from a clean transport result.
    # Neither one proves actual power state.
    safe = {"operation": op, "accepted": result["accepted"] and p.returncode == 0,
            "host_acknowledged": result["accepted"], "state_verified": False}
    blocker = result.get("blocker")
    if not result["accepted"] and isinstance(blocker, str) and blocker in BLOCKERS:
        safe["blocker"] = blocker
    if safe["accepted"]:
        safe["outcome"] = "request_accepted"
    elif result["accepted"]:
        safe["outcome"] = "host_acknowledged_transport_error"
        safe["next_step"] = "Verify actual power state before retrying."
    elif blocker in ("host_preflight_or_execution_failed", "logind_poweroff_rejected_or_unknown") or "blocker" not in safe or p.returncode != 1:
        safe["outcome"] = "outcome_unknown"
        safe["next_step"] = "Verify actual power state before retrying."
    else:
        safe["outcome"] = "blocked"
    return safe


def main(expected):
    try:
        result = run(os.environ, expected)
    except (OSError, ValueError, subprocess.SubprocessError):
        result = {"operation": expected, "accepted": False, "state_verified": False,
                  "host_acknowledged": None, "outcome": "outcome_unknown",
                  "next_step": "Verify actual power state before retrying."}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["accepted"] else 1
