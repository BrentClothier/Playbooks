import io
import json
import os
from copy import deepcopy
from pathlib import Path
import subprocess
import tempfile
import unittest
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

    def mock_apply(self, submit, now=1200, expected_plan_id=None):
        with patch.object(host,"inspect_receipts",return_value=self.store), \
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
             patch.object(host,"rpc") as rpc:
            result = host.remote_request(1,io.BytesIO(b"probe\n"))
            self.assertEqual(result,{"state":"REMOTE_READY","submission_attempted":False})
            apply.assert_not_called()
            observe.assert_called_once_with()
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


if __name__ == "__main__":
    unittest.main()
