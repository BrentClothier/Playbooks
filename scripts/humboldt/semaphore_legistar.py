"""Semaphore Python task: invoke exactly one restricted public-records job."""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


def settings(env):
    host = env.get("HUMBOLDT_RUNNER_HOST", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", host) or ".." in host:
        raise ValueError("Invalid runner host")
    public = env.get("HUMBOLDT_RUNNER_HOST_KEY", "")
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{40,100}={0,2}", public):
        raise ValueError("Expected pinned host key")
    encoded = env.get("HUMBOLDT_RUNNER_KEY_B64", "")
    if not 1 <= len(encoded) <= 16384:
        raise ValueError("Missing dedicated key")
    key = base64.b64decode(encoded, validate=True)
    if not key.startswith(b"-----BEGIN OPENSSH PRIVATE KEY-----\n") or not key.rstrip().endswith(
        b"-----END OPENSSH PRIVATE KEY-----"
    ):
        raise ValueError("Invalid key")
    return host, public, key


def interpret(stdout, returncode):
    if len(stdout) > 4096:
        raise ValueError("Invalid reply")
    result = json.loads(stdout)
    if not isinstance(result, dict):
        raise ValueError("Invalid reply")
    if result == {"outcome": "blocked"} and returncode == 1:
        return result
    if returncode == 0 and set(result) == {"outcome", "meetings_seen", "meetings_written"}:
        if (result["outcome"] == "completed"
                and type(result["meetings_seen"]) is int
                and type(result["meetings_written"]) is int
                and result["meetings_seen"] == result["meetings_written"] > 0):
            return result
    return {"outcome": "unverified"}


def run(env):
    host, public, key = settings(env)
    with tempfile.TemporaryDirectory(prefix="humboldt-ssh-") as tmp:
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
                   "-o", "ServerAliveCountMax=3", "-i", str(private), "-l", "humboldt-ingest",
                   host, "legistar"]
        p = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, timeout=1860,
                           env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, check=False)
    return interpret(p.stdout, p.returncode)


def main():
    try:
        result = run(os.environ)
    except (OSError, ValueError, subprocess.SubprocessError):
        result = {"outcome": "unverified"}
    if result["outcome"] != "completed":
        result["next_step"] = "Check job container and audited ingestion run before retrying."
    print(json.dumps(result, sort_keys=True))
    return 0 if result["outcome"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
