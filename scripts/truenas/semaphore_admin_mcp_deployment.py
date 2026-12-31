"""Fixed Semaphore transport for the owner-local approval gate.

No remote approval, arbitrary command, status/finish or automatic retry.
A returned native job ID is not verified deployment completion.
"""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

USER = "homelab-mcp-deploy"
WORKFLOW = "admin_mcp_host_deployment"


def request_bytes(env):
    operation = env.get("HOMELAB_MCP_DEPLOY_OPERATION","")
    ident = env.get("HOMELAB_MCP_DEPLOY_PLAN_ID","")
    if operation == "probe" and ident == "":
        return b"probe\n",operation,ident
    if operation == "apply" and re.fullmatch(r"[0-9a-f]{64}",ident):
        return ("apply "+ident+"\n").encode("ascii"),operation,ident
    raise ValueError("Invalid deployment request")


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
        raise ValueError("Invalid host")
    public = env.get("HOMELAB_MCP_DEPLOY_HOST_KEY", "")
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{40,100}={0,2}", public):
        raise ValueError("Missing pinned host key")
    encoded = env.get("HOMELAB_MCP_DEPLOY_KEY_B64", "")
    if not 1 <= len(encoded) <= 16384:
        raise ValueError("Missing key")
    key = base64.b64decode(encoded, validate=True)
    if not key.startswith(b"-----BEGIN OPENSSH PRIVATE KEY-----\n") or not key.rstrip().endswith(b"-----END OPENSSH PRIVATE KEY-----"):
        raise ValueError("Invalid key")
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
                           stderr=subprocess.DEVNULL, timeout=610, check=False,
                           env={"PATH":"/usr/bin:/bin","LC_ALL":"C"})
    return validate(p.stdout, p.returncode, operation, ident)

if __name__ == "__main__":
    try:
        if len(sys.argv) != 1:
            raise ValueError("Arguments not supported")
        result = run(os.environ)
    except Exception:
        result = {"workflow":WORKFLOW,"deployment_verified":False,
                  "state":"REVIEW_REQUIRED" if os.environ.get("HOMELAB_MCP_DEPLOY_OPERATION") == "apply" else "BLOCKED"}
    print(json.dumps(result,sort_keys=True))
    raise SystemExit(0 if result["state"] in {"REMOTE_READY","SUBMITTED"} else 1)
