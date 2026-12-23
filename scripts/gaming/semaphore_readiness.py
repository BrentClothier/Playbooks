"""Authenticated host readiness, distinct from GPU/workload readiness."""
import errno
import ipaddress
import json
import os
import re
import socket
import subprocess
import time

from semaphore_power import connection_settings, settings, ssh_request, run, main

BOOT_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
STATES = {"initializing", "starting", "running", "degraded", "maintenance",
          "stopping", "offline", "unknown"}
WAIT_SECONDS = 180
POLL_SECONDS = 5


def probe(connection, timeout=15):
    try:
        p = ssh_request(*connection, "homelab-status", "status", timeout)
        if p.returncode != 0:
            return None
        obj = json.loads(p.stdout)
        if (not isinstance(obj, dict) or set(obj) !=
                {"schema", "operation", "boot_id", "system_state", "multi_user_active"}
                or type(obj["schema"]) is not int or obj["schema"] != 1
                or obj["operation"] != "status"
                or not isinstance(obj["boot_id"], str) or not BOOT_ID.fullmatch(obj["boot_id"])
                or not isinstance(obj["system_state"], str) or obj["system_state"] not in STATES
                or type(obj["multi_user_active"]) is not bool):
            return None
        return obj
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def ready(sample):
    return (sample is not None and sample["system_state"] == "running"
            and sample["multi_user_active"] is True)


def public(sample, confirmed=False):
    return {"power_state": "ONLINE" if sample is not None else "UNKNOWN",
            "state_verified": sample is not None,
            "system_state": sample["system_state"] if sample is not None else None,
            "host_ready": confirmed and ready(sample),
            "compute_ready": None,
            "coverage": "Authenticated SSH and systemd multi-user readiness only; "
                        "no GPU, Docker, workload, idle or physical-off proof."}


def wait_ready(connection, initial=None):
    # Two consecutive ready observations for the same boot, no cached success.
    deadline = time.monotonic() + WAIT_SECONDS
    previous = initial if ready(initial) else None
    last = initial
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        time.sleep(min(POLL_SECONDS, remaining))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        last = probe(connection, timeout=min(15, remaining))
        if ready(last) and previous is not None and last["boot_id"] == previous["boot_id"]:
            return public(last, confirmed=True)
        previous = last if ready(last) else None
    # Do not turn an old successful observation into a current assertion.
    return public(last if last is not None and time.monotonic() < deadline else None)


def wake(env):
    # Validate both credential sets before any packet can be sent.
    if settings(env)[0] != "wake":
        raise ValueError("Task operation mismatch")
    connection = connection_settings(env, "HOMELAB_STATUS")
    first = probe(connection)
    request = None
    if first is None:
        # Unknown may be off, unreachable or authentication failure. One
        # existing fixed WoL request only; never retry or infer physical off.
        try:
            request = run(env, "wake")
        except (OSError, ValueError, subprocess.SubprocessError):
            request = {"accepted": False, "host_acknowledged": None,
                       "outcome": "outcome_unknown"}
    result = wait_ready(connection, initial=first)
    result.update(operation="wake", wake_requested=request is not None,
                  request_accepted=request["accepted"] if request is not None else None,
                  host_acknowledged=request["host_acknowledged"] if request is not None else None,
                  request_outcome=request["outcome"] if request is not None else "not_requested")
    result["outcome"] = ("host_ready" if result["host_ready"] else "readiness_unverified")
    return result


def status_main():
    try:
        connection = connection_settings(os.environ, "HOMELAB_STATUS")
        first = probe(connection)
        # Status is read-only and short, not a three-minute wake wait.
        second = probe(connection) if ready(first) else first
        result = public(second, confirmed=ready(first) and ready(second)
                        and first["boot_id"] == second["boot_id"])
    except (OSError, ValueError, subprocess.SubprocessError):
        result = public(None)
    result.update(operation="status", outcome="host_ready" if result["host_ready"]
                  else "readiness_unverified")
    print(json.dumps(result, sort_keys=True))
    return 0 if result["host_ready"] else 1


def wake_main():
    flag = os.environ.get("HOMELAB_WAKE_VERIFY_READY", "false")
    if flag == "false":
        # Preserve the existing request-only task until the owner configures
        # and independently tests the new restricted credential.
        return main("wake")
    try:
        if flag != "true":
            raise ValueError("Invalid readiness gate")
        result = wake(os.environ)
    except (OSError, ValueError, subprocess.SubprocessError):
        result = public(None)
        result.update(operation="wake", wake_requested=False,
                      request_accepted=None, host_acknowledged=None,
                      request_outcome="not_requested", outcome="readiness_unverified")
    print(json.dumps(result, sort_keys=True))
    return 0 if result["host_ready"] else 1


# Phase 2: observed shutdown, never physical power-off proof.
SHUTDOWN_WAIT_SECONDS = 60
SHUTDOWN_MISSES = 3
SSH_CONNECT_SECONDS = 3


def ssh_endpoint_unreachable(host, timeout):
    """A fixed TCP/22 observation, not authentication or power telemetry."""
    try:
        with socket.create_connection((host, 22), timeout=timeout):
            return False
    except (TimeoutError, ConnectionRefusedError):
        return True
    except OSError as exc:
        # An unanswered LAN neighbor can report EHOSTUNREACH. A broken
        # local route, DNS, permission or other diagnostic error is unknown.
        return True if exc.errno == errno.EHOSTUNREACH else None


def wait_shutdown(connection, previous_boot):
    # Require three consecutive TCP failures separated by the polling interval.
    # An open endpoint with a failed authentication or malformed status is
    # not evidence of disappearance. A new boot is an explicit conflict.
    deadline = time.monotonic() + SHUTDOWN_WAIT_SECONDS
    misses = 0
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(POLL_SECONDS, remaining))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        unreachable = ssh_endpoint_unreachable(connection[0],
                                              min(SSH_CONNECT_SECONDS, remaining))
        if unreachable is True:
            misses += 1
            if misses >= SHUTDOWN_MISSES and time.monotonic() <= deadline:
                return True, None, "shutdown_acknowledged_ssh_unreachable"
            continue
        misses = 0
        remaining = deadline - time.monotonic()
        if unreachable is False and remaining > 0:
            sample = probe(connection, timeout=min(15, remaining))
            if sample is not None and sample["boot_id"] != previous_boot:
                return False, sample, "different_boot_observed"
    return False, None, "shutdown_observation_unverified"


def shutdown_result(sample=None):
    result = public(sample)
    result.update(operation="shutdown", accepted=False, host_acknowledged=None,
                  shutdown_requested=False, status_preflight_verified=False,
                  request_outcome="not_requested", shutdown_observed=False,
                  ssh_unreachable=None, physical_off_verified=False,
                  outcome="shutdown_preflight_unverified",
                  coverage="Authenticated pre-shutdown status, host acknowledgement "
                           "and bounded TCP/22 observations only; no physical-off proof.")
    return result


def shutdown(env):
    result = shutdown_result()
    op, host, pin, private = settings(env)
    connection = connection_settings(env, "HOMELAB_STATUS")
    # The two credentials must identify the same literal LAN IPv4 endpoint,
    # but remain distinct keys. No DNS ambiguity or additional scan targets.
    if (op != "shutdown" or connection[:2] != (host, pin)
            or private == connection[2]):
        raise ValueError("Shutdown/status identity mismatch")
    address = ipaddress.IPv4Address(host)
    if not address.is_private or address.is_loopback or address.is_unspecified:
        raise ValueError("Expected fixed private LAN IPv4 endpoint")
    first = probe(connection)
    if first is None or first["system_state"] not in {"running", "degraded"}:
        return result
    result["status_preflight_verified"] = True
    # No overlapping status SSH session while the host checks logind.
    result["shutdown_requested"] = True
    try:
        request = run(env, "shutdown")
    except (OSError, ValueError, subprocess.SubprocessError):
        request = {"accepted": False, "host_acknowledged": None,
                   "outcome": "outcome_unknown"}
    result.update(accepted=request["accepted"],
                  host_acknowledged=request["host_acknowledged"],
                  request_outcome=request["outcome"], outcome=request["outcome"])
    if "blocker" in request:
        result["blocker"] = request["blocker"]
    if request["host_acknowledged"] is not True:
        if result["outcome"] != "blocked":
            result["next_step"] = "Verify actual power state before retrying."
        return result
    # A valid affirmative response survives a nonzero SSH exit, but no
    # success is possible without a separate bounded disappearance check.
    try:
        observed, sample, outcome = wait_shutdown(connection, first["boot_id"])
    except (OSError, ValueError, subprocess.SubprocessError):
        observed, sample, outcome = False, None, "shutdown_observation_unverified"
    evidence = public(sample)
    for key in ("power_state", "state_verified", "system_state", "host_ready"):
        result[key] = evidence[key]
    result.update(shutdown_observed=observed,
                  ssh_unreachable=True if observed else None, outcome=outcome,
                  next_step=("Physical power-off remains unverified; "
                             "verify independently before any retry."))
    return result


def shutdown_main():
    flag = os.environ.get("HOMELAB_SHUTDOWN_VERIFY", "false")
    if flag == "false":
        return main("shutdown")
    try:
        if flag != "true":
            raise ValueError("Invalid shutdown verification gate")
        result = shutdown(os.environ)
    except (OSError, ValueError, subprocess.SubprocessError):
        result = shutdown_result()
    print(json.dumps(result, sort_keys=True))
    # Success means acknowledged shutdown + observed SSH disappearance,
    # not verified physical off. Unknown acknowledgement never passes.
    return 0 if result["shutdown_observed"] else 1
