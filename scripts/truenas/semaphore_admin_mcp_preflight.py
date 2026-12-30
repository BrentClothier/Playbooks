"""Fixed Semaphore client for an owner-provisioned read-only forced command."""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

CHECKS = {"saved_layout", "runtime_matches", "current_image_cached",
          "recovery_pools", "replication_policy", "replica_identities",
          "stable_observation"}
USER = "homelab-mcp-preflight"

def validate(raw, returncode):
    if len(raw) > 4096:
        raise ValueError("Oversized response")
    row = json.loads(raw)
    if (not isinstance(row, dict) or row.get("workflow") != "admin_mcp_host_preflight"
            or type(row.get("version")) is not int or row["version"] != 1
            or row.get("deployment_authorized") is not False
            or row.get("rollback_tested") is not False
            or type(row.get("passed")) is not bool):
        raise ValueError("Unexpected response")
    checks = row.get("checks")
    if not isinstance(checks, dict) or set(checks) != CHECKS or any(type(v) is not bool for v in checks.values()):
        raise ValueError("Invalid check inventory")
    if row["passed"] != all(checks.values()) or (returncode == 0) != row["passed"]:
        raise ValueError("Inconsistent response")
    return {"workflow": "admin_mcp_host_preflight", "version": 1,
            "checks": checks, "passed": row["passed"],
            "deployment_authorized": False, "rollback_tested": False}

def run(env):
    host = env.get("HOMELAB_MCP_PREFLIGHT_HOST", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", host) or ".." in host:
        raise ValueError("Invalid host")
    public = env.get("HOMELAB_MCP_PREFLIGHT_HOST_KEY", "")
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{40,100}={0,2}", public):
        raise ValueError("Missing pinned host key")
    encoded = env.get("HOMELAB_MCP_PREFLIGHT_KEY_B64", "")
    if not 1 <= len(encoded) <= 16384:
        raise ValueError("Missing key")
    key = base64.b64decode(encoded, validate=True)
    if not key.startswith(b"-----BEGIN OPENSSH PRIVATE KEY-----\n") or not key.rstrip().endswith(b"-----END OPENSSH PRIVATE KEY-----"):
        raise ValueError("Invalid key")
    with tempfile.TemporaryDirectory(prefix="mcp-preflight-") as tmp:
        private = Path(tmp) / "identity"
        fd = os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key)
        known = Path(tmp) / "known_hosts"
        known.write_text(host + " " + public + "\n")
        command = ["ssh", "-F", "/dev/null", "-T", "-o", "BatchMode=yes",
                   "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
                   "-o", "StrictHostKeyChecking=yes", "-o", "HostKeyAlgorithms=ssh-ed25519",
                   "-o", "GlobalKnownHostsFile=/dev/null", "-o", "UserKnownHostsFile="+str(known),
                   "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no",
                   "-o", "ClearAllForwardings=yes", "-o", "ControlMaster=no",
                   "-o", "ConnectTimeout=10", "-i", str(private), "-l", USER, host, "preflight"]
        p = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, timeout=240, check=False,
                           env={"PATH":"/usr/bin:/bin","LC_ALL":"C"})
    return validate(p.stdout, p.returncode)

if __name__ == "__main__":
    try:
        result = run(os.environ)
    except Exception:
        result = {"workflow":"admin_mcp_host_preflight","version":1,"passed":False,
                  "deployment_authorized":False,"rollback_tested":False,
                  "error":"Restricted preflight unavailable or inconsistent"}
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(0 if result["passed"] else 1)
