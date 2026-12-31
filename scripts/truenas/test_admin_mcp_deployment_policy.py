import unittest
from copy import deepcopy

from admin_mcp_deployment_policy import EVIDENCE, plan_id, validate_approval, next_state

PREFIX = "ghcr.io/brentclothier/homelab-mcp@sha256:"


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.plan = dict(version=1, app="homelab-mcp", current_image=PREFIX+"a"*64,
                         target_image=PREFIX+"b"*64, release_commit="c"*40,
                         workflow_run=123, baseline_fingerprint="d"*64,
                         issued_at=1000, expires_at=1500, operation="deploy",
                         prior_receipt=None)
        self.evidence = dict.fromkeys(EVIDENCE, True)
        self.approval = dict(plan_id=plan_id(self.plan), approved_at=1100)

    def validate(self, **kw):
        args = dict(plan=self.plan, approval=self.approval, evidence=self.evidence,
                    observed_fingerprint="d"*64, now=1200)
        args.update(kw)
        return validate_approval(**args)

    def test_exact(self):
        self.assertEqual(self.validate(), self.approval["plan_id"])

    def test_expiry_and_clock(self):
        for now in (999, 1099, 1500, 1501, True):
            with self.subTest(now=now), self.assertRaises(ValueError):
                self.validate(now=now)

    def test_drift(self):
        with self.assertRaises(ValueError):
            self.validate(observed_fingerprint="e"*64)

    def test_missing_false_and_nonboolean_evidence(self):
        for key in EVIDENCE:
            for value in (False, 1, None):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    self.validate(evidence={**self.evidence, key:value})
            evidence = deepcopy(self.evidence)
            del evidence[key]
            with self.assertRaises(ValueError):
                self.validate(evidence=evidence)

    def test_modified_plan(self):
        with self.assertRaises(ValueError):
            self.validate(plan={**self.plan, "target_image":PREFIX+"e"*64})

    def test_wrong_app_tag_same_image_extra_fields(self):
        for change in ({"app":"other"}, {"target_image":"latest"},
                       {"target_image":self.plan["current_image"]},
                       {"extra":True}, {"version":True}, {"expires_at":2000}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                plan_id({**self.plan, **change})

    def test_rollback_exact_prior_complete(self):
        prior = dict(plan_id="e"*64, state="COMPLETE",
                     current_image=self.plan["target_image"], target_image=self.plan["current_image"])
        plan = {**self.plan, "operation":"rollback", "prior_receipt":prior["plan_id"]}
        approval = {**self.approval, "plan_id":plan_id(plan)}
        self.validate(plan=plan, approval=approval, prior=prior)
        for bad in (None, {**prior, "state":"SUBMITTED"}, {**prior,"current_image":PREFIX+"f"*64},
                    {**prior,"plan_id":"f"*64}):
            with self.assertRaises(ValueError):
                self.validate(plan=plan, approval=approval, prior=bad)

    def test_transitions(self):
        state = "PENDING"
        for event in ("job_recorded", "job_success", "functional_review_passed"):
            state = next_state(state, event)
        self.assertEqual(state, "COMPLETE")
        for state in ("PENDING", "SUBMITTED", "VERIFY_REQUIRED"):
            self.assertEqual(next_state(state, "uncertain"), "REVIEW_REQUIRED")
        for state, event in (("PENDING","job_success"), ("SUBMITTED","functional_review_passed"),
                             ("REVIEW_REQUIRED","job_recorded"), ("COMPLETE","job_recorded")):
            with self.assertRaises(ValueError):
                next_state(state,event)


if __name__ == "__main__":
    unittest.main()
