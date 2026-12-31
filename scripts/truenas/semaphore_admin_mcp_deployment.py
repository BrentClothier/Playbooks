"""Fixed Semaphore transport for the owner-local approval gate.

No remote approval, arbitrary command, status/finish or automatic retry.
A returned native job ID is not verified deployment completion.
"""
import base64
import binascii
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

USER = "homelab-mcp-deploy"
WORKFLOW = "admin_mcp_host_deployment"


class DiagnosticError(ValueError):
    """Only fixed diagnostic codes, never underlying exception text."""


def ssh_failure_code(raw):
    # Inspect only a bounded prefix and never return remote text.
    msg = raw[:8192].lower()
    if b"bad configuration option" in msg or b"unsupported option" in msg:
        return "SSH_CLIENT_OPTION"
    if b"host key verification failed" in msg or b"remote host identification has changed" in msg:
        return "SSH_HOST_KEY"
    if b"error in libcrypto" in msg or b"invalid format" in msg:
        return "SSH_KEY_FORMAT"
    if b"permission denied" in msg:
        return "SSH_AUTHENTICATION"
    if any(x in msg for x in (b"connection refused",b"connection timed out",b"no route to host",b"could not resolve hostname",b"network is unreachable")):
        return "SSH_CONNECTIVITY"
    return "SSH_EXIT_255"


def request_bytes(env):
    operation = env.get("HOMELAB_MCP_DEPLOY_OPERATION","")
    ident = env.get("HOMELAB_MCP_DEPLOY_PLAN_ID","")
    if operation == "probe" and ident == "":
        return b"probe\n",operation,ident
    if operation == "apply" and re.fullmatch(r"[0-9a-f]{64}",ident):
        return ("apply "+ident+"\n").encode("ascii"),operation,ident
    raise DiagnosticError("REQUEST_ENV")


def validate(raw, returncode, operation, ident):
    if not 0 < len(raw) <= 4096:
        raise ValueError("Unexpected response size")
    row = json.loads(raw)
    if type(row) is not dict:
        raise ValueError("Unexpected response")
    base = {"workflow":WORKFLOW,"deployment_verified":False}
    if operation == "probe" and returncode == 0 and row == {
            "state":"REMOTE_READY","submission_attempted":False} and row["submission_attempted"] is False:
        return {**base,"state":"REMOTE_READY","submission_attempted":False}
    if operation == "apply" and returncode == 0 and set(row) == {
            "state","plan_id","job_id"} and row["state"] == "SUBMITTED" and row["plan_id"] == ident and type(row["job_id"]) is int and row["job_id"] > 0:
        return {**base,"state":"SUBMITTED","job_id":row["job_id"]}
    if operation == "apply" and returncode != 0 and row == {
            "state":"REVIEW_REQUIRED","plan_id":ident}:
        return {**base,"state":"REVIEW_REQUIRED"}
    # Even a blocked or interrupted apply must be reconciled by the owner;
    # never infer absence of native submission from a remote failure.
    raise ValueError("Unexpected or blocked response")


def run(env):
    request, operation, ident = request_bytes(env)
    host = env.get("HOMELAB_MCP_DEPLOY_HOST", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", host) or ".." in host:
        raise DiagnosticError("HOST_ENV")
    public = env.get("HOMELAB_MCP_DEPLOY_HOST_KEY", "")
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{40,100}={0,2}", public):
        raise DiagnosticError("HOST_KEY_ENV")
    encoded = env.get("HOMELAB_MCP_DEPLOY_KEY_B64", "")
    if not 1 <= len(encoded) <= 16384:
        raise DiagnosticError("PRIVATE_KEY_ENV")
    try:
        key = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise DiagnosticError("PRIVATE_KEY_BASE64") from None
    if not key.startswith(b"-----BEGIN OPENSSH PRIVATE KEY-----\n") or not key.rstrip().endswith(b"-----END OPENSSH PRIVATE KEY-----"):
        raise DiagnosticError("PRIVATE_KEY_FORMAT")
    with tempfile.TemporaryDirectory(prefix="mcp-deployment-") as tmp:
        private = Path(tmp) / "identity"
        fd = os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key)
        known = Path(tmp) / "known_hosts"
        known.write_text(host + " " + public + "\n")
        command = ["/usr/bin/ssh", "-F", "/dev/null", "-T", "-o", "BatchMode=yes",
                   "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
                   "-o", "StrictHostKeyChecking=yes", "-o", "HostKeyAlgorithms=ssh-ed25519",
                   "-o", "GlobalKnownHostsFile=/dev/null", "-o", "UserKnownHostsFile="+str(known),
                   "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no",
                   "-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no", "-o", "ForwardX11=no",
                   "-o", "ControlMaster=no", "-o", "ControlPath=none",
                   "-o", "ConnectTimeout=10", "-i", str(private), "-l", USER, host, "admin-mcp-deployment"]
        p = subprocess.run(command, input=request, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=610, check=False,
                           env={"PATH":"/usr/bin:/bin","LC_ALL":"C"})
    if p.returncode == 255:
        raise DiagnosticError(ssh_failure_code(p.stderr))
    try:
        return validate(p.stdout, p.returncode, operation, ident)
    except (ValueError, UnicodeError):
        raise DiagnosticError("HOST_RESPONSE" if p.returncode == 0 else "HOST_REJECTED_OR_FAILED") from None

def failure(env, exc):
    if isinstance(exc, DiagnosticError):
        code = str(exc)
    elif isinstance(exc, subprocess.TimeoutExpired):
        code = "SSH_TIMEOUT"
    elif isinstance(exc, FileNotFoundError):
        code = "CLIENT_FILE_UNAVAILABLE"
    elif isinstance(exc, OSError):
        code = "CLIENT_OS_ERROR"
    else:
        code = "CLIENT_ERROR"
    return {"workflow":WORKFLOW,"deployment_verified":False,
            "state":"REVIEW_REQUIRED" if env.get("HOMELAB_MCP_DEPLOY_OPERATION") == "apply" else "BLOCKED",
            "diagnostic":code}


if __name__ == "__main__":
    try:
        if len(sys.argv) != 1:
            raise DiagnosticError("ARGUMENTS_REJECTED")
        result = run(os.environ)
    except Exception as exc:
        result = failure(os.environ, exc)
    print(json.dumps(result,sort_keys=True))
    raise SystemExit(0 if result["state"] in {"REMOTE_READY","SUBMITTED"} else 1)
