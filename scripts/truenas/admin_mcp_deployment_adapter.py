"""Candidate adapter primitives. No executable entrypoint or host RPC transport.

The future root-only host entrypoint must verify evidence, read approval from
protected local storage, verify ancestor ownership/ACLs/mount, and hold the
receipt lock across the final baseline recheck and submission. Do not expose
these primitives directly to remote callers.
"""
from contextlib import contextmanager
from copy import deepcopy
import fcntl
import hashlib
import json
import os
import re
import stat
import uuid

from admin_mcp_deployment_policy import (
    APP, HEX, IMAGE, integer, matches, next_state, plan_id, require,
    validate_approval,
)

TUNNEL = "openai-tunnel-client"
TUNNEL_PIN = "ghcr.io/openai/tunnel-client@sha256:41d7c85dab37797a3eaa17c41b94a7206dd0bc186fd361034c9ec3863596ff6c"
MAX_RECEIPT = 16384
STATES = {"PENDING", "SUBMITTED", "VERIFY_REQUIRED", "COMPLETE", "REVIEW_REQUIRED"}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def fingerprint(config, private_fingerprint, runtime_fingerprint):
    # Fingerprints must be computed locally by a future trusted observer.
    require(matches(HEX, private_fingerprint) and matches(HEX, runtime_fingerprint))
    return hashlib.sha256(canonical([config, private_fingerprint, runtime_fingerprint])).hexdigest()


def update_payload(config, plan):
    """Build but never submit the native app.update request.

    Shape follows the existing PCTX controller. The actual installed native
    method and complete effective layout still require read-only validation.
    """
    plan_id(plan)
    require(type(config) is dict and set(config) <= {"name", "version", "services", "networks"})
    require(config.get("name", "ix-homelab-mcp") == "ix-homelab-mcp")
    services = config.get("services")
    require(type(services) is dict and set(services) == {APP, TUNNEL})
    require(all(type(s) is dict for s in services.values()))
    require(services[APP].get("image") == plan["current_image"])
    require(services[TUNNEL].get("image") == TUNNEL_PIN)
    require(not any(s.get(k) for s in services.values() for k in
                    ("build", "extends", "provider", "privileged", "devices",
                     "volumes_from", "post_start", "pre_stop", "pid", "ipc",
                     "cap_add", "device_cgroup_rules")))
    after = deepcopy(config)
    after["services"][APP]["image"] = plan["target_image"]
    return [APP, {"custom_compose_config": after}]


def validate_receipt(row, ident):
    require(type(row) is dict and set(row) == {"plan", "plan_id", "state", "job_id", "binding"})
    require(row["plan_id"] == ident == plan_id(row["plan"]) and row["state"] in STATES)
    binding = row["binding"]
    require(binding is None or (type(binding) is dict and set(binding) == {"submitted_at", "job_floor", "target_config_hash", "private_hash", "runtime_settings_hash", "target_image_id"} and integer(binding["submitted_at"]) and integer(binding["job_floor"]) and all(matches(HEX, binding[k]) for k in ("target_config_hash", "private_hash", "runtime_settings_hash", "target_image_id"))))
    job = row["job_id"]
    require(job is None or integer(job))
    if binding is not None and job is not None:
        require(job > binding["job_floor"])
    if row["state"] == "PENDING":
        require(job is None)
    elif row["state"] in {"SUBMITTED", "VERIFY_REQUIRED", "COMPLETE"}:
        require(integer(job))
    return row


class Receipts:
    """Private single-writer receipt store; callers must use locked().

    Existing directory must be owner-private and on the verified persistent
    filesystem. The future entrypoint must additionally verify all ancestors,
    native ACLs and mount identity. owner defaults to root; tests use their UID.
    """
    def __init__(self, directory, owner=0):
        self.directory = directory
        self.owner = owner

    def _check(self, fd, directory=False):
        s = os.fstat(fd)
        require(s.st_uid == self.owner and stat.S_IMODE(s.st_mode) == (0o700 if directory else 0o600))
        require(stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode) and s.st_nlink == 1)

    @contextmanager
    def locked(self):
        dfd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            self._check(dfd, directory=True)
            lock = os.open(".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=dfd)
            try:
                self._check(lock)
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os.fsync(dfd)
                yield LockedReceipts(self, dfd)
            finally:
                os.close(lock)
        finally:
            os.close(dfd)


class LockedReceipts:
    def __init__(self, store, dfd):
        self.store, self.dfd = store, dfd

    def read(self, ident):
        require(matches(HEX, ident))
        fd = os.open(ident + ".json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.dfd)
        with os.fdopen(fd, "rb") as f:
            self.store._check(f.fileno())
            raw = f.read(MAX_RECEIPT + 1)
        require(0 < len(raw) <= MAX_RECEIPT)
        return validate_receipt(json.loads(raw), ident)

    def _write(self, row, initial=False):
        ident = row["plan_id"]
        validate_receipt(row, ident)
        raw = canonical(row) + b"\n"
        require(len(raw) <= MAX_RECEIPT)
        final = ident + ".json"
        name = final if initial else ".pending-" + uuid.uuid4().hex
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.dfd)
        with os.fdopen(fd, "wb") as f:
            self.store._check(f.fileno())
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        if not initial:
            os.replace(name, final, src_dir_fd=self.dfd, dst_dir_fd=self.dfd)
        os.fsync(self.dfd)

    def begin(self, plan, approval, evidence, observed_fingerprint, now, binding=None):
        # Inspect every receipt; malformed or interrupted temp files fail closed.
        # Never delete a receipt to permit another deployment.
        rows = {}
        for name in os.listdir(self.dfd):
            if name == ".lock":
                continue
            require(re.fullmatch(r"[0-9a-f]{64}\.json", name))
            ident = name[:-5]
            rows[ident] = self.read(ident)
            require(rows[ident]["state"] == "COMPLETE")
        prior = None
        if plan.get("operation") == "rollback":
            previous = rows.get(plan.get("prior_receipt"))
            require(previous is not None)
            prior = {"plan_id": previous["plan_id"], "state": previous["state"],
                     "current_image": previous["plan"]["current_image"],
                     "target_image": previous["plan"]["target_image"]}
        ident = validate_approval(plan, approval, evidence, observed_fingerprint, now, prior)
        require(ident not in rows)
        row = {"plan": deepcopy(plan), "plan_id": ident, "state": "PENDING", "job_id": None, "binding": deepcopy(binding)}
        self._write(row, initial=True)
        return row

    def transition(self, ident, event, job_id=None):
        # Event authority and exact job identity must be checked by trusted
        # host adapter, not supplied over SSH. This merely persists transitions.
        row = self.read(ident)
        state = next_state(row["state"], event)
        if event == "job_recorded":
            require(integer(job_id) and row["job_id"] is None)
            row["job_id"] = job_id
        else:
            require(job_id is None)
        row["state"] = state
        self._write(row)
        return row
