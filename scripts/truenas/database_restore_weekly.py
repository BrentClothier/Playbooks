#!/usr/bin/env python3
"""Owner-installed weekly restore runner; no generic command execution.

Run only the reviewed fixed helper, one app at a time. Save sanitized latest
attempt and last successful restore independently for each app.
"""
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time

BACKUP = Path("/mnt/Backup/system")
HELPER = BACKUP / "database_restore_verify.py"
HELPER_BLOB = "13fc48fb45e18f91d6a695b25d968c8d43825eb4"
EVIDENCE = BACKUP / "database-restore-evidence"
APPS = ("semaphore", "romm", "authentik", "mealie")
MEMORY_ERROR = "Host memory preflight failed."
RETRY_SECONDS = (60, 180)
MAX_OUTPUT = 16384
UTC = dt.timezone.utc
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}


def now():
    return dt.datetime.now(UTC).isoformat()


def directory(path, private=False):
    s = path.lstat()
    if (not stat.S_ISDIR(s.st_mode) or s.st_uid != 0
            or s.st_mode & (0o077 if private else 0o022)
            or path.resolve() != path):
        raise ValueError("Unsafe evidence path")
    return s.st_dev, s.st_ino


def private_file(s, device):
    if (not stat.S_ISREG(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o077
            or s.st_nlink != 1 or s.st_dev != device):
        raise ValueError("Unsafe helper or evidence file")


def verify_helper(device):
    fd = os.open(HELPER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as inp:
        private_file(os.fstat(inp.fileno()), device)
        data = inp.read(65537)
    if len(data) > 65536:
        raise ValueError("Unexpected helper size")
    blob = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
    if blob != HELPER_BLOB:
        raise ValueError("Installed verifier differs from reviewed source")


def decode_result(app, code, stdout, stderr):
    """Only the explicitly reviewed result fields may be persisted."""
    if len(stdout) + len(stderr) > MAX_OUTPUT:
        return {"app": app, "passed": False, "state": "INVALID_RESULT"}
    try:
        if code == 0 and not stderr.strip():
            obj = json.loads(stdout)
            stamp = dt.datetime.fromisoformat(obj["archive_utc"])
            keys = ("archive_bytes", "tables_read", "rows_counted")
            if (obj["app"] != app or obj["passed"] is not True
                    or obj["restore_tested"] is not True
                    or obj["archive_stable_during_test"] is not True
                    or obj["application_tested"] is not False
                    or obj["grants_tested"] is not False
                    or stamp.tzinfo is None or stamp > dt.datetime.now(UTC)
                    or any(type(obj[k]) is not int or obj[k] <= 0 for k in keys)):
                raise ValueError("Invalid success result")
            return {"app": app, "passed": True, "state": "RESTORE_VERIFIED",
                    "archive_utc": stamp.astimezone(UTC).isoformat(),
                    **{k: obj[k] for k in keys},
                    "restore_tested": True, "archive_stable_during_test": True,
                    "application_tested": False, "grants_tested": False}
        if code == 1 and not stdout.strip():
            obj = json.loads(stderr)
            if obj == {"passed": False, "error": MEMORY_ERROR}:
                return {"app": app, "passed": False, "state": "MEMORY_PREFLIGHT_BLOCKED"}
            stage = obj.get("failed_stage")
            if (obj.get("app") == app and obj.get("passed") is False
                    and obj.get("restore_tested") is False
                    and stage in ("archive", "scratch", "readiness", "import",
                                  "inventory", "cleanup", "archive_recheck")):
                return {"app": app, "passed": False, "state": "RESTORE_FAILED",
                        "failed_stage": stage}
            return {"app": app, "passed": False, "state": "HELPER_FAILED"}
    except (ValueError, TypeError, KeyError, AttributeError):
        pass
    return {"app": app, "passed": False, "state": "INVALID_RESULT"}


def scratch_clear():
    # Never clean up an unknown or interrupted container automatically.
    result = subprocess.run(
        ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", "ps", "-a",
         "--filter", "label=homelab.logical-restore-test", "--format", "{{.ID}}"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env=ENV, check=True, timeout=30)
    return not result.stdout.strip()


def run_app(app, revalidate):
    attempts = 0
    for delay in (0, *RETRY_SECONDS):
        if delay:
            time.sleep(delay)
        revalidate()
        if not scratch_clear():
            return {"app": app, "passed": False, "state": "SCRATCH_PRESENT",
                    "attempts": attempts, "checked_at_utc": now()}
        attempts += 1
        # The verifier has bounded internal operations and owns cleanup.
        # Do not impose an outer kill timeout that could orphan a database.
        result = subprocess.run(
            ["/usr/bin/python3", "-I", str(HELPER), "restore-test", app],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=ENV, check=False)
        out = decode_result(app, result.returncode, result.stdout, result.stderr)
        if not scratch_clear():
            out = {"app": app, "passed": False, "state": "SCRATCH_PRESENT"}
        if out["state"] != "MEMORY_PREFLIGHT_BLOCKED":
            break
    return {**out, "attempts": attempts, "checked_at_utc": now()}


def write_record(name, record, revalidate, device):
    # Only fixed per-app evidence filenames are used; no backup is replaced.
    if name not in {app + suffix for app in APPS for suffix in
                    ("-latest.json", "-last-success.json")}:
        raise ValueError("Invalid evidence name")
    revalidate()
    final = EVIDENCE / name
    try:
        private_file(final.lstat(), device)
    except FileNotFoundError:
        pass
    with tempfile.NamedTemporaryFile(dir=EVIDENCE, prefix=".record-", delete=False) as out:
        tmp = Path(out.name)
        try:
            out.write((json.dumps(record, sort_keys=True) + "\n").encode())
            out.flush()
            os.fsync(out.fileno())
            revalidate()
            os.replace(tmp, final)
            fd = os.open(EVIDENCE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            tmp.unlink(missing_ok=True)


# Only nonsecret state and UTC timestamps appear in marker names. JSON stays
# private. The reader can use filesystem.listdir/stat without downloading files.
MARKER_STATES = ("RESTORE_VERIFIED", "MEMORY_PREFLIGHT_BLOCKED", "RESTORE_FAILED",
                 "HELPER_FAILED", "INVALID_RESULT", "SCRATCH_PRESENT")
STAMP = r"[0-9]{8}T[0-9]{12}Z"


def marker_name(app, slot, record):
    if app not in APPS or slot not in ("latest", "last-success"):
        raise ValueError("Invalid marker slot")
    state = record["state"]
    if state not in MARKER_STATES or (slot == "last-success" and state != "RESTORE_VERIFIED"):
        raise ValueError("Invalid marker state")
    def stamp(value):
        parsed = dt.datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            raise ValueError("Missing marker timezone")
        return parsed.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    checked = stamp(record["checked_at_utc"])
    archive = stamp(record["archive_utc"]) if state == "RESTORE_VERIFIED" else "none"
    return f"{app}--{slot}--{state}--{checked}--{archive}.evidence"


def publish_marker(app, slot, record, revalidate, device):
    # A new marker is created before retiring the old marker. A crash can
    # leave duplicates; the MCP reader rejects them instead of guessing.
    name = marker_name(app, slot, record)
    prefix = app + "--" + slot + "--"
    pattern = re.compile(re.escape(prefix) + r"(?:" + "|".join(MARKER_STATES)
                         + r")--" + STAMP + r"--(?:" + STAMP + r"|none)\.evidence")
    root = EVIDENCE / "markers"
    revalidate()
    root.mkdir(mode=0o700, exist_ok=True)
    identity = directory(root, private=True)
    if identity[0] != device:
        raise ValueError("Unexpected marker mount")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if (os.fstat(fd).st_dev, os.fstat(fd).st_ino) != identity:
            raise ValueError("Marker directory changed")
        old = []
        with os.scandir(fd) as entries:
            for i, entry in enumerate(entries, 1):
                if i > 32:
                    raise ValueError("Marker inventory limit")
                if entry.name.startswith(prefix):
                    if not pattern.fullmatch(entry.name):
                        raise ValueError("Unexpected marker name")
                    s = entry.stat(follow_symlinks=False)
                    private_file(s, device)
                    if s.st_size != 2:
                        raise ValueError("Unexpected marker size")
                    old.append(entry.name)
        revalidate()
        if directory(root, private=True) != identity:
            raise ValueError("Marker directory changed")
        report = (EVIDENCE / (app + "-" + slot + ".json")).lstat()
        private_file(report, device)
        if name not in old:
            out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                          0o600, dir_fd=fd)
            with os.fdopen(out, "wb") as stream:
                stream.write(b"1\n")
                stream.flush()
                os.utime(stream.fileno(), ns=(report.st_atime_ns, report.st_mtime_ns))
                os.fsync(stream.fileno())
        for previous in old:
            if previous != name:
                # Retire only validated disposable telemetry markers.
                private_file(os.stat(previous, dir_fd=fd, follow_symlinks=False), device)
                os.unlink(previous, dir_fd=fd)
        os.fsync(fd)
    finally:
        os.close(fd)


def weekly():
    for path in reversed((BACKUP, *BACKUP.parents)):
        directory(path)
    if not os.path.ismount(BACKUP):
        raise ValueError("Backup dataset missing")
    base = directory(BACKUP)
    verify_helper(base[0])
    EVIDENCE.mkdir(mode=0o700, exist_ok=True)
    evidence = directory(EVIDENCE, private=True)
    if evidence[0] != base[0]:
        raise ValueError("Unexpected evidence mount")
    def revalidate():
        if (not os.path.ismount(BACKUP) or directory(BACKUP) != base
                or directory(EVIDENCE, private=True) != evidence):
            raise ValueError("Evidence mount changed")
        verify_helper(base[0])
    fd = os.open(EVIDENCE / ".weekly.lock",
                 os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        private_file(os.fstat(fd), base[0])
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        results = []
        for app in APPS:
            record = run_app(app, revalidate)
            if record["passed"]:
                write_record(app + "-last-success.json", record, revalidate, base[0])
                publish_marker(app, "last-success", record, revalidate, base[0])
            write_record(app + "-latest.json", record, revalidate, base[0])
            publish_marker(app, "latest", record, revalidate, base[0])
            results.append(record)
        return {"operation": "weekly-database-restore", "passed": all(r["passed"] for r in results),
                "apps": results, "completed_at_utc": now()}
    finally:
        os.close(fd)


def main():
    os.umask(0o077)
    if os.geteuid() != 0 or sys.argv[1:] != ["weekly"]:
        print(json.dumps({"passed": False, "error": "Invalid weekly invocation."}), file=sys.stderr)
        return 2
    try:
        result = weekly()
    except (OSError, ValueError, subprocess.SubprocessError):
        result = {"operation": "weekly-database-restore", "passed": False,
                  "error": "Weekly runner preflight or evidence publication failed."}
    print(json.dumps(result, sort_keys=True), file=sys.stdout if result["passed"] else sys.stderr)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
