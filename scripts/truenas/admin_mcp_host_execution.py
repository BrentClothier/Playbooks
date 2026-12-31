#!/usr/bin/env python3
"""Owner-local deployment candidate; not installed or authorized for SSH.

All writes are fixed to the administrative app and require local root approval.
No caller-supplied paths, arbitrary RPC, credentials or shell execution.
Live schema, storage boundaries and native job representation must be
commissioned before any actual update. Run with Python isolated mode.
"""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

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


def bootstrap():
    gate(os.geteuid() == 0 and sys.flags.isolated and Path(__file__).absolute() == ROOT / MODULES[0])
    mount = dataset_mount("Backup/system", ROOT.parent)
    protected(ROOT, True, True, mount)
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


def remote_request(mount, stream):
    # The only future sudo/SSH entry point. Exact bounded stdin protocol;
    # no remote arguments, paths, approvals, status, finish or shell.
    raw = stream.read(72)
    if raw == b"probe\n":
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
        sys.exit(0 if result["state"] in {"INSPECTED","REMOTE_READY","SUBMITTED","VERIFY_REQUIRED","COMPLETE"} else 1)
    except Exception:
        print('{"state":"BLOCKED","reason":"Host execution gate unavailable or inconsistent"}')
        sys.exit(1)
