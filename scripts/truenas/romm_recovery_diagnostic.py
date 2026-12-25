#!/usr/bin/env python3
"""Owner-only, fixed RomM recovery inventory. No production writes or execution
inside containers. Reports aggregate metadata, never filenames or secrets."""
import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import sys
import time

SOURCE = Path("/mnt/USB_Storage_Space/subvol-105-disk-1")
BACKUP = Path("/mnt/Backup/applications")
# Current post-cutover layout only; retained SATA appdata is not recovery evidence.
APPDATA = Path("/mnt/NVMe/appdata/romm")
REPLICA = Path("/mnt/Backup/NVMe-appdata/romm")
LIBRARY = SOURCE / "data/apps/romm"
COPY = BACKUP / "apps/romm"
SHADOWED = frozenset(("assets", "config", "library", "resources"))
MOUNTS = {
    ("bind", str(LIBRARY), "/romm/library"),
    ("bind", str(LIBRARY / "assets"), "/romm/assets"),
    ("bind", str(LIBRARY / "config"), "/romm/config"),
    ("bind", str(APPDATA / "resources"), "/romm/resources"),
    ("bind", str(APPDATA / "redis"), "/redis-data"),
}
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": "/root"}
DOCKER = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
MAX_OUTPUT = 1024 * 1024
MAX_ENTRIES = 100000
MAX_DEPTH = 32
MAX_ENV = 16384
HEX = re.compile(r"[0-9a-f]{64}")
SUCCESS = "Nightly backup completed successfully"
FAILURE = re.compile(r"Nightly backup FAILED at [a-z ]+ \(exit [0-9]+\)")
CRON = """ /bin/bash -c 'set -e; fail() { rc=$?; trap - ERR; msg="Nightly backup FAILED at $stage (exit $rc)"; echo "$msg" >&2; logger -p user.err -t homelab-backup "$msg" || true; exit "$rc"; }; trap fail ERR; stage="source mount check"; mountpoint -q /mnt/USB_Storage_Space/subvol-105-disk-1; stage="file backup mount check"; mountpoint -q /mnt/Backup/files; stage="application backup mount check"; mountpoint -q /mnt/Backup/applications; stage="source directory"; cd /mnt/USB_Storage_Space/subvol-105-disk-1/data; stage="personal files and audiobooks"; rsync -aHAX --numeric-ids --partial Stuff audiobooks /mnt/Backup/files/; stage="application files and configurations"; rsync -aHAX --numeric-ids --partial apps configs ansible_data /mnt/Backup/applications/; stage="completion logging"; logger -t homelab-backup "Nightly backup completed successfully"'""".strip()


def capture(args, timeout=20):
    """Bound child output and wall time, never emit raw output or stderr."""
    end = time.monotonic() + timeout
    data = bytearray()
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          stdin=subprocess.DEVNULL, env=ENV, start_new_session=True) as proc:
        try:
            with selectors.DefaultSelector() as sel:
                sel.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    remaining = end - time.monotonic()
                    if remaining <= 0 or not sel.select(remaining):
                        raise TimeoutError("Read timed out")
                    part = os.read(proc.stdout.fileno(), 65536)
                    if not part:
                        break
                    data.extend(part)
                    if len(data) > MAX_OUTPUT:
                        raise ValueError("Output bound exceeded")
            code = proc.wait(timeout=max(0.01, end - time.monotonic()))
            if code != 0:
                raise ValueError("Read command failed")
            return data.decode("utf-8")
        except BaseException:
            if proc.poll() is None:
                # Only the private process group created by this invocation.
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
            raise


def mount_rows():
    rows = []
    with open("/proc/self/mountinfo", encoding="utf-8") as inp:
        for i, line in enumerate(inp):
            if i >= 10000:
                raise ValueError("Mount inventory exceeds bound")
            left, right = line.rstrip("\n").split(" - ", 1)
            fields, fs = left.split(), right.split()
            unescape = lambda value: re.sub(r"\\([0-7]{3})",
                                           lambda m: chr(int(m[1], 8)), value)
            rows.append((int(fields[0]), Path(unescape(fields[4])),
                         fs[0], unescape(fs[1])))
    return rows


def canonical_dir(path):
    s = path.lstat()
    if not stat.S_ISDIR(s.st_mode) or path.resolve(strict=True) != path:
        raise ValueError("Expected canonical directory")
    return s


def mounted_dataset(path, rows):
    s = canonical_dir(path)
    matches = [row for row in rows if row[1] == path]
    if (len(matches) != 1 or matches[0][2:] != ("zfs", str(path.relative_to("/mnt")))
            or not os.path.ismount(path)):
        raise ValueError("Expected exact ZFS mount")
    return matches[0][0], s.st_dev, s.st_ino


def child_dir(root, path, rows):
    a, b = canonical_dir(root), canonical_dir(path)
    if root not in path.parents or a.st_dev != b.st_dev:
        raise ValueError("Unexpected child filesystem")
    if any(m == path or (root in m.parents and m in path.parents)
           or path in m.parents for _, m, _, _ in rows):
        raise ValueError("Nested mount in diagnostic scope")
    return b.st_dev, b.st_ino


def runtime():
    ids = capture(DOCKER + ["ps", "-q", "--no-trunc", "--filter",
                  "label=com.docker.compose.project=ix-romm",
                  "--filter", "label=com.docker.compose.service=romm"]).splitlines()
    if len(ids) != 1 or not HEX.fullmatch(ids[0]):
        raise ValueError("Expected one running RomM service")
    cid = ids[0]
    fields = capture(DOCKER + ["inspect", "--format",
        '{{.Id}} {{index .Config.Labels "com.docker.compose.project"}} '
        '{{index .Config.Labels "com.docker.compose.service"}} {{.State.Running}}',
        cid]).split()
    if fields != [cid, "ix-romm", "romm", "true"]:
        raise ValueError("Runtime identity mismatch")
    mounts = json.loads(capture(DOCKER + ["inspect", "--format", "{{json .Mounts}}", cid]))
    if not isinstance(mounts, list) or len(mounts) != 6:
        raise ValueError("Unexpected mount count")
    binds = {(m["Type"], m["Source"], m["Destination"]) for m in mounts
             if m.get("Type") == "bind"}
    vols = [m for m in mounts if m.get("Type") == "volume" and m.get("Destination") == "/romm"]
    if binds != MOUNTS or len(vols) != 1:
        raise ValueError("Unexpected RomM mount layout")
    volume = vols[0]
    name = volume.get("Name", "")
    if not HEX.fullmatch(name):
        raise ValueError("Expected generated local volume name")
    # No container environment, Compose content or full Docker inspection.
    info = json.loads(capture(DOCKER + ["volume", "inspect", "--format",
        '{"name":{{json .Name}},"driver":{{json .Driver}},"scope":{{json .Scope}},'
        '"mountpoint":{{json .Mountpoint}},"options":{{json .Options}}}', name]))
    root = Path(capture(DOCKER + ["info", "--format", "{{.DockerRootDir}}"]).strip())
    if not root.is_absolute() or root == Path("/") or root.resolve(strict=True) != root:
        raise ValueError("Unexpected Docker root")
    data = root / "volumes" / name / "_data"
    if (info != {"name": name, "driver": "local", "scope": "local",
                 "mountpoint": str(data), "options": info.get("options")}
            or info["options"] not in (None, {}) or volume.get("Source") != str(data)
            or volume.get("Driver") != "local"):
        raise ValueError("Unexpected volume backing")
    canonical_dir(data)
    return cid, name, data


def volume_inventory(path, rows):
    """Aggregate metadata only. Symlinks are counted but never traversed."""
    root = canonical_dir(path)
    if any(path in m.parents for _, m, _, _ in rows):
        raise ValueError("Nested volume mount")
    groups = {k: dict(entries=0, directories=0, regular_files=0,
                      logical_bytes=0, symlinks=0, other=0)
              for k in ("shadowed", "unshadowed")}
    count = 0
    deadline = time.monotonic() + 30
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY

    def walk(fd, depth, bucket=None):
        nonlocal count
        if depth > MAX_DEPTH:
            raise ValueError("Volume depth bound exceeded")
        before = os.fstat(fd)
        with os.scandir(fd) as entries:
            for entry in entries:
                count += 1
                if count > MAX_ENTRIES or time.monotonic() > deadline:
                    raise ValueError("Volume inventory bound exceeded")
                s = entry.stat(follow_symlinks=False)
                if s.st_dev != root.st_dev:
                    raise ValueError("Volume crosses filesystem")
                key = bucket or ("shadowed" if entry.name in SHADOWED else "unshadowed")
                group = groups[key]
                group["entries"] += 1
                if stat.S_ISDIR(s.st_mode):
                    group["directories"] += 1
                    new = os.open(entry.name, flags, dir_fd=fd)
                    try:
                        opened = os.fstat(new)
                        if (opened.st_dev, opened.st_ino) != (s.st_dev, s.st_ino):
                            raise ValueError("Directory changed")
                        walk(new, depth + 1, key)
                    finally:
                        os.close(new)
                elif stat.S_ISREG(s.st_mode):
                    group["regular_files"] += 1
                    group["logical_bytes"] += s.st_size
                elif stat.S_ISLNK(s.st_mode):
                    group["symlinks"] += 1
                else:
                    group["other"] += 1
        after = os.fstat(fd)
        if (before.st_mtime_ns, before.st_ctime_ns) != (after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("Directory changed during inventory")

    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if (opened.st_dev, opened.st_ino) != (root.st_dev, root.st_ino):
            raise ValueError("Volume root changed")
        walk(fd, 0)
    finally:
        os.close(fd)
    return groups


def legacy_locations(rows):
    src = mounted_dataset(SOURCE, rows)
    dst = mounted_dataset(BACKUP, rows)
    if src[1] == dst[1]:
        raise ValueError("Source and backup not independent datasets")
    for root, base in ((SOURCE, LIBRARY), (BACKUP, COPY)):
        for path in (base, base / "assets", base / "config"):
            child_dir(root, path, rows)
    return src, dst, child_dir(SOURCE, LIBRARY, rows), child_dir(BACKUP, COPY, rows)


def legacy_copy():
    rows = mount_rows()
    before = legacy_locations(rows)
    # No checksum pass over the entire library, no deletion, no remote shell,
    # no following symlinks, no filename output in the itemized projection.
    output = capture(["/usr/bin/rsync", "--dry-run", "--archive", "--hard-links",
                      "--acls", "--xattrs", "--numeric-ids", "--one-file-system",
                      "--itemize-changes", "--out-format=%i", "--stats", "--",
                      str(LIBRARY) + "/", str(COPY) + "/"], timeout=180)
    result = parse_rsync(output)
    if legacy_locations(mount_rows()) != before:
        raise ValueError("Legacy mounts changed")
    return result


def parse_rsync(output):
    transfers = re.findall(r"^Number of regular files transferred:\s*([0-9,]+)\s*$",
                           output, re.M)
    if len(transfers) != 1:
        raise ValueError("Expected unique transfer summary")
    # Itemized codes are 11 chars, no filenames. Any nonblank unrecognized
    # pre-summary line is ambiguous rather than silently treated as clean.
    pre, sep, _ = output.partition("Number of files:")
    if not sep:
        raise ValueError("Expected rsync stats")
    changes = [line for line in pre.splitlines() if line.strip()]
    if any(not re.fullmatch(r"[<>ch.][fdLDS][cstTpoguax+?. ]{9}", line)
           for line in changes):
        raise ValueError("Unexpected rsync itemization")
    n = int(transfers[0].replace(",", ""))
    return {"regular_files_needing_transfer": n, "itemized_changes": len(changes),
            "metadata_comparison_clean": n == 0 and not changes,
            "content_checksum_verified": False, "extra_backup_files_checked": False}


def cron_matches(rows):
    return (isinstance(rows, list) and len(rows) == 1 and
            isinstance(rows[0], dict) and rows[0].get("id") == 1 and
            rows[0].get("user") == "root" and rows[0].get("enabled") is True and
            rows[0].get("schedule") == {"minute": "0", "hour": "2", "dom": "*",
                                        "month": "*", "dow": "*"} and
            rows[0].get("command") == CRON)


def cron_review():
    rows = json.loads(capture(["/usr/bin/midclt", "call", "cronjob.query",
                               '[["id","=",1]]', '{"limit":2}']))
    return cron_matches(rows)


def journal_review(output, now):
    entries = []
    for line in output.splitlines():
        row = json.loads(line)
        msg = row.get("MESSAGE")
        if msg == SUCCESS or (isinstance(msg, str) and FAILURE.fullmatch(msg)):
            stamp = int(row["__REALTIME_TIMESTAMP"]) / 1000000
            if not 0 <= now - stamp <= 36 * 3600:
                continue
            entries.append((stamp, msg == SUCCESS))
    if not entries:
        return {"recent_success": False, "latest_outcome": "UNVERIFIED"}
    latest = max(stamp for stamp, _ in entries)
    outcomes = {ok for stamp, ok in entries if stamp == latest}
    success = outcomes == {True}
    return {"recent_success": success,
            "latest_outcome": "SUCCESS" if success else "FAILED_OR_AMBIGUOUS",
            "latest_marker_utc": dt.datetime.fromtimestamp(latest, dt.timezone.utc).isoformat()}


def journal():
    output = capture(["/usr/bin/journalctl", "--no-pager", "--quiet", "-t",
                      "homelab-backup", "--since=-36h", "-n", "64", "-o", "json"])
    return journal_review(output, time.time())


def env_bytes(root, name, rows):
    if root not in (APPDATA, REPLICA) or name not in ("romm.env", "database.env"):
        raise ValueError("Unreviewed env path")
    before = mounted_dataset(root, rows)
    private = root / "private"
    child_dir(root, private, rows)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    directory = os.open(private, flags)
    try:
        s = os.fstat(directory)
        if s.st_dev != before[1] or s.st_uid != 0 or s.st_mode & 0o077:
            raise ValueError("Unsafe private directory")
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as inp:
            st = os.fstat(inp.fileno())
            if (not stat.S_ISREG(st.st_mode) or st.st_dev != s.st_dev
                    or st.st_uid != 0 or st.st_mode & 0o077 or st.st_nlink != 1
                    or not 0 < st.st_size <= MAX_ENV):
                raise ValueError("Unsafe private file")
            data = inp.read(MAX_ENV + 1)
            after = os.fstat(inp.fileno())
            current = os.stat(name, dir_fd=directory, follow_symlinks=False)
            identity = lambda f: (f.st_dev, f.st_ino, f.st_size, f.st_mtime_ns, f.st_ctime_ns)
            if len(data) != st.st_size or identity(st) != identity(after) or identity(st) != identity(current):
                raise ValueError("Private file changed")
            return data
    finally:
        os.close(directory)


def env_digest(root, name, rows):
    return hashlib.sha256(env_bytes(root, name, rows)).digest()


def config_comparison():
    rows = mount_rows()
    roots = tuple(mounted_dataset(p, rows) for p in (APPDATA, REPLICA))
    if roots[0][1] == roots[1][1]:
        raise ValueError("Expected separate source and replica")
    values = {name: env_digest(APPDATA, name, rows) == env_digest(REPLICA, name, rows)
              for name in ("romm.env", "database.env")}
    if tuple(mounted_dataset(p, mount_rows()) for p in (APPDATA, REPLICA)) != roots:
        raise ValueError("Private env mounts changed")
    return {"both_env_files_match": all(values.values()), "compose_recovery_verified": False,
            "effective_runtime_env_verified": False}


def inspect_volume():
    before = runtime()
    rows = mount_rows()
    inventory = volume_inventory(before[2], rows)
    if runtime() != before or mount_rows() != rows:
        raise ValueError("Runtime or mount inventory changed")
    return inventory


def inspect_all():
    result = {"operation": "romm-owner-recovery-diagnostic", "observed_at_utc":
              dt.datetime.now(dt.timezone.utc).isoformat(), "execution_ready": False,
              "full_application_restore_verified": False}
    for name, fn in (("volume_inventory", inspect_volume),
                     ("legacy_cron_exact_match", cron_review),
                     ("legacy_journal", journal),
                     ("legacy_copy", legacy_copy),
                     ("private_env_comparison", config_comparison)):
        try:
            result[name] = fn()
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError,
                subprocess.SubprocessError, TimeoutError):
            result[name] = None
    result["diagnostic_completed"] = all(result[k] is not None for k in
        ("volume_inventory", "legacy_cron_exact_match", "legacy_journal",
         "legacy_copy", "private_env_comparison"))
    result["coverage"] = ("Live bounded metadata inventory; shadowed volume entries are not proven disposable. "
        "Legacy cron exact historical command and journal marker are not exclusive execution attribution. "
        "Rsync metadata dry-run does not verify file content or extra backup files. Private env byte equality "
        "does not prove Compose or effective runtime recovery. No full restore or update authority.")
    return result



# Explicit owner-only configuration capture. The default diagnostic remains
# read-only. No raw configuration or secret-bearing digest is sent to stdout.
RECOVERY_ROOT = Path("/mnt/Backup/system")
RECOVERY_PARENT = RECOVERY_ROOT / "romm-config-recovery"
SERVICE_FILES = {"romm": "romm.env", "romm-db": "database.env"}
SERVICE_REFS = {"romm": "rommapp/romm:latest", "romm-db": "mariadb:13.0"}
REQUIRED_KEYS = {
    "romm": {"DB_NAME", "DB_USER", "DB_PASSWD", "ROMM_AUTH_SECRET_KEY"},
    "romm-db": {"MARIADB_ROOT_PASSWORD", "MARIADB_DATABASE", "MARIADB_USER",
                "MARIADB_PASSWORD"},
}
ENV_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def canonical_ref(ref):
    if not isinstance(ref, str):
        raise ValueError("Unexpected image reference")
    return ref.removeprefix("docker.io/").removeprefix("index.docker.io/").removeprefix("library/")


def raw_env(data):
    """Only the fixed raw KEY=value format, no sourcing or interpolation."""
    if not isinstance(data, bytes) or b"\x00" in data or b"\r" in data:
        raise ValueError("Unsupported raw env encoding")
    values = {}
    for line in data.decode("utf-8").split("\n"):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or not ENV_KEY.fullmatch(key) or key in values:
            raise ValueError("Unsupported raw env entry")
        values[key] = value
    return values


def runtime_env(entries):
    if not isinstance(entries, list) or len(entries) > 1024:
        raise ValueError("Unexpected environment inventory")
    values = {}
    for entry in entries:
        if not isinstance(entry, str):
            raise ValueError("Unexpected environment entry")
        key, sep, value = entry.partition("=")
        if not sep or not ENV_KEY.fullmatch(key) or key in values:
            raise ValueError("Ambiguous effective environment")
        values[key] = value
    return values


def expected_env(service, config, data):
    # Support only the already reviewed absolute private raw env_file form.
    expected = str(APPDATA / "private" / SERVICE_FILES[service])
    files = config.get("env_file")
    if not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict):
        raise ValueError("Unreviewed env_file definition")
    entry = files[0]
    if (set(entry) - {"path", "format", "required"} or entry.get("path") != expected
            or entry.get("format") != "raw" or entry.get("required", True) is not True):
        raise ValueError("Unreviewed env_file definition")
    values = raw_env(data)
    overrides = config.get("environment", {})
    if not isinstance(overrides, dict):
        raise ValueError("Unreviewed environment definition")
    for key, value in overrides.items():
        if (not ENV_KEY.fullmatch(key) or not isinstance(value, str)
                or "$" in value or "\x00" in value):
            raise ValueError("Unreviewed environment override")
        values[key] = value
    if any(not values.get(key) for key in REQUIRED_KEYS[service]):
        raise ValueError("Required recovery setting absent")
    return values


def read_private_compose():
    rows = json.loads(capture(["/usr/bin/midclt", "call", "app.query",
        '[["id","=","romm"]]',
        '{"limit":2,"extra":{"retrieve_config":true,"include_app_schema":false}}']))
    if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
            or rows[0].get("id") != "romm" or rows[0].get("custom_app") is not True
            or rows[0].get("state") != "RUNNING"):
        raise ValueError("Expected running native custom app")
    config = rows[0].get("config")
    services = config.get("services") if isinstance(config, dict) else None
    if not isinstance(services, dict) or set(services) != set(SERVICE_FILES):
        raise ValueError("Unexpected private Compose service layout")
    if any(key in config for key in ("include", "volumes", "configs", "secrets")):
        raise ValueError("Unreviewed external Compose dependencies")
    for service in services.values():
        if (not isinstance(service, dict) or any(k in service for k in
                ("build", "extends", "volumes_from", "configs", "secrets", "develop"))):
            raise ValueError("Unreviewed Compose dependency")
    return config


def retained_image_pin(service, configured, image_id, info):
    ref = canonical_ref(configured)
    base = SERVICE_REFS[service]
    if not DIGEST.fullmatch(image_id) or not isinstance(info, dict):
        raise ValueError("Unverified image identity")
    if (info.get("id") != image_id or info.get("os") != "linux"
            or info.get("architecture") != "amd64"):
        raise ValueError("Unverified image platform")
    prefix = base.split(":")[0] + "@"
    refs = info.get("digests")
    if not isinstance(refs, list) or len(refs) > 32:
        raise ValueError("Unverified retained digests")
    digests = {r[len(prefix):] for raw in refs for r in [canonical_ref(raw)]
               if r.startswith(prefix) and DIGEST.fullmatch(r[len(prefix):])}
    if ref == base and len(digests) == 1:
        digest = next(iter(digests))
    elif ref.startswith(base + "@") and ref[len(base) + 1:] in digests:
        digest = ref[len(base) + 1:]
    else:
        raise ValueError("Unverified exact running image reference")
    return base + "@" + digest


def collect_service(service, config, data):
    ids = capture(DOCKER + ["ps", "-q", "--no-trunc", "--filter",
                  "label=com.docker.compose.project=ix-romm",
                  "--filter", "label=com.docker.compose.service=" + service]).splitlines()
    if len(ids) != 1 or not HEX.fullmatch(ids[0]):
        raise ValueError("Expected one exact running service")
    cid = ids[0]
    fields = capture(DOCKER + ["inspect", "--format",
        '{{.Id}} {{index .Config.Labels "com.docker.compose.project"}} '
        '{{index .Config.Labels "com.docker.compose.service"}} {{.State.Running}} '
        '{{.Image}} {{.Config.Image}}', cid]).split()
    if len(fields) != 6 or fields[:4] != [cid, "ix-romm", service, "true"]:
        raise ValueError("Runtime service identity mismatch")
    image_id, configured = fields[4:]
    if canonical_ref(config.get("image")) != canonical_ref(configured):
        raise ValueError("Private Compose image does not match runtime reference")
    info = json.loads(capture(DOCKER + ["image", "inspect", "--format",
        '{"id":{{json .Id}},"os":{{json .Os}},"architecture":{{json .Architecture}},'
        '"digests":{{json .RepoDigests}}}', image_id]))
    pin = retained_image_pin(service, configured, image_id, info)
    if service == "romm-db":
        mounts = json.loads(capture(DOCKER + ["inspect", "--format", "{{json .Mounts}}", cid]))
        if (not isinstance(mounts, list) or len(mounts) != 1
                or (mounts[0].get("Type"), mounts[0].get("Source"), mounts[0].get("Destination"))
                   != ("bind", str(APPDATA / "database"), "/var/lib/mysql")):
            raise ValueError("Unexpected database mount")
    actual = runtime_env(json.loads(capture(DOCKER + ["inspect", "--format",
                                                      "{{json .Config.Env}}", cid])))
    expected = expected_env(service, config, data)
    if any(actual.get(key) != value for key, value in expected.items()):
        raise ValueError("Effective environment differs from recovery configuration")
    # Image-provided environment defaults are not separately exported.
    return {"container_id": cid, "image_config_id": image_id, "configured_reference": configured,
            "retained_pin": pin}


def collect_config():
    layout = runtime()
    rows = mount_rows()
    source, replica = (mounted_dataset(p, rows) for p in (APPDATA, REPLICA))
    if source[1] == replica[1]:
        raise ValueError("Expected independent source and replica")
    config = read_private_compose()
    files = {name: env_bytes(APPDATA, name, rows) for name in SERVICE_FILES.values()}
    if any(env_bytes(REPLICA, name, rows) != data for name, data in files.items()):
        raise ValueError("Private env replica differs")
    identities = {service: collect_service(service, config["services"][service], files[name])
                  for service, name in SERVICE_FILES.items()}
    if identities["romm"]["container_id"] != layout[0]:
        raise ValueError("RomM identity changed")
    # Recheck source configuration, replica, service identity and effective
    # values before publication; no claim of cross-service quiescence.
    after = mount_rows()
    if (runtime() != layout or read_private_compose() != config
            or (mounted_dataset(APPDATA, after), mounted_dataset(REPLICA, after)) != (source, replica)
            or any(env_bytes(p, name, after) != data for name, data in files.items()
                   for p in (APPDATA, REPLICA))
            or any(collect_service(service, config["services"][service], files[name]) != identities[service]
                   for service, name in SERVICE_FILES.items())):
        raise ValueError("Recovery inputs changed during capture")
    return config, files, identities


def json_bytes(value):
    return (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def bundle_payload(config, files, identities):
    # Preserve the original exactly as structured API data; the derived
    # candidate changes only image references. It is NOT a tested restore.
    pinned = json.loads(json_bytes(config))
    for service, row in identities.items():
        pinned["services"][service]["image"] = row["retained_pin"]
    return {"compose-original.json": json_bytes(config), "compose-pinned.json": json_bytes(pinned),
            "runtime-images.json": json_bytes(identities), **files}


def private_directory(path, device, mode_private=True):
    st = canonical_dir(path)
    if (st.st_dev != device or st.st_uid != 0 or st.st_mode & 0o022
            or (mode_private and (stat.S_IMODE(st.st_mode) != 0o700))):
        raise ValueError("Unsafe recovery directory")
    return st


def publish_bundle(payload):
    """Create a new private local backup bundle; no overwrite or cleanup."""
    import tempfile
    roots = mount_rows()
    mount = mounted_dataset(RECOVERY_ROOT, roots)
    private_directory(RECOVERY_ROOT, mount[1], mode_private=False)
    for parent in RECOVERY_ROOT.parents:
        st = canonical_dir(parent)
        if st.st_uid != 0 or st.st_mode & 0o022:
            raise ValueError("Unsafe backup ancestor")
    RECOVERY_PARENT.mkdir(mode=0o700, exist_ok=True)
    private_directory(RECOVERY_PARENT, mount[1])
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    directory = Path(tempfile.mkdtemp(prefix=stamp + "-", dir=RECOVERY_PARENT))
    private_directory(directory, mount[1])
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    dirfd = os.open(directory, flags)
    try:
        if os.fstat(dirfd).st_dev != mount[1] or mounted_dataset(RECOVERY_ROOT, mount_rows()) != mount:
            raise ValueError("Backup mount changed")

        def write(name, data):
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dirfd)
            with os.fdopen(fd, "wb") as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dirfd)
            with os.fdopen(fd, "rb") as inp:
                st = os.fstat(inp.fileno())
                if (not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_dev != mount[1]
                        or stat.S_IMODE(st.st_mode) != 0o600 or st.st_nlink != 1
                        or inp.read(len(data) + 1) != data):
                    raise ValueError("Private recovery file verification failed")

        for name, data in payload.items():
            write(name, data)
        os.fsync(dirfd)
        if mounted_dataset(RECOVERY_ROOT, mount_rows()) != mount:
            raise ValueError("Backup mount changed")
        # Manifest contains private content hashes; keep it private too.
        # Its presence indicates completed local read-back, not an app restore.
        manifest = {"schema": 1, "operation": "romm-private-config-capture",
                    "captured_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
                    "files": {name: {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                              for name, data in payload.items()},
                    "full_application_restore_verified": False}
        write("manifest.json", json_bytes(manifest))
        os.fsync(dirfd)
        for path in (RECOVERY_PARENT, RECOVERY_ROOT):
            fd = os.open(path, flags)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        return directory.name
    finally:
        os.close(dirfd)


def capture_configuration():
    config, files, identities = collect_config()
    bundle = publish_bundle(bundle_payload(config, files, identities))
    return {"operation": "romm-private-config-capture", "passed": True,
            "private_bundle": bundle, "source_replica_env_equal": True,
            "configured_env_matches_runtime": True,
            "compose_original_and_pinned_candidate_saved": True,
            "running_image_pins": {name: row["retained_pin"] for name, row in identities.items()},
            "private_bundle_readback_verified": True, "compose_restore_tested": False,
            "full_application_restore_verified": False, "execution_ready": False,
            "coverage": "Private local independent copy of original structured Compose, two env files and exact "
                        "retained running image references. No image blobs, database restore, external "
                        "provider recovery or full application test. No deployment or update authority."}


def main():
    os.umask(0o077)
    if os.geteuid() != 0 or sys.argv[1:] not in ([], ["capture-config"]):
        print(json.dumps({"passed": False, "error": "Owner root invocation only"}))
        return 2
    if sys.argv[1:] == ["capture-config"]:
        try:
            result = capture_configuration()
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError,
                subprocess.SubprocessError, TimeoutError):
            result = {"operation": "romm-private-config-capture", "passed": False,
                      "error": "Recovery capture blocked; inspect locally. No raw config printed.",
                      "execution_ready": False}
        print(json.dumps(result, sort_keys=True))
        return 0 if result["passed"] else 1
    result = inspect_all()
    print(json.dumps(result, sort_keys=True))
    return 0 if result["diagnostic_completed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
