#!/usr/bin/env python3
"""Owner-local deployment candidate; not installed or authorized for SSH.

All writes are fixed to the administrative app and require local root approval.
No caller-supplied paths, arbitrary RPC, credentials or shell execution.
Live schema, storage boundaries and native job representation must be
commissioned before any actual update. Run with Python isolated mode.
"""
import base64
import datetime as dt
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = Path("/mnt/Backup/system/admin-mcp-deployment")
PRIVATE = Path("/mnt/NVMe/appdata/homelab-mcp/private")
MID = "/usr/bin/midclt"
ENV = {"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LC_ALL":"C"}
MAX = 2 * 1024 * 1024
MODULES = ("admin_mcp_host_execution.py", "admin_mcp_deployment_policy.py",
           "admin_mcp_deployment_adapter.py", "admin_mcp_preflight.py")


def gate(value):
    if not value:
        raise ValueError("Host execution gate rejected")


def rpc(method, *args):
    # Used only by fixed internal call sites below; never expose this interface.
    p = subprocess.run([MID, "call", method, *[json.dumps(a) for a in args]],
                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, env=ENV, timeout=10, check=False)
    gate(p.returncode == 0 and 0 < len(p.stdout) <= MAX)
    if method == "system.version" and not args:
        # midclt prints scalar strings without JSON quoting on TrueNAS 27.0.1.
        # Accept only a bounded, stable TrueNAS release string for this RPC.
        gate(len(p.stdout) <= 128)
        try:
            version = json.loads(p.stdout)
        except json.JSONDecodeError:
            version = p.stdout.decode("ascii").rstrip("\r\n")
        gate(isinstance(version, str) and
             re.fullmatch(r"TrueNAS-[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}", version) is not None)
        return version
    return json.loads(p.stdout)


def protected(path, directory, private=False, mount=None):
    """Fail closed on symlinks, nontrivial ACLs, or writable ancestry."""
    path = Path(path)
    gate(path.is_absolute() and ".." not in path.parts)
    for parent in reversed(path.parents):
        s = parent.lstat()
        gate(stat.S_ISDIR(s.st_mode) and s.st_uid == 0 and s.st_gid == 0
             and not s.st_mode & 0o022)
        # Native ACL verification of ZFS ancestry, plus mode and no symlinks.
        if parent == Path("/mnt") or Path("/mnt") in parent.parents:
            a = rpc("filesystem.getacl", str(parent), False, False)
            gate(a.get("path") == str(parent) and a.get("uid") == 0
                 and a.get("gid") == 0 and a.get("trivial") is True)
    s = path.lstat()
    gate((stat.S_ISDIR(s.st_mode) if directory else
          stat.S_ISREG(s.st_mode) and s.st_nlink == 1)
         and s.st_uid == 0 and s.st_gid == 0 and not s.st_mode & 0o022)
    if private:
        gate(stat.S_IMODE(s.st_mode) == (0o700 if directory else 0o600))
    a = rpc("filesystem.getacl", str(path), False, False)
    gate(a.get("path") == str(path) and a.get("uid") == 0
         and a.get("gid") == 0 and a.get("trivial") is True)
    meta = rpc("filesystem.stat", str(path))
    gate(meta.get("realpath") == str(path) and meta.get("uid") == 0
         and meta.get("gid") == 0 and meta.get("is_ctldir") is False
         and type(meta.get("mount_id")) is int)
    if mount is not None:
        gate(meta["mount_id"] == mount)
    return meta


def dataset_mount(dataset, path):
    rows = rpc("pool.dataset.query", [["id","=",dataset]],
               {"limit":2,"extra":{"flat":True,"retrieve_user_props":False}})
    gate(type(rows) is list and len(rows) == 1)
    row = rows[0]
    gate(row.get("id") == dataset and row.get("type") == "FILESYSTEM"
         and row.get("locked") is False and row.get("mountpoint") == str(path)
         and row.get("readonly",{}).get("rawvalue") == "off")
    meta = protected(path, True)
    gate(meta.get("is_mountpoint") is True)
    return meta["mount_id"]


def import_inventory(root):
    # The isolated interpreter explicitly imports from this root-only directory.
    # Disallow unexpected packages, bytecode, extension modules and staging files.
    allowed = set(MODULES) | {"approval.json","functional-review.json","credential-reference.json"}
    for path in root.iterdir():
        st = path.lstat()
        if path.name == "receipts":
            gate(stat.S_ISDIR(st.st_mode) and st.st_uid == st.st_gid == 0
                 and stat.S_IMODE(st.st_mode) == 0o700)
            continue
        backup = any(re.fullmatch(re.escape(name)+r"\.pr[0-9]{1,5}",path.name) for name in MODULES)
        gate((path.name in allowed or backup) and stat.S_ISREG(st.st_mode)
             and st.st_nlink == 1 and st.st_uid == st.st_gid == 0
             and stat.S_IMODE(st.st_mode) == 0o600)


def bootstrap():
    gate(os.geteuid() == 0 and sys.flags.isolated and Path(__file__).absolute() == ROOT / MODULES[0])
    mount = dataset_mount("Backup/system", ROOT.parent)
    protected(ROOT, True, True, mount)
    import_inventory(ROOT)
    for name in MODULES:
        protected(ROOT / name, False, True, mount)
    # Explicitly add only the reviewed root-private directory after validating
    # its ancestry, ACLs and mount. No user-controlled import location.
    sys.path.insert(0, str(ROOT))
    sys.dont_write_bytecode = True


if __name__ == "__main__":
    try:
        bootstrap()
    except Exception:
        print('{"state":"BLOCKED","reason":"Host bootstrap not verified"}')
        sys.exit(1)

from admin_mcp_deployment_policy import (APP, EVIDENCE, HEX, IMAGE, integer,
                                         matches, plan_id)
from admin_mcp_deployment_adapter import (Receipts, canonical, fingerprint,
                                          update_payload, TUNNEL)
import admin_mcp_preflight as pre


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def read_private(path, mount, limit):
    before = protected(path, False, True, mount)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        s = os.fstat(f.fileno())
        gate(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == 0
             and s.st_gid == 0 and stat.S_IMODE(s.st_mode) == 0o600)
        raw = f.read(limit + 1)
        after = os.fstat(f.fileno())
        gate(0 < len(raw) <= limit and
             (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns) ==
             (after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns))
    again = protected(path, False, True, mount)
    gate(before["inode"] == again["inode"] == s.st_ino
         and before["mtime"] == again["mtime"] and before["ctime"] == again["ctime"])
    return raw


DEPLOY_USER = "homelab-mcp-deploy"
DEPLOY_HOME = Path("/mnt/NVMe/homes/homelab-mcp-deploy")
DEPLOY_UID = 3008
DEPLOY_COMMAND = ("/usr/bin/timeout -k 5s 600s /usr/bin/python3 -I "
                  "/mnt/Backup/system/admin-mcp-deployment/admin_mcp_host_execution.py remote-request")
KEY_PREFIX = 'restrict,command="/usr/bin/sudo -n '+DEPLOY_COMMAND+'" '
STARTUP_FILES = {".bashrc",".bash_logout",".profile"}
SSH_POLICY = {
    "pubkeyauthentication":"yes","passwordauthentication":"no",
    "kbdinteractiveauthentication":"no","hostbasedauthentication":"no",
    "gssapiauthentication":"no","kerberosauthentication":"no",
    "strictmodes":"yes","usedns":"no","forcecommand":"none",
    "trustedusercakeys":"none","authorizedkeyscommand":"none",
    "authorizedkeysfile":".ssh/authorized_keys .ssh/authorized_keys2",
    "authenticationmethods":"any","permituserenvironment":"no",
    "chrootdirectory":"none",
}


def reference_key(ref):
    gate(type(ref) is dict and set(ref) == {
        "public_key","fingerprint","peer_address","local_address"})
    public = ref["public_key"]
    gate(isinstance(public,str) and re.fullmatch(
        r"ssh-ed25519 [A-Za-z0-9+/]{68} semaphore-admin-mcp-deployment",public) is not None)
    blob = base64.b64decode(public.split()[1],validate=True)
    gate(len(blob) == 51 and blob.startswith(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"))
    fp = "SHA256:"+base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")
    gate(ref["fingerprint"] == fp)
    for field in ("peer_address","local_address"):
        value = ref[field]
        gate(isinstance(value,str) and str(ipaddress.IPv4Address(value)) == value
             and not ipaddress.IPv4Address(value).is_unspecified
             and not ipaddress.IPv4Address(value).is_multicast)
    return (KEY_PREFIX+public+"\n").encode("ascii")


def credential_path(path, directory, gid, mode, mount):
    # Ancestors are checked separately in order, including the root-owned
    # home and .ssh with the dedicated service GID for read/traverse only.
    st = path.lstat()
    gate((stat.S_ISDIR(st.st_mode) if directory else
          stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
         and st.st_uid == 0 and st.st_gid == gid and stat.S_IMODE(st.st_mode) == mode)
    a = rpc("filesystem.getacl",str(path),False,False)
    gate(a.get("path") == str(path) and a.get("uid") == 0
         and a.get("gid") == gid and a.get("trivial") is True)
    meta = rpc("filesystem.stat",str(path))
    gate(meta.get("realpath") == str(path) and meta.get("uid") == 0
         and meta.get("gid") == gid and meta.get("is_ctldir") is False
         and meta.get("mount_id") == mount and meta.get("inode") == st.st_ino)
    return st


def credential_key(expected):
    parent = protected(DEPLOY_HOME.parent,True)
    mount = parent["mount_id"]
    ssh = DEPLOY_HOME/".ssh"
    key = ssh/"authorized_keys"
    credential_path(DEPLOY_HOME,True,DEPLOY_UID,0o750,mount)
    gate({p.name for p in DEPLOY_HOME.iterdir()} == STARTUP_FILES | {".ssh"})
    for name in sorted(STARTUP_FILES):
        credential_path(DEPLOY_HOME/name,False,0,0o644,mount)
    credential_path(ssh,True,DEPLOY_UID,0o750,mount)
    gate({p.name for p in ssh.iterdir()} == {"authorized_keys"})
    st = credential_path(key,False,DEPLOY_UID,0o640,mount)
    with os.fdopen(os.open(key,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        actual = f.read(4097)
        current = os.fstat(f.fileno())
    def identity(s):
        return (s.st_dev,s.st_ino,s.st_uid,s.st_gid,s.st_mode,s.st_nlink,
                s.st_size,s.st_mtime_ns,s.st_ctime_ns)
    gate(actual == expected and identity(st) == identity(current) == identity(key.lstat()))


def command_text(argv):
    p = subprocess.run(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL,env=ENV,timeout=10,check=False)
    gate(p.returncode == 0 and 0 < len(p.stdout) <= 65536)
    return p.stdout.decode("ascii")


def validate_ssh_policy(text):
    values = {}
    for line in text.splitlines():
        parts = line.split(None,1)
        gate(len(parts) == 2)
        k,v = parts
        if k in SSH_POLICY:
            gate(k not in values)
            values[k] = v
        elif k == "acceptenv":
            # Never accept client shell startup, loader or Python variables.
            gate(all(re.fullmatch(r"LANG|LANGUAGE|LC_\*|LC_[A-Z_]+",x) for x in v.split()))
        elif k == "setenv":
            gate(v in {"none","LC_ALL=C.UTF-8"})
    gate(values == SSH_POLICY)


def validate_sudo(text):
    # One exact effective NOPASSWD command, no wildcard, additional commands,
    # SETENV or alternate privilege rule. Ignore host display name only.
    marker = re.search(r"(?m)^User "+re.escape(DEPLOY_USER)+r" may run the following commands on [^\r\n]+:\s*$",text)
    gate(marker is not None)
    gate(" ".join(text[marker.end():].split()) == "(ALL) NOPASSWD: "+DEPLOY_COMMAND)
    # Only the previously observed explicit matching defaults. Unknown
    # defaults (including environment preservation) require owner review.
    prefix = text[:marker.start()].strip()
    gate(re.fullmatch(r"Matching Defaults entries for "+re.escape(DEPLOY_USER)+
         r" on [^\r\n]+:\s+syslog_goodpri=debug, secure_path=/sbin\\:/bin\\:/usr/sbin\\:/usr/bin\\:/usr/local/sbin\\:/usr/local/bin",prefix) is not None)


class CredentialError(ValueError):
    """Fixed stage code only; never expose underlying exception or values."""


def credential_check(mount):
    stage = "CREDENTIAL_REFERENCE"
    try:
        stage = "CREDENTIAL_REFERENCE"
        ref = json.loads(read_private(ROOT/"credential-reference.json",mount,8192))
        expected = reference_key(ref)
        stage = "CREDENTIAL_NSS"
        entry = pwd.getpwnam(DEPLOY_USER)
        gate(entry.pw_uid == entry.pw_gid == DEPLOY_UID and entry.pw_dir == str(DEPLOY_HOME)
             and entry.pw_shell == "/usr/bin/bash"
             and set(os.getgrouplist(DEPLOY_USER,entry.pw_gid)) == {DEPLOY_UID})
        stage = "CREDENTIAL_NATIVE_ACCOUNT"
        rows = rpc("user.query",[["username","=",DEPLOY_USER]],{"limit":2})
        gate(type(rows) is list and len(rows) == 1)
        row = rows[0]
        gate(row.get("username") == DEPLOY_USER and row.get("uid") == DEPLOY_UID
             and row.get("home") == str(DEPLOY_HOME) and row.get("shell") == "/usr/bin/bash"
             and row.get("password_disabled") is True and row.get("ssh_password_enabled") is False
             and row.get("locked") is False and row.get("sudo_commands") == []
             and row.get("sudo_commands_nopasswd") == [DEPLOY_COMMAND]
             and row.get("sshpubkey") == expected.decode("ascii").strip())
        gate(row.get("roles",[]) == [] and row.get("groups") == [])
        stage = "CREDENTIAL_PASSWORD"
        status = command_text(["/usr/bin/passwd","-S",DEPLOY_USER]).split()
        gate(len(status) >= 2 and status[:2] == [DEPLOY_USER,"L"])
        stage = "CREDENTIAL_FILESYSTEM"
        credential_key(expected)
        stage = "CREDENTIAL_SUDO"
        validate_sudo(command_text(["/usr/bin/sudo","-n","-l","-U",DEPLOY_USER]))
        stage = "CREDENTIAL_SSH_POLICY"
        # The owner records the peer observed during successful commissioning.
        # Evaluate on-disk effective configuration for loopback and that peer;
        # this is not exhaustive Match-rule or running-daemon attestation.
        for peer,local in (("127.0.0.1","127.0.0.1"),(ref["peer_address"],ref["local_address"])):
            context = f"user={DEPLOY_USER},host={peer},addr={peer},laddr={local},lport=22"
            validate_ssh_policy(command_text(["/usr/sbin/sshd","-T","-C",context]))
        stage = "CREDENTIAL_REFERENCE_CHANGED"
        gate(json.loads(read_private(ROOT/"credential-reference.json",mount,8192)) == ref)
    except Exception:
        raise CredentialError(stage) from None


def private_paths(config):
    paths = []
    for service in (APP, TUNNEL):
        entries = config["services"][service].get("env_file")
        if isinstance(entries, str):
            entries = [entries]
        gate(type(entries) is list and len(entries) == 1)
        entry = entries[0]
        if type(entry) is dict:
            gate(set(entry) <= {"path","format","required"}
                 and entry.get("required", True) is True)
            entry = entry.get("path")
        gate(isinstance(entry,str) and "$" not in entry)
        p = Path(entry)
        gate(p.parent == PRIVATE and re.fullmatch(r"[A-Za-z0-9_.-]+",p.name)
             and str(p) == entry and p.name not in (".",".."))
        paths.append(p)
    gate(len(set(paths)) == 2)
    return paths


def private_hash(config):
    mount = dataset_mount("NVMe/appdata/homelab-mcp/private", PRIVATE)
    entries = []
    for path in private_paths(config):
        before = protected(path,False,True,mount)
        content_hash = hashlib.sha256(read_private(path,mount,65536)).hexdigest()
        after = protected(path,False,True,mount)
        keys = ("inode","mount_id","size","mtime","ctime")
        identity = [before[k] for k in keys]
        gate(identity == [after[k] for k in keys])
        entries.append([str(path),identity,content_hash])
    return digest(entries)


def image_id(ref):
    gate(matches(IMAGE, ref))
    rows = pre.read_json(pre.DOCKER + ["image","inspect",ref])
    gate(type(rows) is list and len(rows) == 1 and ref in (rows[0].get("RepoDigests") or []))
    ident = rows[0].get("Id")
    gate(isinstance(ident,str) and ident.startswith("sha256:") and matches(HEX,ident[7:]))
    return ident[7:]


def observe():
    gate(pre.collect()["passed"] is True)
    app = pre.app_read()
    refs = pre.config_refs(app)
    ids = pre.runtime(app,refs)
    settings = {}
    for name in (APP,TUNNEL):
        row = pre.one(pre.read_json(pre.DOCKER + ["inspect",ids[name][0]]),"Id",ids[name][0])
        env = row["Config"]["Env"]
        gate(type(env) is list and all(isinstance(v,str) for v in env))
        gate(len({v.split("=",1)[0] for v in env}) == len(env))
        settings[name] = [sorted(env),row["HostConfig"],row["Mounts"],
                          sorted(row["NetworkSettings"]["Networks"])]
    private = private_hash(app["config"])
    gate(pre.app_read()["config"] == app["config"]
         and pre.runtime(pre.app_read(),refs) == ids
         and private_hash(app["config"]) == private)
    actual_id = image_id(refs[APP])
    gate(ids[APP][1] == "sha256:"+actual_id)
    return {"config":app["config"],"current_image":refs[APP],
            "private_hash":private,"runtime_settings_hash":digest(settings),
            "runtime_fingerprint":digest(ids),"current_image_id":actual_id}


def baseline(obs):
    return fingerprint(obs["config"],obs["private_hash"],
                       digest([obs["runtime_fingerprint"],obs["runtime_settings_hash"]]))


def native_submit(payload):
    # Fixed native API, JSON through stdin rather than process argv.
    gate(type(payload) is list and len(payload) == 2 and payload[0] == APP
         and set(payload[1]) == {"custom_compose_config"})
    p = subprocess.run([MID,"call","app.update",json.dumps(APP),"-"],
                       input=canonical(payload[1]),stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL,env=ENV,timeout=30,check=False)
    gate(p.returncode == 0 and 0 < len(p.stdout) <= 128)
    job = json.loads(p.stdout)
    gate(integer(job))
    return job


def timestamp(value):
    if type(value) is dict and set(value) == {"$date"} and type(value["$date"]) in (int,float):
        return value["$date"] / 1000
    gate(isinstance(value,str))
    t = dt.datetime.fromisoformat(value.replace("Z","+00:00"))
    gate(t.tzinfo is not None)
    return t.timestamp()


def job_argument_evidence(update, binding):
    gate(type(update) is dict and "custom_compose_config" in update)
    config = update["custom_compose_config"]
    if type(config) is dict:
        gate(set(update) <= {"custom_compose_config","custom_compose_config_string","values"}
             and update.get("custom_compose_config_string","") == ""
             and update.get("values",{}) == {})
        gate(digest(config) == binding["target_config_hash"])
        return "EXACT_CONFIG_HASH"
    # Installed 27.0.1 masks structured Compose with an all-asterisk string.
    # This is not proof of the submitted payload. Require the exact field
    # set, a locally bound job ID and independent resulting configuration.
    gate(set(update) == {"custom_compose_config"} and isinstance(config,str)
         and re.fullmatch(r"\*{1,128}",config) is not None)
    return "MASKED_CONFIG"


def job_state(row, receipt, now):
    gate(type(row) is dict and type(row.get("id")) is int
         and row["id"] == receipt["job_id"] and row.get("method") == "app.update")
    b = receipt["binding"]
    gate(type(b) is dict and integer(b.get("job_floor"))
         and row["id"] > b["job_floor"])
    args = row.get("arguments")
    gate(type(args) is list and len(args) == 2 and args[0] == APP and type(args[1]) is dict)
    job_argument_evidence(args[1],b)
    state = row.get("state")
    gate(state in {"WAITING","RUNNING","SUCCESS","FAILED","ABORTED"})
    if state == "WAITING" and row.get("time_started") is None:
        return state
    started = timestamp(row["time_started"])
    gate(b["submitted_at"] <= started <= now)
    if state in {"SUCCESS","FAILED","ABORTED"}:
        gate(started <= timestamp(row["time_finished"]) <= now)
    return state


def target_matches(obs, receipt):
    b = receipt["binding"]
    return (obs["current_image"] == receipt["plan"]["target_image"]
            and obs["current_image_id"] == b["target_image_id"]
            and digest(obs["config"]) == b["target_config_hash"]
            and obs["private_hash"] == b["private_hash"]
            and obs["runtime_settings_hash"] == b["runtime_settings_hash"])


def local_json(name, mount):
    gate(name in {"approval.json","functional-review.json"})
    return json.loads(read_private(ROOT / name,mount,65536))


def inspect_receipts(mount):
    root = ROOT / "receipts"
    protected(root,True,True,mount)
    for path in root.iterdir():
        protected(path,False,True,mount)
    return Receipts(root)


def apply(mount, expected_plan_id=None):
    store = inspect_receipts(mount)
    with store.locked() as recs:
        local = local_json("approval.json",mount)
        gate(type(local) is dict and set(local) == {"plan","approval","owner_review","native_version","native_contract_reviewed"})
        gate(local["native_version"] == rpc("system.version") and local["native_contract_reviewed"] is True)
        plan = local["plan"]
        ident = plan_id(plan)
        # Remote requests cannot select a different locally approved plan.
        if expected_plan_id is not None:
            gate(matches(HEX,expected_plan_id) and expected_plan_id == ident)
        review = local["owner_review"]
        required = EVIDENCE - {"host_preflight","candidate_cached","prior_image_cached"}
        gate(type(review) is dict and set(review) == required and all(v is True for v in review.values()))
        credential_check(mount)
        obs = observe()
        payload = update_payload(obs["config"],plan)
        target = image_id(plan["target_image"])
        gate(target != obs["current_image_id"] and image_id(plan["current_image"]) == obs["current_image_id"])
        active = rpc("core.get_jobs",[["method","=","app.update"],["state","in",["RUNNING","WAITING"]]],{"limit":2})
        gate(active == [])
        # Final baseline/approval recheck under the same receipt lock.
        after = observe()
        gate(baseline(after) == baseline(obs) == plan["baseline_fingerprint"]
             and local_json("approval.json",mount) == local)
        gate(rpc("core.get_jobs",[["method","=","app.update"],["state","in",["RUNNING","WAITING"]]],{"limit":2}) == [])
        credential_check(mount)
        evidence = {**review,"host_preflight":True,"candidate_cached":True,"prior_image_cached":True}
        latest = rpc("core.get_jobs",[],{"limit":1,"order_by":["-id"]})
        gate(type(latest) is list and len(latest) == 1
             and type(latest[0]) is dict and integer(latest[0].get("id")))
        now = int(time.time())
        binding = {"submitted_at":now,"job_floor":latest[0]["id"],"target_config_hash":digest(payload[1]["custom_compose_config"]),
                   "private_hash":obs["private_hash"],"runtime_settings_hash":obs["runtime_settings_hash"],
                   "target_image_id":target}
        recs.begin(plan,local["approval"],evidence,baseline(after),now,binding=binding)
        try:
            gate(int(time.time()) < plan["expires_at"])
            # Only one attempt. If receipt advancement fails, PENDING fences
            # later submissions; the owner must reconcile native job history.
            gate(digest(payload[1]["custom_compose_config"]) == binding["target_config_hash"])
            job = native_submit(payload)
            gate(job > binding["job_floor"])
            row = recs.transition(ident,"job_recorded",job)
        except Exception:
            # Do not overwrite uncertain durable state or retry native writes.
            return {"state":"REVIEW_REQUIRED","plan_id":ident}
        return {"state":row["state"],"plan_id":ident,"job_id":job}


def status(mount, ident, finish=False):
    gate(matches(HEX, ident))
    store = inspect_receipts(mount)
    with store.locked() as recs:
        rec = recs.read(ident)
        if rec["state"] not in {"SUBMITTED","VERIFY_REQUIRED"}:
            return {"state":rec["state"],"plan_id":ident,"job_id":rec["job_id"]}
        try:
            rows = rpc("core.get_jobs",[["id","=",rec["job_id"]]],{"limit":2})
            gate(type(rows) is list and len(rows) == 1)
            job = job_state(rows[0],rec,time.time())
            argument_evidence = job_argument_evidence(rows[0]["arguments"][1],rec["binding"])
            if job in {"WAITING","RUNNING"}:
                gate(rec["state"] == "SUBMITTED")
                return {"state":"SUBMITTED","plan_id":ident,"job_id":rec["job_id"],"job_state":job,"job_argument_evidence":argument_evidence}
            gate(job == "SUCCESS")
            obs = observe()
            gate(target_matches(obs,rec))
            if rec["state"] == "SUBMITTED":
                rec = recs.transition(ident,"job_success")
        except Exception:
            # Job identity or target evidence unavailable: fail closed.
            recs.transition(ident,"uncertain")
            return {"state":"REVIEW_REQUIRED","plan_id":ident,"job_id":rec["job_id"]}
        runtime = obs["runtime_fingerprint"]
        if finish:
            # This file is owner-created after testing the actual connectors
            # outside this helper; a remote client cannot assert review.
            review = local_json("functional-review.json",mount)
            gate(type(review) is dict and set(review) == {"plan_id","job_id","runtime_fingerprint",
                "reviewed_at","admin_connector","pctx_connector","unaffected_services"})
            gate(review["plan_id"] == ident and review["job_id"] == rec["job_id"]
                 and review["runtime_fingerprint"] == runtime
                 and integer(review["reviewed_at"])
                 and timestamp(rows[0]["time_finished"]) <= review["reviewed_at"] <= time.time()
                 and time.time()-review["reviewed_at"] <= 900
                 and all(review[k] is True for k in ("admin_connector","pctx_connector","unaffected_services")))
            final = observe()
            gate(final["runtime_fingerprint"] == runtime and target_matches(final,rec))
            rec = recs.transition(ident,"functional_review_passed")
        return {"state":rec["state"],"plan_id":ident,"job_id":rec["job_id"],
                "runtime_fingerprint":runtime,"native_job_verified":True,
                "job_argument_evidence":argument_evidence,
                "target_config_verified":True}



def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def owner_save(path, raw, mount, limit):
    # Exclusive creation; never overwrite evidence. All callers use fixed
    # root-private paths on the verified dataset.
    gate(0 < len(raw) <= limit)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                           os.O_NOFOLLOW, 0o600), "wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    gate(read_private(path, mount, limit) == raw)
    sync_dir(path.parent)


def owner_confirm(phrase):
    # A local controlling terminal, never stdin or the remote SSH protocol.
    with open("/dev/tty", "r") as tty:
        gate(tty.isatty())
        print("Type "+phrase+" to confirm: ", end="", flush=True)
        gate(tty.readline(128).rstrip("\r\n") == phrase)


def no_active_updates():
    gate(rpc("core.get_jobs", [["method","=","app.update"],
         ["state","in",["RUNNING","WAITING"]]], {"limit":2}) == [])


def owner_previous(recs, mount, obs):
    # All prior receipts must be complete; select latest native job, not a
    # caller-supplied receipt. An unused/expired approval or interrupted
    # archival is intentionally blocked for explicit owner reconciliation.
    rows = []
    for path in (ROOT / "receipts").iterdir():
        if path.name != ".lock":
            gate(re.fullmatch(r"[0-9a-f]{64}\.json", path.name) is not None)
            row = recs.read(path.name[:-5])
            gate(row["state"] == "COMPLETE" and row["binding"] is not None)
            rows.append(row)
    if not rows:
        gate(not os.path.lexists(ROOT / "approval.json")
             and not os.path.lexists(ROOT / "functional-review.json"))
        return None
    gate(len({row["job_id"] for row in rows}) == len(rows))
    previous = max(rows, key=lambda row: row["job_id"])
    local = local_json("approval.json", mount)
    review = local_json("functional-review.json", mount)
    gate(local["plan"] == previous["plan"]
         and local["approval"]["plan_id"] == previous["plan_id"]
         and review["plan_id"] == previous["plan_id"]
         and review["job_id"] == previous["job_id"]
         and all(review[k] is True for k in
                 ("admin_connector","pctx_connector","unaffected_services"))
         and target_matches(obs, previous))
    return previous


def owner_plan(obs, operation, target, commit, run, now, previous):
    prior = None
    if operation == "rollback":
        gate(previous is not None and previous["state"] == "COMPLETE"
             and previous["plan"]["current_image"] == target
             and previous["plan"]["target_image"] == obs["current_image"])
        prior = previous["plan_id"]
    plan = {"version":1, "app":APP, "current_image":obs["current_image"],
            "target_image":target, "release_commit":commit, "workflow_run":run,
            "baseline_fingerprint":baseline(obs), "issued_at":now,
            "expires_at":now+900, "operation":operation, "prior_receipt":prior}
    plan_id(plan)
    update_payload(obs["config"], plan)
    return plan


def owner_prepare(mount, operation, target, commit, run):
    gate(operation in {"deploy","rollback"} and matches(IMAGE,target)
         and re.fullmatch(r"[0-9a-f]{40}",commit) is not None
         and integer(run))
    credential_check(mount)
    with inspect_receipts(mount).locked() as recs:
        obs = observe()
        previous = owner_previous(recs, mount, obs)
        target_id = image_id(target)
        gate(image_id(obs["current_image"]) == obs["current_image_id"]
             and target_id != obs["current_image_id"])
        owner_plan(obs, operation, target, commit, run, int(time.time()), previous)
        no_active_updates()
        version = rpc("system.version")
        pm = dataset_mount("NVMe/appdata/homelab-mcp/private", PRIVATE)
        paths = private_paths(obs["config"])
        # Put private inputs in their own subdir to avoid filename collisions
        # with Compose/approval/review. Never add files to the import root.
        bundle = Path(tempfile.mkdtemp(prefix="admin-mcp-owner-recovery-", dir=str(ROOT.parent)))
        protected(bundle, True, True, mount)
        inputs = bundle / "private"
        inputs.mkdir(mode=0o700)
        protected(inputs, True, True, mount)
        owner_save(bundle / "compose.json", canonical(obs["config"]), mount, MAX)
        for path in paths:
            owner_save(inputs / path.name, read_private(path, pm, 65536), mount, 65536)
        prior_files = {}
        if previous is not None:
            for name in ("approval.json","functional-review.json"):
                prior_files[name] = read_private(ROOT / name, mount, 65536)
                owner_save(bundle / name, prior_files[name], mount, 65536)
        sync_dir(bundle)
        sync_dir(ROOT.parent)
        print("Operation:", operation, "\nCurrent image:", obs["current_image"],
              "\nTarget image:", target, "\nRelease commit:", commit,
              "\nMain push workflow run:", run, "\nRecovery bundle:", bundle)
        print("Confirm only after independently verifying the exact successful main push,")
        print("commit-tag registry digest, release changes, native contract, recovery")
        print("bundle and replica, and exclusive maintenance (Semaphore in probe mode).")
        owner_confirm("APPROVE "+operation.upper())
        after = observe()
        gate(baseline(after) == baseline(obs)
             and rpc("system.version") == version
             and image_id(target) == target_id
             and image_id(obs["current_image"]) == obs["current_image_id"])
        gate(owner_previous(recs, mount, after) == previous)
        for path in paths:
            gate(read_private(inputs / path.name, mount, 65536)
                 == read_private(path, pm, 65536))
        gate(read_private(bundle / "compose.json", mount, MAX) == canonical(after["config"]))
        for name, raw in prior_files.items():
            gate(read_private(ROOT / name, mount, 65536) == raw
                 and read_private(bundle / name, mount, 65536) == raw)
        credential_check(mount)
        no_active_updates()
        now = int(time.time())
        plan = owner_plan(after, operation, target, commit, run, now, previous)
        ident = plan_id(plan)
        record = {"plan":plan,"approval":{"plan_id":ident,"approved_at":now},
                  "owner_review":dict.fromkeys(EVIDENCE-{"host_preflight",
                      "candidate_cached","prior_image_cached"},True),
                  "native_version":version,"native_contract_reviewed":True}
        # Stage on the same verified mount outside the import root. Archive
        # already fsynced; interrupted publication blocks rather than replaying.
        staged = bundle / "new-approval.json"
        owner_save(staged, canonical(record), mount, 65536)
        if previous is not None:
            (ROOT / "functional-review.json").unlink()
            sync_dir(ROOT)
        else:
            gate(not os.path.lexists(ROOT / "approval.json"))
        os.replace(staged, ROOT / "approval.json")
        sync_dir(ROOT)
        sync_dir(bundle)
        gate(local_json("approval.json", mount) == record)
        return {"state":"APPROVAL_CREATED","plan_id":ident,
                "expires_at":plan["expires_at"],"submission_attempted":False}


def owner_finish(mount, expected_job):
    gate(integer(expected_job))
    approval = local_json("approval.json", mount)
    ident = plan_id(approval["plan"])
    gate(approval["approval"]["plan_id"] == ident)
    # Check job before calling status, which may advance a receipt.
    with inspect_receipts(mount).locked() as recs:
        row = recs.read(ident)
        gate(row["job_id"] == expected_job)
        if row["state"] == "COMPLETE":
            return {"state":"COMPLETE","job_id":expected_job}
        gate(row["state"] in {"SUBMITTED","VERIFY_REQUIRED"}
             and not os.path.lexists(ROOT / "functional-review.json"))
    result = status(mount, ident)
    if result["state"] != "VERIFY_REQUIRED":
        return {"state":result["state"],"job_id":expected_job}
    gate(result["job_id"] == expected_job and result["native_job_verified"] is True
         and result["target_config_verified"] is True)
    print("Native job and target verified:", expected_job)
    print("Confirm only after fresh successful external administrative and PCTX")
    print("connector tests and review of unaffected services.")
    owner_confirm("CONFIRM REVIEW")
    with inspect_receipts(mount).locked() as recs:
        row = recs.read(ident)
        gate(row["state"] == "VERIFY_REQUIRED" and row["job_id"] == expected_job
             and local_json("approval.json", mount) == approval)
        obs = observe()
        gate(target_matches(obs, row)
             and obs["runtime_fingerprint"] == result["runtime_fingerprint"])
        review = {"plan_id":ident,"job_id":expected_job,
                  "runtime_fingerprint":result["runtime_fingerprint"],
                  "reviewed_at":int(time.time()),"admin_connector":True,
                  "pctx_connector":True,"unaffected_services":True}
        owner_save(ROOT / "functional-review.json", canonical(review), mount, 65536)
    final = status(mount, ident, finish=True)
    return {"state":final["state"],"job_id":expected_job}



# Fixed public repository and workflow. No GitHub token, arbitrary URL,
# workflow dispatch, external runner or remote command is introduced.
RELEASE_REPO = "BrentClothier/Playbooks"
RELEASE_WORKFLOW = 364625234
RELEASE_IMAGE = "ghcr.io/brentclothier/homelab-mcp"


class NoReleaseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def release_json(route):
    gate(re.fullmatch(r"/(?:pulls/[1-9][0-9]{0,9}|actions/runs/[1-9][0-9]{0,18}(?:/jobs\?per_page=100)?)", route))
    url = "https://api.github.com/repos/" + RELEASE_REPO + route
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoReleaseRedirect())
    req = urllib.request.Request(url, headers={"Accept":"application/vnd.github+json",
        "User-Agent":"homelab-owner-release", "X-GitHub-Api-Version":"2022-11-28"})
    with opener.open(req, timeout=15) as response:
        gate(response.status == 200 and response.geturl() == url)
        raw = response.read(MAX + 1)
    gate(0 < len(raw) <= MAX)
    data = json.loads(raw)
    gate(type(data) is dict)
    return data


def release_evidence(pr, commit, run):
    gate(integer(pr) and pr <= 9999999999 and integer(run) and run <= 9999999999999999999
         and re.fullmatch(r"[0-9a-f]{40}", commit) is not None)
    pull = release_json(f"/pulls/{pr}")
    gate(pull.get("number") == pr and pull.get("merged") is True
         and pull.get("state") == "closed" and pull.get("merge_commit_sha") == commit
         and pull.get("base", {}).get("ref") == "main"
         and pull.get("base", {}).get("repo", {}).get("full_name") == RELEASE_REPO)
    build = release_json(f"/actions/runs/{run}")
    gate(build.get("id") == run and build.get("workflow_id") == RELEASE_WORKFLOW
         and build.get("name") == "Build HomeLab MCP image"
         and build.get("head_sha") == commit and build.get("head_branch") == "main"
         and build.get("event") == "push" and build.get("status") == "completed"
         and build.get("conclusion") == "success"
         and build.get("repository", {}).get("full_name") == RELEASE_REPO
         and build.get("head_repository", {}).get("full_name") == RELEASE_REPO)
    jobs = release_json(f"/actions/runs/{run}/jobs?per_page=100")
    rows = jobs.get("jobs")
    gate(type(rows) is list and len(rows) == jobs.get("total_count") == 2
         and all(type(row) is dict for row in rows)
         and {row.get("name") for row in rows} == {"test","build-and-push"}
         and all(row.get("run_id") == run and row.get("head_sha") == commit
                 and row.get("status") == "completed" and row.get("conclusion") == "success"
                 for row in rows))
    publish = next(row for row in rows if row["name"] == "build-and-push")
    steps = publish.get("steps")
    gate(type(steps) is list and all(type(step) is dict for step in steps))
    matching = [step for step in steps if step.get("name") == "Build and publish HomeLab MCP"]
    gate(len(matching) == 1 and matching[0].get("status") == "completed"
         and matching[0].get("conclusion") == "success")


def stage_release(commit, target):
    gate(re.fullmatch(r"[0-9a-f]{40}", commit) is not None and matches(IMAGE,target))
    tag = RELEASE_IMAGE + ":" + commit
    # Pull the exact immutable-by-convention commit tag, then require the
    # separately reviewed CI manifest digest; a changed tag cannot authorize
    # a different image. No latest tag, shell, prune or app mutation.
    p = subprocess.run(pre.DOCKER + ["pull",tag], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       env=ENV, timeout=300, check=False)
    gate(p.returncode == 0)
    rows = pre.read_json(pre.DOCKER + ["image","inspect",tag])
    gate(type(rows) is list and len(rows) == 1 and type(rows[0]) is dict
         and target in (rows[0].get("RepoDigests") or []))
    gate(rows[0].get("Id") == "sha256:" + image_id(target))


def owner_release(mount, pr, commit, run, target):
    # Only the local root CLI can reach this entry point. The restricted
    # Semaphore credential keeps its original exact probe/apply protocol.
    gate(matches(IMAGE,target))
    with open("/dev/tty","r") as tty:
        gate(tty.isatty())
    release_evidence(pr,commit,run)
    credential_check(mount)
    with inspect_receipts(mount).locked() as recs:
        obs = observe()
        owner_previous(recs,mount,obs)
        gate(image_id(obs["current_image"]) == obs["current_image_id"]
             and obs["current_image"] != target)
        no_active_updates()
    stage_release(commit,target)
    print("Exact main push and publication step verified; candidate tag and reviewed digest matched.",flush=True)
    # Existing local confirmation, recovery capture, recheck and durable
    # approval remain the single deployment authorization boundary.
    prepared = owner_prepare(mount,"deploy",target,commit,run)
    gate(prepared.get("state") == "APPROVAL_CREATED"
         and matches(HEX,prepared.get("plan_id"))
         and prepared.get("submission_attempted") is False)
    ident = prepared["plan_id"]
    # Local independent initiation: no environment or plan ID handoff.
    # Existing apply rechecks exact approval under the receipt lock.
    result = apply(mount,expected_plan_id=ident)
    gate(result.get("plan_id") == ident)
    # Never retry a submission. Poll only the bound receipt, then leave
    # independent external connector review to the existing owner-finish.
    for _ in range(12):
        if result.get("state") != "SUBMITTED":
            break
        result = status(mount,ident)
        if result.get("state") == "SUBMITTED":
            time.sleep(5)
    return {key:result[key] for key in ("state","job_id","job_state",
            "native_job_verified","target_config_verified") if key in result}



def owner_release_review(mount, pr, commit, run, target):
    """One local invocation; keep independent external review mandatory."""
    result = owner_release(mount, pr, commit, run, target)
    if result.get("state") != "VERIFY_REQUIRED":
        return result
    gate(integer(result.get("job_id")) and result.get("native_job_verified") is True
         and result.get("target_config_verified") is True)
    # No extra paste or native submission. Do not manufacture external review:
    # the owner obtains actual connector checks before acknowledging the
    # existing owner-finish prompt. Interrupting leaves the same durable receipt.
    print(json.dumps(result, sort_keys=True), flush=True)
    print("Obtain fresh independent admin/PCTX and unaffected service checks before confirming review.", flush=True)
    return owner_finish(mount, result["job_id"])


def owner_ha_identity_check():
    """Root-local read-only diagnostic; never print UUID, GUID, zvol or hash."""
    checks = {"vm_identity": False, "device_inventory": False,
              "runtime_stable": False, "default_dataset_query": False,
              "explicit_dataset_query": False, "default_guid_reported": False,
              "explicit_guid_reported": False, "native_guid_reported": False,
              "default_guid_matches_native": False, "explicit_guid_matches_native": False,
              "explicit_volume_type": False, "explicit_unlocked": False,
              "explicit_writable": False, "explicit_size_reported": False}
    def number(value):
        if isinstance(value,str) and re.fullmatch(r"[0-9]{1,20}",value):
            value = int(value)
        return value if type(value) is int and 0 < value < 2**64 else None
    def prop(row,key):
        value = row.get(key)
        return value.get("rawvalue") if isinstance(value,dict) else None
    def one(rows, key, value):
        gate(type(rows) is list and len(rows) == 1 and type(rows[0]) is dict
             and rows[0].get(key) == value)
        return rows[0]
    try:
        row = one(rpc("vm.query",[["id","=",1]],{"limit":2}),"id",1)
        uuid = row.get("uuid")
        checks["vm_identity"] = (row.get("name") == "homeassistant"
            and isinstance(uuid,str) and re.fullmatch(
                r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",uuid) is not None)
        gate(checks["vm_identity"])
        devices = row.get("devices")
        gate(type(devices) is list and len(devices) == 4 and all(type(d) is dict
             and type(d.get("attributes")) is dict for d in devices))
        attrs = [d["attributes"] for d in devices]
        gate(sorted(a.get("dtype","") for a in attrs) == ["DISK","DISPLAY","NIC","USB"])
        path = next(a.get("path") for a in attrs if a["dtype"] == "DISK")
        gate(isinstance(path,str) and re.fullmatch(
            r"/dev/zvol/USB_Storage_Space/homeassistant-[a-z0-9]{1,32}",path))
        source = path.removeprefix("/dev/zvol/")
        checks["device_inventory"] = True
        state = rpc("vm.status",1)
        checks["runtime_stable"] = (type(state) is dict and state.get("state") == "RUNNING"
            and integer(state.get("pid")) and state.get("domain_state") == "RUNNING")
    except Exception:
        return {"state":"HA_IDENTITY_CHECKED","checks":checks}
    # Independent, fixed read-only native ZFS property lookup. Dataset is
    # obtained only from the validated exact VM disk mapping, not caller input.
    native = None
    try:
        p = subprocess.run(["/usr/sbin/zfs","get","-H","-o","value","guid",source],
                           stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL,env=ENV,timeout=10,check=False)
        if p.returncode == 0 and len(p.stdout) <= 32:
            native = number(p.stdout.decode("ascii").strip())
    except Exception:
        pass
    checks["native_guid_reported"] = native is not None
    for label, extra in (("default",{"flat":True,"retrieve_user_props":False}),
                         ("explicit",{"flat":True,"retrieve_user_props":False,
                                       "properties":["guid","readonly","volsize"]})):
        try:
            disk = one(rpc("pool.dataset.query",[["id","=",source]],
                       {"limit":2,"extra":extra}),"id",source)
            checks[label+"_dataset_query"] = True
            guid = number(prop(disk,"guid"))
            checks[label+"_guid_reported"] = guid is not None
            checks[label+"_guid_matches_native"] = native is not None and native == guid
            if label == "explicit":
                checks["explicit_volume_type"] = disk.get("type") == "VOLUME"
                checks["explicit_unlocked"] = disk.get("locked") is False
                checks["explicit_writable"] = prop(disk,"readonly") == "off"
                checks["explicit_size_reported"] = number(prop(disk,"volsize")) is not None
        except Exception:
            pass
    return {"state":"HA_IDENTITY_CHECKED","checks":checks}


def remote_request(mount, stream):
    # The only future sudo/SSH entry point. Exact bounded stdin protocol;
    # no remote arguments, paths, approvals, status, finish or shell.
    raw = stream.read(72)
    if raw == b"probe\n":
        credential_check(mount)
        observe()
        rpc("system.version")
        return {"state":"REMOTE_READY","submission_attempted":False}
    gate(re.fullmatch(rb"apply [0-9a-f]{64}\n",raw) is not None)
    ident = raw[6:-1].decode("ascii")
    return apply(mount,expected_plan_id=ident)


def main():
    gate(os.geteuid() == 0 and sys.flags.isolated)
    os.umask(0o077)
    args = sys.argv[1:]
    mount = dataset_mount("Backup/system",ROOT.parent)
    protected(ROOT,True,True,mount)
    if args == ["inspect"]:
        obs = observe()
        return {"state":"INSPECTED","current_image":obs["current_image"],
                "baseline_fingerprint":baseline(obs),"native_version":rpc("system.version"),
                "deployment_authorized":False}
    if args == ["credential-check"]:
        credential_check(mount)
        return {"state":"CREDENTIAL_VERIFIED","submission_attempted":False}
    if len(args) == 5 and args[0] == "owner-prepare":
        gate(re.fullmatch(r"[1-9][0-9]{0,18}",args[4]) is not None)
        return owner_prepare(mount,args[1],args[2],args[3],int(args[4]))
    if args == ["owner-ha-identity-check"]:
        return owner_ha_identity_check()
    if len(args) == 5 and args[0] in {"owner-release","owner-release-review"}:
        gate(re.fullmatch(r"[1-9][0-9]{0,9}",args[1]) is not None
             and re.fullmatch(r"[1-9][0-9]{0,18}",args[3]) is not None)
        release = owner_release_review if args[0] == "owner-release-review" else owner_release
        return release(mount,int(args[1]),args[2],int(args[3]),args[4])
    if len(args) == 2 and args[0] == "owner-finish":
        gate(re.fullmatch(r"[1-9][0-9]{0,18}",args[1]) is not None)
        return owner_finish(mount,int(args[1]))
    if args == ["apply"]:
        return apply(mount)
    if args == ["remote-request"]:
        return remote_request(mount,sys.stdin.buffer)
    if len(args) == 2 and args[0] in {"status","finish"}:
        return status(mount,args[1],finish=args[0]=="finish")
    raise ValueError("Unsupported operation")


if __name__ == "__main__":
    try:
        result = main()
        print(json.dumps(result,sort_keys=True))
        sys.exit(0 if result["state"] in {"INSPECTED","CREDENTIAL_VERIFIED","REMOTE_READY","SUBMITTED","VERIFY_REQUIRED","COMPLETE","APPROVAL_CREATED","HA_IDENTITY_CHECKED"} else 1)
    except CredentialError as exc:
        print(json.dumps({"state":"BLOCKED","diagnostic":str(exc)},sort_keys=True))
        sys.exit(1)
    except Exception:
        print('{"state":"BLOCKED","reason":"Host execution gate unavailable or inconsistent"}')
        sys.exit(1)
