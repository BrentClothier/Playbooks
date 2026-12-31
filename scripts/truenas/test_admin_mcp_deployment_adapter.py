import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from admin_mcp_deployment_adapter import Receipts, TUNNEL, TUNNEL_PIN, fingerprint, update_payload
from admin_mcp_deployment_policy import APP, EVIDENCE, plan_id

PREFIX = "ghcr.io/brentclothier/homelab-mcp@sha256:"


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.store = Receipts(self.path, owner=os.getuid())
        self.cfg = {"name":"ix-homelab-mcp", "services": {
            APP: {"image":PREFIX+"a"*64, "env_file":["/private/example"], "volumes":["example:/data"]},
            TUNNEL: {"image":TUNNEL_PIN, "environment":{"EXAMPLE":"synthetic"}}},
            "networks":{"default":{}}}
        self.fingerprint = fingerprint(self.cfg, "c"*64, "d"*64)
        self.plan = dict(version=1, app=APP, current_image=PREFIX+"a"*64,
                         target_image=PREFIX+"b"*64, release_commit="e"*40,
                         workflow_run=123, baseline_fingerprint=self.fingerprint,
                         issued_at=1000, expires_at=1500, operation="deploy", prior_receipt=None)

    def begin(self, receipt, plan=None):
        plan = self.plan if plan is None else plan
        return receipt.begin(plan, {"plan_id":plan_id(plan), "approved_at":1100},
                             dict.fromkeys(EVIDENCE, True), self.fingerprint, 1200)

    def test_exact_payload(self):
        expected = deepcopy(self.cfg)
        expected["services"][APP]["image"] = self.plan["target_image"]
        before = deepcopy(self.cfg)
        self.assertEqual(update_payload(self.cfg, self.plan),
                         [APP, {"custom_compose_config":expected}])
        self.assertEqual(self.cfg, before)

    def test_payload_rejects_wrong_layout(self):
        for change in ({"image":"latest"}, {"privileged":True}, {"build":"."}):
            cfg = deepcopy(self.cfg)
            cfg["services"][APP].update(change)
            with self.assertRaises(ValueError):
                update_payload(cfg, self.plan)
        cfg = deepcopy(self.cfg)
        cfg["services"][TUNNEL]["image"] = "wrong"
        with self.assertRaises(ValueError):
            update_payload(cfg, self.plan)

    def test_fingerprint_binds_every_input(self):
        changed = deepcopy(self.cfg)
        changed["services"][TUNNEL]["environment"]["EXAMPLE"] = "changed"
        self.assertNotEqual(self.fingerprint, fingerprint(changed,"c"*64,"d"*64))
        self.assertNotEqual(self.fingerprint, fingerprint(self.cfg,"e"*64,"d"*64))

    def test_persistent_pending_fences_every_plan(self):
        with self.store.locked() as r:
            first = self.begin(r)
        with self.store.locked() as r:
            self.assertEqual(r.read(first["plan_id"]), first)
            for plan in (self.plan, {**self.plan,"target_image":PREFIX+"f"*64}):
                with self.assertRaises(ValueError):
                    self.begin(r,plan)

    def test_transitions_and_replay(self):
        with self.store.locked() as r:
            ident = self.begin(r)["plan_id"]
            with self.assertRaises(ValueError):
                r.transition(ident,"job_recorded",True)
            r.transition(ident,"job_recorded",123)
            r.transition(ident,"job_success")
            r.transition(ident,"functional_review_passed")
        with self.store.locked() as r:
            self.assertEqual(r.read(ident)["state"],"COMPLETE")
            with self.assertRaises(ValueError):
                self.begin(r)

    def test_uncertain_blocks_new_plan(self):
        with self.store.locked() as r:
            ident = self.begin(r)["plan_id"]
            r.transition(ident,"uncertain")
            with self.assertRaises(ValueError):
                self.begin(r,{**self.plan,"target_image":PREFIX+"f"*64})

    def test_interrupted_file_blocks(self):
        (self.path/".pending-interrupted").touch(mode=0o600)
        with self.store.locked() as r, self.assertRaises(ValueError):
            self.begin(r)

    def test_symlink_receipt_denied(self):
        (self.path/(plan_id(self.plan)+".json")).symlink_to("/dev/null")
        with self.store.locked() as r, self.assertRaises(OSError):
            self.begin(r)

    def test_lock_contention(self):
        with self.store.locked(), self.assertRaises(BlockingIOError):
            with self.store.locked():
                self.fail("lock was not exclusive")

    def test_insecure_directory_denied(self):
        self.path.chmod(0o755)
        with self.assertRaises(ValueError):
            with self.store.locked():
                self.fail("unsafe directory accepted")


if __name__ == "__main__":
    unittest.main()
