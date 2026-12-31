"""Offline contract for future independent deployment controller.

No host I/O, subprocess, credentials, execution, or durable storage. Caller must
supply independently verified evidence and enforce root-only approval, locking,
durability, and job identity. A valid contract is not deployment authority.
"""
import hashlib
import json
import re

APP = "homelab-mcp"
IMAGE = re.compile(r"ghcr\.io/brentclothier/homelab-mcp@sha256:[0-9a-f]{64}")
HEX = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
MAX_AGE = 900
EVIDENCE = frozenset({
    "host_preflight", "exact_main_push_success", "registry_digest_verified",
    "candidate_cached", "prior_image_cached", "private_config_recovery_reviewed",
    "recovery_reviewed", "release_reviewed", "maintenance_exclusive",
})
FIELDS = frozenset({
    "version", "app", "current_image", "target_image", "release_commit",
    "workflow_run", "baseline_fingerprint", "issued_at", "expires_at",
    "operation", "prior_receipt",
})


def require(condition):
    if not condition:
        raise ValueError("Release contract rejected")


def integer(value):
    return type(value) is int and 0 < value < 2**63


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def plan_id(plan):
    require(type(plan) is dict and set(plan) == FIELDS)
    require(type(plan["version"]) is int and plan["version"] == 1 and plan["app"] == APP)
    require(all(matches(IMAGE, plan[k]) for k in ("current_image", "target_image")))
    require(plan["current_image"] != plan["target_image"])
    require(matches(COMMIT, plan["release_commit"]) and integer(plan["workflow_run"]))
    require(matches(HEX, plan["baseline_fingerprint"]))
    require(integer(plan["issued_at"]) and integer(plan["expires_at"]))
    require(0 < plan["expires_at"] - plan["issued_at"] <= MAX_AGE)
    require(plan["operation"] in ("deploy", "rollback"))
    if plan["operation"] == "deploy":
        require(plan["prior_receipt"] is None)
    else:
        require(matches(HEX, plan["prior_receipt"]))
    canonical = json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def validate_approval(plan, approval, evidence, observed_fingerprint, now, prior=None):
    """Validate exact inputs only; not authentication or permission enforcement."""
    ident = plan_id(plan)
    require(integer(now) and plan["issued_at"] <= now < plan["expires_at"])
    require(type(approval) is dict and set(approval) == {"plan_id", "approved_at"})
    require(approval["plan_id"] == ident and integer(approval["approved_at"]))
    require(plan["issued_at"] <= approval["approved_at"] <= now)
    require(observed_fingerprint == plan["baseline_fingerprint"])
    require(type(evidence) is dict and set(evidence) == EVIDENCE)
    require(all(value is True for value in evidence.values()))
    if plan["operation"] == "rollback":
        require(type(prior) is dict and set(prior) == {"plan_id", "state", "current_image", "target_image"})
        require(prior["plan_id"] == plan["prior_receipt"] and prior["state"] == "COMPLETE")
        require(prior["target_image"] == plan["current_image"]
                and prior["current_image"] == plan["target_image"])
    else:
        require(prior is None)
    return ident


def next_state(state, event):
    """Pure transition rules. Unknown/failure requires owner reconciliation.

    Persistent single-use fence and verified job/functional evidence belong to
    the future host adapter; event names alone are not such evidence.
    """
    transitions = {
        ("PENDING", "job_recorded"): "SUBMITTED",
        ("PENDING", "uncertain"): "REVIEW_REQUIRED",
        ("SUBMITTED", "job_success"): "VERIFY_REQUIRED",
        ("SUBMITTED", "job_failure"): "REVIEW_REQUIRED",
        ("SUBMITTED", "uncertain"): "REVIEW_REQUIRED",
        ("VERIFY_REQUIRED", "functional_review_passed"): "COMPLETE",
        ("VERIFY_REQUIRED", "uncertain"): "REVIEW_REQUIRED",
        ("VERIFY_REQUIRED", "functional_review_failed"): "REVIEW_REQUIRED",
    }
    require(isinstance(state, str) and isinstance(event, str) and (state, event) in transitions)
    return transitions[(state, event)]
