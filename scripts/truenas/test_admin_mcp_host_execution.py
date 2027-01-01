import base64
import hashlib
import io
import json
import os
from copy import deepcopy
from contextlib import ExitStack
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import admin_mcp_host_execution as host
from admin_mcp_deployment_adapter import Receipts, TUNNEL, TUNNEL_PIN, update_payload
from admin_mcp_deployment_policy import APP, EVIDENCE, plan_id

PREFIX = "ghcr.io/brentclothier/homelab-mcp@sha256:"


class HostTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Receipts(Path(self.temp.name),owner=os.getuid())
        self.config = {"services":{
            APP:{"image":PREFIX+"a"*64,"env_file":str(host.PRIVATE/"admin.env")},
            TUNNEL:{"image":TUNNEL_PIN,"env_file":[{"path":str(host.PRIVATE/"tunnel.env"),"format":"raw"}]}}}
        self.obs = {"config":self.config,"current_image":PREFIX+"a"*64,
                    "private_hash":"c"*64,"runtime_settings_hash":"d"*64,
                    "runtime_fingerprint":"e"*64,"current_image_id":"1"*64}
        self.plan = {"version":1,"app":APP,"current_image":PREFIX+"a"*64,
                     "target_image":PREFIX+"b"*64,"release_commit":"f"*40,
                     "workflow_run":1,"baseline_fingerprint":host.baseline(self.obs),
                     "issued_at":1000,"expires_at":1500,"operation":"deploy","prior_receipt":None}
        self.ident = plan_id(self.plan)
        self.local = {"plan":self.plan,"approval":{"plan_id":self.ident,"approved_at":1100},
                      "owner_review":dict.fromkeys(EVIDENCE-{"host_preflight","candidate_cached","prior_image_cached"},True),
                      "native_version":"synthetic","native_contract_reviewed":True}
        self.payload = update_payload(self.config,self.plan)
        self.binding = {"submitted_at":1200,"job_floor":76,"target_config_hash":host.digest(self.payload[1]["custom_compose_config"]),
                        "private_hash":self.obs["private_hash"],"runtime_settings_hash":self.obs["runtime_settings_hash"],
                        "target_image_id":"2"*64}

    def mock_apply(self, submit, now=1200, expected_plan_id=None, credential_error=None):
        with patch.object(host,"inspect_receipts",return_value=self.store), \
             patch.object(host,"credential_check",side_effect=credential_error), \
             patch.object(host,"local_json",return_value=self.local), \
             patch.object(host,"rpc",side_effect=lambda name,*args:"synthetic" if name=="system.version" else ([{"id":76}] if args[0]==[] else [])), \
             patch.object(host,"observe",return_value=self.obs), \
             patch.object(host,"image_id",side_effect=lambda ref:"2"*64 if ref==self.plan["target_image"] else "1"*64), \
             patch.object(host.time,"time",return_value=now), \
             patch.object(host,"native_submit",side_effect=submit) as call:
            result = host.apply(1,expected_plan_id=expected_plan_id)
            return result,call.call_count

    def test_remote_request_strict_protocol(self):
        with patch.object(host,"apply",return_value={"state":"SUBMITTED"}) as apply, \
             patch.object(host,"observe") as observe, \
             patch.object(host,"credential_check") as credential, \
             patch.object(host,"rpc") as rpc:
            result = host.remote_request(1,io.BytesIO(b"probe\n"))
            self.assertEqual(result,{"state":"REMOTE_READY","submission_attempted":False})
            apply.assert_not_called()
            observe.assert_called_once_with()
            credential.assert_called_once_with(1)
            rpc.assert_called_once_with("system.version")
            self.assertEqual(host.remote_request(1,io.BytesIO(
                b"apply "+self.ident.encode()+b"\n")),{"state":"SUBMITTED"})
            apply.assert_called_once_with(1,expected_plan_id=self.ident)
            for raw in (b"",b"probe",b"probe\nextra",b"status "+self.ident.encode()+b"\n",
                        b"finish "+self.ident.encode()+b"\n",b"apply\n",
                        b"apply "+b"a"*65+b"\n",b"apply "+b"A"*64+b"\n",
                        b"apply "+self.ident.encode()+b"\nextra",b"apply /tmp/approval.json\n"):
                with self.subTest(raw=raw), self.assertRaises(ValueError):
                    host.remote_request(1,io.BytesIO(raw))
            self.assertEqual(apply.call_count,1)

    def test_credential_failure_blocks_before_receipt_or_submission(self):
        for errors in (ValueError("credential drift"),[None,ValueError("late drift")]):
            with self.subTest(errors=errors), self.assertRaises(ValueError):
                self.mock_apply(lambda _:self.fail("credential drift submitted"),
                                expected_plan_id=self.ident,credential_error=errors)
            self.assertFalse((Path(self.temp.name)/(self.ident+".json")).exists())
        with patch.object(host,"credential_check",side_effect=ValueError), \
             patch.object(host,"observe") as observe:
            with self.assertRaises(ValueError):
                host.remote_request(1,io.BytesIO(b"probe\n"))
            observe.assert_not_called()

    def credential_ref(self):
        blob = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"+b"x"*32
        return {"public_key":"ssh-ed25519 "+base64.b64encode(blob).decode()+
                             " semaphore-admin-mcp-deployment",
                "fingerprint":"SHA256:"+base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("="),
                "peer_address":"192.0.2.1","local_address":"192.0.2.2"}

    def test_reference_binds_exact_key_and_command(self):
        ref = self.credential_ref()
        self.assertEqual(host.reference_key(ref),(host.KEY_PREFIX+ref["public_key"]+"\n").encode())
        for change in ({"fingerprint":"SHA256:bad"},{"public_key":"ssh-rsa x"},
                       {"public_key":ref["public_key"]+"\n"+ref["public_key"]},
                       {"peer_address":"127.0.0.1,host=other"},{"local_address":"0.0.0.0"},
                       {"other":"path"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                host.reference_key({**ref,**change})

    def sudo_text(self):
        return ("Matching Defaults entries for "+host.DEPLOY_USER+" on synthetic:\n"
                "    syslog_goodpri=debug, secure_path=/sbin\\:/bin\\:/usr/sbin\\:/usr/bin\\:/usr/local/sbin\\:/usr/local/bin\n\n"
                "User "+host.DEPLOY_USER+" may run the following commands on synthetic:\n"
                "    (ALL) NOPASSWD: "+host.DEPLOY_COMMAND+"\n")

    def test_effective_policy_rejects_drift(self):
        ssh = "\n".join(k+" "+v for k,v in host.SSH_POLICY.items())
        host.validate_ssh_policy(ssh+"\nacceptenv LANG LC_*\n")
        for locale in ("none","LC_ALL=C.UTF-8"):
            host.validate_ssh_policy(ssh+"\nsetenv "+locale+"\n")
        for change in ("\nacceptenv BASH_ENV","\nsetenv BASH_ENV=/tmp/x",
                       "\nsetenv LC_ALL=C.UTF-8 BASH_ENV=/tmp/x",
                       "\nsetenv LC_ALL=en_US.UTF-8","\nsetenv LC_ALL=C",
                       "\npasswordauthentication yes","\nauthorizedkeysfile /tmp/x"):
            with self.assertRaises(ValueError):
                host.validate_ssh_policy(ssh+change)
        for key in host.SSH_POLICY:
            with self.assertRaises(ValueError):
                host.validate_ssh_policy("\n".join(k+" "+v for k,v in host.SSH_POLICY.items() if k != key))
        sudo = self.sudo_text()
        host.validate_sudo(sudo)
        host.validate_sudo(sudo.replace(" remote-request","\n        remote-request"))
        for altered in (sudo+"    (ALL) ALL\n",sudo.replace("NOPASSWD:","NOPASSWD: SETENV:"),
                        sudo.replace("syslog_goodpri=debug,","env_keep+=BASH_ENV,"),
                        sudo.replace("remote-request","*")):
            with self.assertRaises(ValueError):
                host.validate_sudo(altered)

    def test_credential_check_exact_scope(self):
        ref = self.credential_ref()
        raw = json.dumps(ref).encode()
        expected = host.reference_key(ref)
        row = {"username":host.DEPLOY_USER,"uid":host.DEPLOY_UID,"home":str(host.DEPLOY_HOME),
               "shell":"/usr/bin/bash","password_disabled":True,"ssh_password_enabled":False,
               "locked":False,"sudo_commands":[],"sudo_commands_nopasswd":[host.DEPLOY_COMMAND],
               "sshpubkey":expected.decode().strip(),"roles":[],"groups":[]}
        entry = SimpleNamespace(pw_uid=host.DEPLOY_UID,pw_gid=host.DEPLOY_UID,
                                pw_dir=str(host.DEPLOY_HOME),pw_shell="/usr/bin/bash")
        def command(argv):
            if argv[0] == "/usr/bin/passwd":
                return host.DEPLOY_USER+" L never -1 -1 -1 -1"
            if argv[0] == "/usr/bin/sudo":
                return self.sudo_text()
            return "\n".join(k+" "+v for k,v in host.SSH_POLICY.items())
        with patch.object(host,"read_private",return_value=raw), \
             patch.object(host.pwd,"getpwnam",return_value=entry), \
             patch.object(host.os,"getgrouplist",return_value=[host.DEPLOY_UID]), \
             patch.object(host,"rpc",return_value=[row]) as rpc, \
             patch.object(host,"credential_key") as key, \
             patch.object(host,"command_text",side_effect=command) as cmd:
            host.credential_check(1)
            key.assert_called_once_with(expected)
            rpc.assert_called_once_with("user.query",[["username","=",host.DEPLOY_USER]],{"limit":2})
            self.assertEqual(cmd.call_args_list[-1].args[0],["/usr/sbin/sshd","-T","-C",
                "user="+host.DEPLOY_USER+",host=192.0.2.1,addr=192.0.2.1,laddr=192.0.2.2,lport=22"])
            cmd.side_effect = RuntimeError("secret marker")
            with self.assertRaisesRegex(host.CredentialError,"^CREDENTIAL_PASSWORD$") as err:
                host.credential_check(1)
            self.assertNotIn("secret marker",str(err.exception))
            cmd.side_effect = command
            key.side_effect = RuntimeError("secret marker")
            with self.assertRaisesRegex(host.CredentialError,"^CREDENTIAL_FILESYSTEM$"):
                host.credential_check(1)
            key.side_effect = None
            def ssh_failure(argv):
                if argv[0] == "/usr/sbin/sshd":
                    return command(argv)+"\nsetenv BASH_ENV=/tmp/x"
                return command(argv)
            cmd.side_effect = ssh_failure
            with self.assertRaisesRegex(host.CredentialError,"^CREDENTIAL_SSH_POLICY$"):
                host.credential_check(1)
            cmd.side_effect = command
            for change in ({"password_disabled":False},{"ssh_password_enabled":True},
                           {"sudo_commands_nopasswd":["ALL"]},{"sshpubkey":"unrestricted"},
                           {"groups":[1]},{"roles":["FULL_ADMIN"]}):
                rpc.return_value=[{**row,**change}]
                with self.assertRaises(ValueError):
                    host.credential_check(1)

    def test_credential_path_requires_root_owner_and_trivial_acl(self):
        path=host.DEPLOY_HOME/".ssh"/"authorized_keys"
        st=SimpleNamespace(st_mode=stat.S_IFREG|0o640,st_uid=0,
                           st_gid=host.DEPLOY_UID,st_nlink=1,st_ino=77)
        acl={"path":str(path),"uid":0,"gid":host.DEPLOY_UID,"trivial":True}
        meta={"realpath":str(path),"uid":0,"gid":host.DEPLOY_UID,
              "is_ctldir":False,"mount_id":1,"inode":77}
        with patch.object(Path,"lstat",return_value=st), \
             patch.object(host,"rpc",side_effect=[acl,meta]):
            host.credential_path(path,False,host.DEPLOY_UID,0o640,1)
        for change in ({"st_uid":host.DEPLOY_UID},{"st_mode":stat.S_IFREG|0o660},
                       {"st_nlink":2},{"st_mode":stat.S_IFLNK|0o640}):
            with patch.object(Path,"lstat",return_value=SimpleNamespace(**{**vars(st),**change})), \
                 self.assertRaises(ValueError):
                host.credential_path(path,False,host.DEPLOY_UID,0o640,1)
        with patch.object(Path,"lstat",return_value=st), \
             patch.object(host,"rpc",return_value={**acl,"trivial":False}), \
             self.assertRaises(ValueError):
            host.credential_path(path,False,host.DEPLOY_UID,0o640,1)

    def test_import_inventory_rejects_unreviewed_modules(self):
        def file(name,mode=stat.S_IFREG|0o600,uid=0):
            return SimpleNamespace(name=name,lstat=lambda:SimpleNamespace(
                st_mode=mode,st_uid=uid,st_gid=0,st_nlink=1))
        baseline=[file(name) for name in host.MODULES]+[
            file("receipts",stat.S_IFDIR|0o700),
            file("credential-reference.json"),
            file(host.MODULES[0]+".pr154")]
        host.import_inventory(SimpleNamespace(iterdir=lambda:iter(baseline)))
        for unexpected in (file("__pycache__",stat.S_IFDIR|0o700),file("random.py"),
                           file("admin_mcp_preflight.pyc"),file("approval.json",uid=1000),
                           file(".update.tmp"),file("functional-review.json",stat.S_IFLNK|0o600)):
            with self.assertRaises(ValueError):
                host.import_inventory(SimpleNamespace(iterdir=lambda:iter(baseline+[unexpected])))

    def test_credential_key_rejects_alternate_file_or_content(self):
        home=Path(self.temp.name)/"home"
        home.mkdir()
        for name in host.STARTUP_FILES:
            (home/name).touch()
        ssh=home/".ssh"
        ssh.mkdir()
        key=ssh/"authorized_keys"
        expected=host.reference_key(self.credential_ref())
        key.write_bytes(expected)
        with patch.object(host,"DEPLOY_HOME",home), \
             patch.object(host,"protected",return_value={"mount_id":1}), \
             patch.object(host,"credential_path",side_effect=lambda path,*args:path.lstat()):
            host.credential_key(expected)
            key.write_bytes(expected+expected)
            with self.assertRaises(ValueError):
                host.credential_key(expected)
            key.write_bytes(expected)
            (ssh/"authorized_keys2").touch()
            with self.assertRaises(ValueError):
                host.credential_key(expected)

    def test_remote_plan_mismatch_cannot_submit(self):
        with self.assertRaises(ValueError):
            self.mock_apply(lambda _: self.fail("wrong plan submitted"),expected_plan_id="0"*64)
        self.assertFalse((Path(self.temp.name)/(self.ident+".json")).exists())
        result,count = self.mock_apply(lambda _:77,expected_plan_id=self.ident)
        self.assertEqual((result["state"],count),("SUBMITTED",1))

    def test_apply_durable_before_native_submission(self):
        def submit(payload):
            row = json.loads((Path(self.temp.name)/(self.ident+".json")).read_text())
            self.assertEqual(row["state"],"PENDING")
            self.assertEqual(row["binding"],self.binding)
            self.assertEqual(payload,self.payload)
            return 77
        result,count = self.mock_apply(submit)
        self.assertEqual((result["state"],result["job_id"],count),("SUBMITTED",77,1))
        with self.store.locked() as r:
            self.assertEqual(r.read(self.ident)["state"],"SUBMITTED")

    def test_ambiguous_submit_fences_replay(self):
        def submit(_):
            raise TimeoutError()
        result,count = self.mock_apply(submit)
        self.assertEqual((result["state"],count),("REVIEW_REQUIRED",1))
        with self.store.locked() as r:
            self.assertEqual(r.read(self.ident)["state"],"PENDING")
        with self.assertRaises(ValueError):
            self.mock_apply(lambda _: self.fail("replayed native submission"))

    def test_expired_and_unreviewed_block(self):
        with self.assertRaises(ValueError):
            self.mock_apply(lambda _: self.fail("expired approval"),now=1500)
        self.local["native_contract_reviewed"] = False
        with self.assertRaises(ValueError):
            self.mock_apply(lambda _: self.fail("unreviewed native contract"))

    def test_native_version_plain_and_json(self):
        for raw in (b"TrueNAS-27.0.1\n", b'"TrueNAS-27.0.1"\n'):
            with self.subTest(raw=raw), patch.object(
                    host.subprocess,"run",return_value=subprocess.CompletedProcess([],0,raw,b"")):
                self.assertEqual(host.rpc("system.version"),"TrueNAS-27.0.1")

    def test_native_version_rejects_unexpected_output(self):
        for code, raw in ((1,b"TrueNAS-27.0.1\n"), (0,b""),
                          (0,b"TrueNAS-27.0.1\nextra"), (0,b"true"),
                          (0,b"27.0.1"), (0,b'{"version":"TrueNAS-27.0.1"}'),
                          (0,b'"TrueNAS-27.0.1-dev"'), (0,b"x"*129),
                          (0,b"\xff")):
            with self.subTest(code=code,raw=raw), patch.object(
                    host.subprocess,"run",return_value=subprocess.CompletedProcess([],code,raw,b"")):
                with self.assertRaises(ValueError):
                    host.rpc("system.version")

    def test_other_rpc_requires_json(self):
        with patch.object(host.subprocess,"run",return_value=subprocess.CompletedProcess(
                [],0,b"TrueNAS-27.0.1\n",b"")):
            with self.assertRaises(json.JSONDecodeError):
                host.rpc("core.get_jobs",[],{"limit":2})
        with patch.object(host.subprocess,"run",return_value=subprocess.CompletedProcess(
                [],0,b'[{"id":1}]',b"")):
            self.assertEqual(host.rpc("core.get_jobs",[],{"limit":2}),[{"id":1}])

    def test_no_argv_config(self):
        with patch.object(host.subprocess,"run",return_value=subprocess.CompletedProcess([],0,b"77",b"")) as run:
            self.assertEqual(host.native_submit(self.payload),77)
        args,kwargs = run.call_args
        self.assertEqual(args[0],[host.MID,"call","app.update",json.dumps(APP),"-"])
        self.assertEqual(json.loads(kwargs["input"]),self.payload[1])
        self.assertIs(kwargs["check"],False)

    def test_job_identity(self):
        receipt = {"job_id":77,"binding":self.binding}
        job = {"id":77,"method":"app.update","arguments":self.payload,"state":"SUCCESS",
               "time_started":{"$date":1201000},"time_finished":{"$date":1202000}}
        self.assertEqual(host.job_state(job,receipt,1203),"SUCCESS")
        for changes in ({"id":78},{"method":"app.stop"},{"arguments":[APP,{}]},
                        {"time_started":{"$date":1199000}},{"time_finished":{"$date":1300000}},
                        {"state":"UNKNOWN"}):
            with self.subTest(changes=changes), self.assertRaises((ValueError,KeyError)):
                host.job_state({**job,**changes},receipt,1203)
        changed = deepcopy(job)
        changed["arguments"][1]["custom_compose_config"]["services"][TUNNEL]["image"]="wrong"
        with self.assertRaises(ValueError):
            host.job_state(changed,receipt,1203)

    def test_old_job_id_fences_submission(self):
        result,count = self.mock_apply(lambda _:76)
        self.assertEqual((result["state"],count),("REVIEW_REQUIRED",1))
        with self.store.locked() as r:
            self.assertEqual(r.read(self.ident)["state"],"PENDING")

    def test_masked_job_argument_evidence(self):
        receipt = {"job_id":77,"binding":self.binding}
        row = {"id":77,"method":"app.update","arguments":[APP,{"custom_compose_config":"********"}],
               "state":"SUCCESS","time_started":{"$date":1201000},
               "time_finished":{"$date":1202000}}
        self.assertEqual(host.job_state(row,receipt,1203),"SUCCESS")
        self.assertEqual(host.job_argument_evidence(row["arguments"][1],self.binding),"MASKED_CONFIG")
        for update in ({"custom_compose_config":""},{"custom_compose_config":"redacted"},
                       {"custom_compose_config":None},{"custom_compose_config":"*"*129},
                       {"custom_compose_config":"***","values":{}},
                       {"custom_compose_config_string":"***"},
                       {"custom_compose_config":"***","unexpected":1}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                host.job_state({**row,"arguments":[APP,update]},receipt,1203)
        with self.assertRaises(ValueError):
            host.job_state({**row,"id":76},{**receipt,"job_id":76},1203)

    def test_masked_success_still_requires_exact_target(self):
        self.mock_apply(lambda _:77)
        job = {"id":77,"method":"app.update","arguments":[APP,{"custom_compose_config":"********"}],
               "state":"SUCCESS","time_started":{"$date":1201000},
               "time_finished":{"$date":1202000}}
        with patch.object(host,"inspect_receipts",return_value=self.store), \
             patch.object(host,"rpc",return_value=[job]), \
             patch.object(host,"observe",return_value=self.obs), \
             patch.object(host.time,"time",return_value=1204):
            self.assertEqual(host.status(1,self.ident)["state"],"REVIEW_REQUIRED")

    def test_target_must_match_every_binding(self):
        rec = {"plan":self.plan,"binding":self.binding}
        post = {**self.obs,"config":self.payload[1]["custom_compose_config"],
                "current_image":self.plan["target_image"],"current_image_id":"2"*64}
        self.assertTrue(host.target_matches(post,rec))
        for changes in ({"private_hash":"0"*64},{"runtime_settings_hash":"0"*64},
                        {"current_image_id":"0"*64},{"config":self.config}):
            self.assertFalse(host.target_matches({**post,**changes},rec))

    def test_status_and_finish_require_verified_target_and_local_review(self):
        self.mock_apply(lambda _:77)
        job = {"id":77,"method":"app.update","arguments":[APP,{"custom_compose_config":"********"}],"state":"SUCCESS",
               "time_started":{"$date":1201000},"time_finished":{"$date":1202000}}
        post = {**self.obs,"config":self.payload[1]["custom_compose_config"],
                "current_image":self.plan["target_image"],"current_image_id":"2"*64,
                "runtime_fingerprint":"3"*64}
        review = {"plan_id":self.ident,"job_id":77,"runtime_fingerprint":"3"*64,
                  "reviewed_at":1203,"admin_connector":True,"pctx_connector":True,
                  "unaffected_services":True}
        with patch.object(host,"inspect_receipts",return_value=self.store), \
             patch.object(host,"rpc",return_value=[job]), \
             patch.object(host,"observe",return_value=post), \
             patch.object(host.time,"time",return_value=1204), \
             patch.object(host,"local_json",return_value=review):
            observed = host.status(1,self.ident)
            self.assertEqual(observed["state"],"VERIFY_REQUIRED")
            self.assertEqual(observed["job_argument_evidence"],"MASKED_CONFIG")
            self.assertIs(observed["target_config_verified"],True)
            review["admin_connector"] = False
            with self.assertRaises(ValueError):
                host.status(1,self.ident,finish=True)
            review["admin_connector"] = True
            self.assertEqual(host.status(1,self.ident,finish=True)["state"],"COMPLETE")

    def test_mismatched_native_job_requires_reconciliation(self):
        self.mock_apply(lambda _:77)
        with patch.object(host,"inspect_receipts",return_value=self.store), \
             patch.object(host,"rpc",return_value=[{"id":78,"method":"app.update"}]), \
             patch.object(host,"observe",side_effect=AssertionError("unverified job")):
            self.assertEqual(host.status(1,self.ident)["state"],"REVIEW_REQUIRED")
        with self.store.locked() as r:
            self.assertEqual(r.read(self.ident)["state"],"REVIEW_REQUIRED")

    def test_private_paths_strict(self):
        self.assertEqual(host.private_paths(self.config),
                         [host.PRIVATE/"admin.env",host.PRIVATE/"tunnel.env"])
        for invalid in ("/tmp/secret",str(host.PRIVATE/"../secret"),
                        str(host.PRIVATE/"$VAR"),[str(host.PRIVATE/"a"),str(host.PRIVATE/"b")]):
            cfg = deepcopy(self.config)
            cfg["services"][APP]["env_file"] = invalid
            with self.assertRaises(ValueError):
                host.private_paths(cfg)


    def owner_fixture(self):
        root = Path(self.temp.name) / "host"
        root.mkdir(mode=0o700)
        receipt_dir = root / "receipts"
        receipt_dir.mkdir(mode=0o700)
        store = Receipts(receipt_dir, owner=os.getuid())
        private = Path(self.temp.name) / "private"
        private.mkdir(mode=0o700)
        paths = [private / "admin.env", private / "tunnel.env"]
        for path in paths:
            path.write_bytes(b"synthetic=fixture")
        stack = ExitStack()
        self.addCleanup(stack.close)
        for name, value in {
            "ROOT":root, "PRIVATE":private,
        }.items():
            stack.enter_context(patch.object(host,name,value))
        for name, value in {
            "inspect_receipts":store, "dataset_mount":1, "protected":{},
            "credential_check":None, "private_paths":paths,
            "observe":self.obs, "no_active_updates":None,
            "rpc":"synthetic", "owner_confirm":None,
        }.items():
            stack.enter_context(patch.object(host,name,return_value=value))
        stack.enter_context(patch.object(host,"read_private",
            side_effect=lambda path,mount,limit:path.read_bytes()))
        stack.enter_context(patch.object(host,"image_id",
            side_effect=lambda ref:"1"*64 if ref==self.plan["current_image"] else "2"*64))
        stack.enter_context(patch.object(host.time,"time",return_value=1200))
        submit = stack.enter_context(patch.object(host,"native_submit",
            side_effect=AssertionError("owner command must not submit")))
        self.addCleanup(submit.assert_not_called)
        return root, store

    def test_owner_prepare_creates_only_local_approval(self):
        root, store = self.owner_fixture()
        result = host.owner_prepare(1,"deploy",self.plan["target_image"],"f"*40,1)
        self.assertEqual(result["state"],"APPROVAL_CREATED")
        self.assertIs(result["submission_attempted"],False)
        record = host.local_json("approval.json",1)
        self.assertEqual(result["plan_id"],plan_id(record["plan"]))
        self.assertEqual(record["plan"]["expires_at"]-record["plan"]["issued_at"],900)
        self.assertEqual(set(record["owner_review"]),
            EVIDENCE-{"host_preflight","candidate_cached","prior_image_cached"})
        host.owner_confirm.assert_called_once_with("APPROVE DEPLOY")
        self.assertEqual({p.name for p in (root/"receipts").iterdir()},{".lock"})
        bundles = list(root.parent.glob("admin-mcp-owner-recovery-*"))
        self.assertEqual(len(bundles),1)
        self.assertEqual((bundles[0]/"compose.json").read_bytes(),host.canonical(self.config))
        self.assertEqual((bundles[0]/"private"/"admin.env").read_bytes(),b"synthetic=fixture")
        with self.assertRaises(ValueError):
            host.owner_prepare(1,"deploy",self.plan["target_image"],"f"*40,1)

    def test_owner_prepare_decline_and_drift_fail_closed(self):
        root, store = self.owner_fixture()
        host.owner_confirm.side_effect = ValueError("declined")
        with self.assertRaises(ValueError):
            host.owner_prepare(1,"deploy",self.plan["target_image"],"f"*40,1)
        self.assertFalse((root/"approval.json").exists())
        host.owner_confirm.side_effect = None
        host.observe.side_effect = [self.obs,{**self.obs,"private_hash":"0"*64}]
        with self.assertRaises(ValueError):
            host.owner_prepare(1,"deploy",self.plan["target_image"],"f"*40,1)
        self.assertFalse((root/"approval.json").exists())

    def test_owner_prepare_blocks_unfinished_receipt(self):
        root, store = self.owner_fixture()
        with store.locked() as recs:
            recs.begin(self.plan,self.local["approval"],dict.fromkeys(EVIDENCE,True),
                       self.plan["baseline_fingerprint"],1200,binding=self.binding)
        with self.assertRaises(ValueError):
            host.owner_prepare(1,"deploy",self.plan["target_image"],"f"*40,1)
        host.owner_confirm.assert_not_called()

    def test_owner_rollback_archives_completed_approval_and_review(self):
        root, store = self.owner_fixture()
        with store.locked() as recs:
            recs.begin(self.plan,self.local["approval"],dict.fromkeys(EVIDENCE,True),
                       self.plan["baseline_fingerprint"],1200,binding=self.binding)
            recs.transition(self.ident,"job_recorded",77)
            recs.transition(self.ident,"job_success")
            recs.transition(self.ident,"functional_review_passed")
        post = {**self.obs,"config":self.payload[1]["custom_compose_config"],
                "current_image":self.plan["target_image"],"current_image_id":"2"*64}
        host.observe.return_value = post
        old_review = {"plan_id":self.ident,"job_id":77,"runtime_fingerprint":"e"*64,
                      "reviewed_at":1200,"admin_connector":True,"pctx_connector":True,
                      "unaffected_services":True}
        host.owner_save(root/"approval.json",host.canonical(self.local),1,65536)
        host.owner_save(root/"functional-review.json",host.canonical(old_review),1,65536)
        with self.assertRaises(ValueError):
            host.owner_prepare(1,"rollback",PREFIX+"c"*64,"f"*40,1)
        result = host.owner_prepare(1,"rollback",self.plan["current_image"],"a"*40,2)
        new = host.local_json("approval.json",1)
        self.assertEqual(new["plan"]["prior_receipt"],self.ident)
        self.assertEqual(new["plan"]["target_image"],self.plan["current_image"])
        self.assertFalse((root/"functional-review.json").exists())
        bundle = next(root.parent.glob("admin-mcp-owner-recovery-*"))
        self.assertEqual((bundle/"approval.json").read_bytes(),host.canonical(self.local))
        self.assertEqual((bundle/"functional-review.json").read_bytes(),host.canonical(old_review))
        with store.locked() as recs:
            self.assertEqual(recs.read(self.ident)["state"],"COMPLETE")
        self.assertIs(result["submission_attempted"],False)

    def test_owner_finish_requires_exact_job_and_confirmation(self):
        root, store = self.owner_fixture()
        with store.locked() as recs:
            recs.begin(self.plan,self.local["approval"],dict.fromkeys(EVIDENCE,True),
                       self.plan["baseline_fingerprint"],1200,binding=self.binding)
            recs.transition(self.ident,"job_recorded",77)
        host.owner_save(root/"approval.json",host.canonical(self.local),1,65536)
        post = {**self.obs,"config":self.payload[1]["custom_compose_config"],
                "current_image":self.plan["target_image"],"current_image_id":"2"*64}
        host.observe.return_value = post
        host.time.time.return_value = 1204
        host.rpc.return_value = [{"id":77,"method":"app.update",
            "arguments":[APP,{"custom_compose_config":"********"}],"state":"SUCCESS",
            "time_started":{"$date":1201000},"time_finished":{"$date":1202000}}]
        with self.assertRaises(ValueError):
            host.owner_finish(1,78)
        host.owner_confirm.assert_not_called()
        host.owner_confirm.side_effect = ValueError("declined")
        with self.assertRaises(ValueError):
            host.owner_finish(1,77)
        self.assertFalse((root/"functional-review.json").exists())
        host.owner_confirm.side_effect = None
        self.assertEqual(host.owner_finish(1,77),{"state":"COMPLETE","job_id":77})
        self.assertEqual(host.owner_finish(1,77),{"state":"COMPLETE","job_id":77})

    def test_owner_commands_not_in_remote_protocol(self):
        for data in (b"owner-prepare deploy\n",b"owner-finish 77\n",b"owner-release 163\n"):
            with self.assertRaises(ValueError):
                host.remote_request(1,io.BytesIO(data))


    def release_fixture(self):
        commit = "f"*40
        pull = {"number":163,"merged":True,"state":"closed","merge_commit_sha":commit,
                "base":{"ref":"main","repo":{"full_name":host.RELEASE_REPO}}}
        build = {"id":1,"workflow_id":host.RELEASE_WORKFLOW,"name":"Build HomeLab MCP image",
                 "head_sha":commit,"head_branch":"main","event":"push","status":"completed",
                 "conclusion":"success","repository":{"full_name":host.RELEASE_REPO},
                 "head_repository":{"full_name":host.RELEASE_REPO}}
        rows = [{"name":name,"run_id":1,"head_sha":commit,"status":"completed",
                 "conclusion":"success","steps":[]} for name in ("test","build-and-push")]
        rows[1]["steps"] = [{"name":"Build and publish HomeLab MCP","status":"completed","conclusion":"success"}]
        return pull,build,{"total_count":2,"jobs":rows}

    def test_release_evidence(self):
        pull,build,jobs = self.release_fixture()
        def verify():
            with patch.object(host,"release_json",side_effect=[pull,build,jobs]) as get:
                host.release_evidence(163,"f"*40,1)
                self.assertEqual([c.args[0] for c in get.call_args_list],
                    ["/pulls/163","/actions/runs/1","/actions/runs/1/jobs?per_page=100"])
        verify()
        for obj,key,wrong in ((pull,"merged",False),(pull,"merge_commit_sha","e"*40),
                              (build,"event","pull_request"),(build,"workflow_id",5),
                              (build,"head_branch","feature"),(jobs,"total_count",3),
                              (jobs["jobs"][0],"conclusion","failure"),
                              (jobs["jobs"][1]["steps"][0],"conclusion","skipped")):
            old = obj[key]
            obj[key] = wrong
            with self.assertRaises(ValueError):
                verify()
            obj[key] = old

    def test_stage_exact_reviewed_digest(self):
        target = self.plan["target_image"]
        row = {"Id":"sha256:"+"2"*64,"RepoDigests":[target]}
        with patch.object(host.subprocess,"run",return_value=SimpleNamespace(returncode=0)) as pull, \
             patch.object(host.pre,"read_json",return_value=[row]), \
             patch.object(host,"image_id",return_value="2"*64):
            host.stage_release("f"*40,target)
            self.assertEqual(pull.call_args.args[0],host.pre.DOCKER+["pull",host.RELEASE_IMAGE+":"+"f"*40])
            row["RepoDigests"] = [self.plan["current_image"]]
            with self.assertRaises(ValueError):
                host.stage_release("f"*40,target)

    def test_owner_release_single_apply_and_safe_output(self):
        target = self.plan["target_image"]
        tty = io.StringIO()
        tty.isatty = lambda: True
        with ExitStack() as stack:
            stack.enter_context(patch("builtins.open",return_value=tty))
            for name,value in {"release_evidence":None,"credential_check":None,
                    "inspect_receipts":self.store,"observe":self.obs,"owner_previous":None,
                    "image_id":self.obs["current_image_id"],"no_active_updates":None,
                    "stage_release":None}.items():
                stack.enter_context(patch.object(host,name,return_value=value))
            prepared = stack.enter_context(patch.object(host,"owner_prepare",return_value={
                "state":"APPROVAL_CREATED","plan_id":self.ident,"submission_attempted":False}))
            apply = stack.enter_context(patch.object(host,"apply",return_value={
                "state":"SUBMITTED","plan_id":self.ident,"job_id":77}))
            status = stack.enter_context(patch.object(host,"status",return_value={
                "state":"VERIFY_REQUIRED","plan_id":self.ident,"job_id":77,"runtime_fingerprint":"private"}))
            out = host.owner_release(1,163,"f"*40,1,target)
            self.assertEqual(out,{"state":"VERIFY_REQUIRED","job_id":77})
            apply.assert_called_once_with(1,expected_plan_id=self.ident)
            status.assert_called_once_with(1,self.ident)
            prepared.assert_called_once_with(1,"deploy",target,"f"*40,1)

    def test_owner_release_decline_or_uncertain_never_retries(self):
        target = self.plan["target_image"]
        with ExitStack() as stack:
            tty = stack.enter_context(patch("builtins.open"))
            tty.return_value.__enter__.return_value.isatty.return_value = True
            for name,value in {"release_evidence":None,"credential_check":None,
                    "inspect_receipts":self.store,"observe":self.obs,"owner_previous":None,
                    "image_id":self.obs["current_image_id"],"no_active_updates":None,
                    "stage_release":None}.items():
                stack.enter_context(patch.object(host,name,return_value=value))
            prepare = stack.enter_context(patch.object(host,"owner_prepare",side_effect=ValueError("declined")))
            apply = stack.enter_context(patch.object(host,"apply",return_value={
                "state":"REVIEW_REQUIRED","plan_id":self.ident}))
            status = stack.enter_context(patch.object(host,"status"))
            with self.assertRaises(ValueError):
                host.owner_release(1,163,"f"*40,1,target)
            apply.assert_not_called()
            prepare.side_effect = None
            prepare.return_value = {"state":"APPROVAL_CREATED","plan_id":self.ident,"submission_attempted":False}
            self.assertEqual(host.owner_release(1,163,"f"*40,1,target),{"state":"REVIEW_REQUIRED"})
            apply.assert_called_once()
            status.assert_not_called()



    def test_combined_release_only_finishes_verified_job(self):
        verified = {"state":"VERIFY_REQUIRED","job_id":77,"native_job_verified":True,
                    "target_config_verified":True}
        args = (1,165,"f"*40,1,self.plan["target_image"])
        with patch.object(host,"owner_release",return_value=verified) as release, \
             patch.object(host,"owner_finish",return_value={"state":"COMPLETE","job_id":77}) as finish:
            self.assertEqual(host.owner_release_review(*args),{"state":"COMPLETE","job_id":77})
            release.assert_called_once_with(*args)
            finish.assert_called_once_with(1,77)
        with patch.object(host,"owner_release") as release, patch.object(host,"owner_finish") as finish:
            for state in ("SUBMITTED","REVIEW_REQUIRED","BLOCKED"):
                release.return_value = {"state":state,"job_id":77}
                self.assertEqual(host.owner_release_review(*args),release.return_value)
            release.return_value = {**verified,"native_job_verified":False}
            with self.assertRaises(ValueError):
                host.owner_release_review(*args)
            finish.assert_not_called()
        with patch.object(host,"owner_release",return_value=verified) as release, \
             patch.object(host,"owner_finish",side_effect=ValueError("review declined")) as finish:
            with self.assertRaises(ValueError):
                host.owner_release_review(*args)
            release.assert_called_once()
            finish.assert_called_once()

    def test_combined_and_ha_probe_are_local_only(self):
        for raw in (b"owner-release-review 165\n",b"owner-ha-identity-check\n"):
            with self.assertRaises(ValueError):
                host.remote_request(1,io.BytesIO(raw))

    def test_ha_identity_check_reports_only_fixed_booleans(self):
        source = "USB_Storage_Space/homeassistant-test"
        uuid = "12345678-1234-1234-1234-123456789abc"
        row = {"id":1,"name":"homeassistant","uuid":uuid,"devices":[
            {"attributes":{"dtype":"DISK","path":"/dev/zvol/"+source}},
            {"attributes":{"dtype":"DISPLAY"}},{"attributes":{"dtype":"NIC"}},
            {"attributes":{"dtype":"USB"}}]}
        dataset = {"id":source,"type":"VOLUME","locked":False,
                   "guid":{"rawvalue":"1234567890123456"},"readonly":{"rawvalue":"off"},
                   "volsize":{"rawvalue":"34359738368"}}
        def rpc(method,*args):
            if method == "vm.query":
                return [row]
            if method == "vm.status":
                return {"state":"RUNNING","pid":123,"domain_state":"RUNNING"}
            if method == "pool.dataset.query":
                if "properties" in args[1]["extra"]:
                    raise ValueError("Unsupported field")
                return [dataset]
            raise AssertionError(method)
        with patch.object(host,"rpc",side_effect=rpc), \
             patch.object(host.subprocess,"run",return_value=SimpleNamespace(
                 returncode=0,stdout=b"1234567890123456\n")) as zfs:
            result = host.owner_ha_identity_check()
            self.assertTrue(result["checks"]["default_guid_matches_native"])
            self.assertFalse(result["checks"]["explicit_dataset_query"])
            self.assertTrue(result["checks"]["native_guid_reported"])
            self.assertTrue(all(type(v) is bool for v in result["checks"].values()))
            self.assertNotIn(source,str(result))
            self.assertNotIn(uuid,str(result))
            self.assertNotIn("1234567890123456",str(result))
            zfs.assert_called_once()
            row["name"] = "legacy"
            zfs.reset_mock()
            self.assertFalse(host.owner_ha_identity_check()["checks"]["vm_identity"])
            zfs.assert_not_called()


if __name__ == "__main__":
    unittest.main()
