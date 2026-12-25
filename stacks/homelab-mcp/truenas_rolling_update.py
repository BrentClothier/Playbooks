"""Fixed rolling image review and opt-in Semaphore application-only pilot.

Read-only plans do not authorize writes. The pilot preserves pinned database
and prepare images and requires owner-prepared cold recovery points.
"""
import asyncio
import copy
import hashlib
import time
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx
import truenas_read as tn
from truenas_nvme import replicated_snapshot
from truenas_catalog_upgrade import save
import truenas_routine_backup as routine

DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
PARENT = "USB_Storage_Space/appdata"
BACKUP = "Backup/appdata"
# Keep the SATA defaults for other migration previews. Semaphore now uses
# only the verified NVMe layout and its dedicated replication task.
SEMAPHORE_SOURCE = "NVMe/appdata"
SEMAPHORE_BACKUP = "Backup/NVMe-appdata"
SEMAPHORE_REPLICA_DATASETS = ("semaphore", "semaphore/config", "semaphore/database")
PROFILES = {
    "semaphore": {
        "services": {
            "semaphore": ("semaphoreui/semaphore", "latest"),
            "postgres": ("library/postgres", "16-trixie"),
        },
        "datasets": ("semaphore/config", "semaphore/database"),
    },
    "romm": {
        "services": {"romm": ("rommapp/romm", "latest"),
                     "romm-db": ("library/mariadb", "13.0")},
        "datasets": ("romm/database", "romm/resources", "romm/redis"),
    },
}
ACCEPT = ", ".join((
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
))
MAX_BODY = 2 * 1024 * 1024


def digest(value):
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise ValueError("Invalid image digest.")
    return value


def sha(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def registry_name(repo):
    return repo.removeprefix("library/")


def canonical(ref):
    if not isinstance(ref, str):
        return None
    ref = ref.removeprefix("docker.io/").removeprefix("index.docker.io/")
    return ref.removeprefix("library/")


def platform_descriptor(index):
    rows = index.get("manifests")
    if not isinstance(rows, list) or len(rows) > 200:
        raise ValueError("Invalid image index.")
    matches = [r for r in rows if isinstance(r, dict)
               and isinstance(r.get("platform"), dict)
               and r["platform"].get("os") == "linux"
               and r["platform"].get("architecture") == "amd64"
               and r["platform"].get("variant") in (None, "")]
    if len(matches) != 1:
        raise ValueError("Expected one Linux amd64 manifest.")
    return digest(matches[0].get("digest"))


async def bounded_json(client, url, **kwargs):
    async with client.stream("GET", url, **kwargs) as response:
        response.raise_for_status()
        parts = bytearray()
        async for part in response.aiter_bytes():
            parts.extend(part)
            if len(parts) > MAX_BODY:
                raise ValueError("Registry response exceeds bound.")
        raw = bytes(parts)
        obj = json.loads(raw)
        if not isinstance(obj, dict):
            raise ValueError("Unexpected registry object.")
        return obj, sha(raw), response.headers.get("Docker-Content-Digest")


async def registry_candidate(repo, tag):
    # Callers cannot specify a host, repository, architecture, path or tag.
    if (repo, tag) not in {pair for spec in PROFILES.values()
                           for pair in spec["services"].values()}:
        raise ValueError("Unreviewed image reference.")
    async with httpx.AsyncClient(timeout=12, follow_redirects=False,
                                 trust_env=False) as client:
        token_obj, _, _ = await bounded_json(
            client, "https://auth.docker.io/token",
            params={"service": "registry.docker.io",
                    "scope": f"repository:{repo}:pull"})
        token = token_obj.get("token")
        if not isinstance(token, str) or not token or len(token) > 16384:
            raise ValueError("Invalid public registry token.")
        headers = {"Authorization": "Bearer " + token, "Accept": ACCEPT}
        base = f"https://registry-1.docker.io/v2/{repo}/manifests/"
        index, index_hash, reported = await bounded_json(client, base + tag, headers=headers)
        if reported != index_hash:
            raise ValueError("Registry manifest digest mismatch.")
        if "manifests" in index:
            manifest_hash = platform_descriptor(index)
            manifest, computed, reported = await bounded_json(
                client, base + manifest_hash, headers=headers)
            if computed != manifest_hash or reported != manifest_hash:
                raise ValueError("Platform manifest digest mismatch.")
        else:
            raise ValueError("Single manifest platform cannot be established by index.")
        config = manifest.get("config")
        if manifest.get("schemaVersion") != 2 or not isinstance(config, dict):
            raise ValueError("Invalid image manifest.")
        config_id = digest(config.get("digest"))
        return {"tag": registry_name(repo) + ":" + tag,
                "index_digest": index_hash, "platform_manifest_digest": manifest_hash,
                "image_config_id": config_id,
                "candidate_pin": registry_name(repo) + ":" + tag + "@" + manifest_hash}


def cached_image(rows, repo, tag):
    ref = registry_name(repo) + ":" + tag
    matches = [r for r in rows if isinstance(r, dict)
               and isinstance(r.get("repo_tags"), list)
               and ref in [canonical(x) for x in r["repo_tags"]]]
    if len(matches) != 1:
        return None
    row = matches[0]
    image_id = digest(row.get("id"))
    refs = row.get("repo_digests")
    if not isinstance(refs, list):
        return None
    digests = sorted({canonical(x).split("@", 1)[1] for x in refs
                      if isinstance(x, str) and canonical(x).startswith(
                          registry_name(repo) + "@")
                      and DIGEST.fullmatch(canonical(x).split("@", 1)[1])})
    if not digests:
        return None
    return {"image_config_id": image_id, "repo_digests": digests,
            "update_flag": row.get("update_available") is True}


def runtime_refs(app, spec):
    if app.get("custom_app") is not True or app.get("state") != "RUNNING":
        raise ValueError("Expected running custom application.")
    rows = app.get("active_workloads", {}).get("container_details")
    if not isinstance(rows, list) or len(rows) > 10:
        raise ValueError("Unexpected container inventory.")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Malformed container inventory.")
        service = row.get("service_name")
        if service == "prepare" and "semaphore" in spec["services"] and row.get("state") == "exited":
            ref = canonical(row.get("image"))
            if not isinstance(ref, str) or not re.fullmatch(
                    r"semaphoreui/semaphore:(?:latest|v2\.20\.23)(?:@sha256:[0-9a-f]{64})?", ref):
                raise ValueError("Unexpected prepare image.")
            continue
        if service not in spec["services"] or service in result:
            raise ValueError("Unexpected runtime service.")
        repo, tag = spec["services"][service]
        ref = canonical(row.get("image"))
        base = registry_name(repo) + ":" + tag
        if (row.get("state") != "running" or not isinstance(ref, str)
                or (ref != base and not (ref.startswith(base + "@")
                                          and DIGEST.fullmatch(ref[len(base) + 1:])))):
            raise ValueError("Unexpected runtime reference or state.")
        result[service] = ref
    if set(result) != set(spec["services"]):
        raise ValueError("Runtime service missing.")
    return result


async def replication_evidence(spec, *, source=PARENT, destination=BACKUP, task_id=None):
    # Internal fixed profile roots only; no caller-provided paths or task IDs.
    rows = await tn._read("replication.query", [])
    if not isinstance(rows, list):
        return False
    matches = [r for r in rows if isinstance(r, dict)
               and r.get("source_datasets") == [source]
               and r.get("target_dataset") == destination]
    if len(matches) != 1:
        return False
    task = matches[0]
    state, job = task.get("state"), task.get("job")
    if ((task_id is not None and task.get("id") != task_id)
            or task.get("enabled") is not True or task.get("recursive") is not True
            or task.get("auto") is not True or task.get("direction") != "PUSH"
            or task.get("transport") != "LOCAL" or not isinstance(state, dict)
            or state.get("state") != "FINISHED"
            or (job is not None and (not isinstance(job, dict)
                                     or job.get("state") != "SUCCESS"))):
        return False
    last = state.get("last_snapshot")
    if not isinstance(last, str) or last.count("@") != 1:
        return False
    ds, snap = last.split("@")
    if (not ds.startswith(source + "/") and ds != source) or not re.fullmatch(
            r"auto-[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}", snap):
        return False
    for leaf in spec["datasets"]:
        if not await replicated_snapshot(source + "/" + leaf, destination + "/" + leaf, snap):
            return False
    return True


EVIDENCE_ROOT = "/mnt/Backup/system/rolling-image-evidence"
MARKER = re.compile(r"([a-z0-9-]+)--([0-9a-f]{64})--([0-9a-f]{64})--([0-9a-f]{64})--([0-9]{10})\.marker")


def runtime_ids(app, spec):
    rows = app.get("active_workloads", {}).get("container_details", [])
    ids = {}
    for row in rows:
        service = row.get("service_name")
        if service in spec["services"]:
            ident = row.get("id")
            if not isinstance(ident, str) or not re.fullmatch(r"[0-9a-f]{64}", ident) or service in ids:
                raise ValueError("Runtime container ID not verified.")
            ids[service] = ident
    if set(ids) != set(spec["services"]):
        raise ValueError("Runtime service IDs incomplete.")
    return ids


def marker_identity(name, ids, spec, rows, now):
    match = MARKER.fullmatch(name) if isinstance(name, str) else None
    if not match:
        raise ValueError("Invalid runtime evidence marker.")
    service, container, config, manifest, stamp = match.groups()
    if service not in ids or container != ids[service] or not 0 <= now - int(stamp) <= 900:
        raise ValueError("Stale or mismatched runtime identity marker.")
    repo = registry_name(spec["services"][service][0])
    config_id = "sha256:" + config
    manifest_id = "sha256:" + manifest
    images = [r for r in rows if isinstance(r, dict) and r.get("id") == config_id]
    if len(images) != 1 or not isinstance(images[0].get("repo_digests"), list) or (
            repo + "@" + manifest_id not in [canonical(x) for x in images[0]["repo_digests"]]):
        raise ValueError("Running image not matched to local retained repository digest.")
    return service, {"container_id": container, "image_config_id": config_id,
                     "repo_digest": manifest_id, "source_pin": repo + ":" + spec["services"][service][1] + "@" + manifest_id,
                     "observed_epoch": int(stamp)}


async def owner_runtime_evidence(profile, app, spec, rows):
    # Root-owned markers on the existing independent Backup/system dataset,
    # read through existing metadata RPCs. No file content or Docker access.
    try:
        ids = runtime_ids(app, spec)
        refs = runtime_refs(app, spec)
        root = await tn._dataset_root_stat("Backup/system")
        mount_id = root["stat"].get("mount_id")
        if type(mount_id) is not int:
            return None
        directory = EVIDENCE_ROOT + "/" + profile
        for path in (EVIDENCE_ROOT, directory):
            tn._restore_private_stat(await tn._read("filesystem.stat", [path]), path, mount_id, "DIRECTORY")
        async def listing():
            items = await tn._read("filesystem.listdir", [directory, [],
                         {"limit": 9, "select": ["name", "type"]}])
            if not isinstance(items, list) or len(items) != len(ids) or any(
                    not isinstance(r, dict) or r.get("type") != "FILE"
                    or not isinstance(r.get("name"), str) for r in items):
                raise ValueError("Runtime evidence publication incomplete.")
            return sorted(r["name"] for r in items)
        names = await listing()
        result = {}
        for name in names:
            service, identity = marker_identity(name, ids, spec, rows, int(time.time()))
            if service in result:
                raise ValueError("Duplicate runtime evidence.")
            if "@" in refs[service] and refs[service] != identity["source_pin"]:
                raise ValueError("Runtime evidence does not match configured image pin.")
            path = directory + "/" + name
            st = tn._restore_private_stat(await tn._read("filesystem.stat", [path]),
                                          path, mount_id, "FILE")
            if abs(st["mtime"] - identity["observed_epoch"]) > 90:
                raise ValueError("Runtime evidence timestamp mismatch.")
            result[service] = identity
        if set(result) != set(ids) or len({r["observed_epoch"] for r in result.values()}) != 1:
            return None
        current = await tn._installed_app(profile)
        if await listing() != names or runtime_ids(current, spec) != ids:
            return None
        if runtime_refs(current, spec) != refs:
            return None
        return result
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError):
        return None


async def preflight(profile):
    if profile not in PROFILES:
        raise ValueError("Unknown rolling image profile.")
    spec = PROFILES[profile]
    app = await tn._installed_app(profile)
    refs = runtime_refs(app, spec)
    rows = await tn._read("app.image.query", [[], {"limit": 201}])
    if not isinstance(rows, list) or len(rows) >= 201:
        raise ValueError("Local image inventory incomplete.")
    evidence = await owner_runtime_evidence(profile, app, spec, rows)
    images = []
    for service, (repo, tag) in spec["services"].items():
        cached = cached_image(rows, repo, tag)
        try:
            async with asyncio.timeout(35):
                candidate = await registry_candidate(repo, tag)
        except (httpx.HTTPError, ValueError, TypeError, KeyError, TimeoutError):
            candidate = None
        identity = evidence.get(service) if evidence else None
        images.append({"service": service, "runtime_reference": refs[service],
                       "cached_image": cached, "registry_candidate": candidate,
                       "cached_image_differs": (cached["image_config_id"] !=
                            candidate["image_config_id"] if cached and candidate else None),
                       "running_identity": identity,
                       "running_image_id_verified": identity is not None,
                       "running_image_differs": (identity["image_config_id"] != candidate["image_config_id"]
                                                 if identity and candidate else None)})
    archive = await tn._db_archive_evidence(profile)
    restore = await tn._db_restore_evidence(profile)
    try:
        if profile == "romm":
            # Never count retained pre-cutover SATA snapshots as live NVMe coverage.
            romm_layout(app)
            replica = await romm_replication_evidence()
        else:
            replica = await semaphore_replication_evidence(app)
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError):
        replica = False
    return {"profile": profile, "images": images,
            "fresh_archive": archive.get("archive_metadata_verified") is True
                and archive.get("fresh_within_36h") is True,
            "latest_restore_verified": restore.get("evidence_metadata_verified") is True
                and restore.get("last_success_within_8d") is True
                and (restore.get("latest_attempt") or {}).get("state") == "RESTORE_VERIFIED",
            "recent_matching_replica_snapshots": replica,
            "execution_ready": False,
            "blockers": ([] if evidence else ["RUNNING_IMAGE_ID_UNVERIFIED"]) +
                        (["REGISTRY_CANDIDATE_UNAVAILABLE"] if any(not i["registry_candidate"] for i in images) else []) +
                        ["SEPARATE_EXECUTION_PREFLIGHT_REQUIRED" if profile == "semaphore" else "WRITE_WORKFLOW_NOT_IMPLEMENTED"],
            "coverage": "Read-only registry and cached rolling-tag comparison; no pull, update, "
                        "application health proof or release review. Running identity requires fresh owner-published markers; "
                        "a configured pin alone is not running-image attestation."}


async def _private_plan(profile, service):
    """Return public preview and private context only to internal callers."""
    if profile not in PROFILES or service not in PROFILES[profile]["services"]:
        raise ValueError("Unknown rolling image service.")
    result = await preflight(profile)
    images = {row["service"]: row for row in result["images"]}
    blockers = []
    if any(not row.get("running_image_id_verified") for row in images.values()):
        blockers.append("RUNNING_IMAGE_ID_UNVERIFIED")
    target = images[service]
    if target.get("running_image_differs") is not True:
        blockers.append("DIFFERENT_TARGET_NOT_VERIFIED")
    if not all(result.get(k) is True for k in ("fresh_archive", "latest_restore_verified",
                                               "recent_matching_replica_snapshots")):
        blockers.append("RECOVERY_EVIDENCE_INCOMPLETE")
    changes = []
    plan_id = None
    private = None
    if not blockers:
        rows = await tn._read("app.query", [[["id", "=", profile]], {"limit": 2,
            "extra": {"retrieve_config": True, "include_app_schema": False}}])
        if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
                or rows[0].get("id") != profile):
            raise ValueError("Expected exact private application config.")
        app = rows[0]
        refs = runtime_refs(app, PROFILES[profile])
        if any(refs[k] != v["runtime_reference"] for k, v in images.items()):
            raise ValueError("Runtime references changed during image review.")
        ids = runtime_ids(app, PROFILES[profile])
        if any(ids[k] != v["running_identity"]["container_id"] for k, v in images.items()):
            raise ValueError("Running containers changed during image review.")
        config = app.get("config")
        services = config.get("services") if isinstance(config, dict) else None
        if not isinstance(services, dict):
            raise ValueError("Private custom Compose unavailable.")
        expected = set(images)
        if profile == "semaphore" and "prepare" in services:
            prepare = services["prepare"]
            if (not isinstance(prepare, dict) or not re.fullmatch(
                    r"(?:docker\.io/)?semaphoreui/semaphore:[A-Za-z0-9_.-]+@sha256:[0-9a-f]{64}",
                    prepare.get("image", ""))):
                blockers.append("PREPARE_IMAGE_NOT_IMMUTABLY_REVIEWED")
            expected.add("prepare")
        if set(services) != expected:
            raise ValueError("Unexpected private Compose services.")
        modified = copy.deepcopy(config)
        for name, row in images.items():
            original = services[name]
            if not isinstance(original, dict) or canonical(original.get("image")) != row["runtime_reference"]:
                raise ValueError("Private Compose and runtime reference mismatch.")
            pin = (row["registry_candidate"]["candidate_pin"] if name == service
                   else row["running_identity"]["source_pin"])
            modified["services"][name]["image"] = pin
            changes.append({"service": name, "before": row["runtime_reference"], "after": pin,
                            "target_service": name == service})
        if not blockers:
            # Private config bytes remain server-side. Hash binds the exact
            # before and after config; no caller-supplied YAML or image.
            payload = json.dumps({"profile": profile, "service": service, "before": config,
                                  "after": modified, "container_ids": ids},
                                 sort_keys=True, separators=(",", ":"), allow_nan=False)
            plan_id = hashlib.sha256(payload.encode()).hexdigest()
            private = {"before": config, "after": modified, "images": images,
                       "container_ids": ids, "app": app}
    return {"profile": profile, "service": service, "image_changes": changes,
            "plan_id": plan_id, "plan_available": plan_id is not None,
            "execution_ready": False,
            "blockers": blockers + ["OWNER_RELEASE_AND_HELPER_REVIEW_REQUIRED",
                                    "TRACKED_BACKUP_AND_CONSISTENT_SNAPSHOTS_REQUIRED",
                                    "SEPARATE_EXECUTION_PREFLIGHT_REQUIRED" if (profile, service) == ("semaphore", "semaphore") else "WRITE_WORKFLOW_NOT_IMPLEMENTED"],
            "coverage": "Private image-only draft; pins non-target services to their observed old digests. "
                        "No config, secrets, image pull, stop, update, rollback or helper changes."}, private


async def update_plan(profile, service):
    preview, _ = await _private_plan(profile, service)
    return preview


# First execution pilot: only Semaphore application image, not PostgreSQL.
# No caller-provided YAML, target digest, snapshot path, command or RPC.
EXEC_PROFILE = "semaphore"
EXEC_ROOT = Path("/data")
EXEC_LOCK = asyncio.Lock()
EXEC_LEAVES = tuple(SEMAPHORE_SOURCE + "/" + leaf for leaf in PROFILES[EXEC_PROFILE]["datasets"])
HEX = re.compile(r"[0-9a-f]{64}")


def exec_profile(profile):
    if profile != EXEC_PROFILE:
        raise ValueError("Only the Semaphore application-image pilot is supported.")


def exec_enabled(profile):
    exec_profile(profile)
    return (os.getenv("TRUENAS_ADMIN_ENABLED") == "true" and
            os.getenv("TRUENAS_ROLLING_SEMAPHORE_ENABLED") == "true")


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode()).hexdigest()


def exec_path(plan_id):
    if not isinstance(plan_id, str) or not HEX.fullmatch(plan_id):
        raise ValueError("Exact rolling execution plan ID required.")
    return EXEC_ROOT / ("rolling-semaphore-" + plan_id + ".json")


def exec_load(plan_id):
    path = exec_path(plan_id)
    if not path.exists() and not path.is_symlink():
        return None
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 16384:
            raise ValueError()
        r = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(r, dict) or r.get("profile") != EXEC_PROFILE or r.get("plan_id") != plan_id
                or r.get("state") not in {"PENDING", "SUCCESS", "FAILED", "ABORTED", "VERIFIED", "COMPLETE"}
                or not HEX.fullmatch(r.get("target_hash", ""))
                or not HEX.fullmatch(r.get("source_hash", ""))
                or tn._utc_parse(r.get("submitted_at")) is None
                or tn._utc_parse(r.get("backup_archive_utc")) is None
                or type(r.get("backup_job_id")) is not int or r["backup_job_id"] < 1
                or (r.get("job_id") is not None and (type(r["job_id"]) is not int or r["job_id"] < 1))
                or (r["state"] != "PENDING" and r.get("job_id") is None)
                or set(r.get("expected_ids", {})) != {"semaphore", "postgres"}
                or set(r.get("expected_refs", {})) != {"semaphore", "postgres"}
                or set(r.get("source_container_ids", {})) != {"semaphore", "postgres"}
                or any(not HEX.fullmatch(x) for x in r["source_container_ids"].values())):
            raise ValueError()
        for key, (repo, tag) in PROFILES[EXEC_PROFILE]["services"].items():
            digest(r["expected_ids"][key])
            if not re.fullmatch(re.escape(registry_name(repo) + ":" + tag + "@") + DIGEST.pattern,
                                r["expected_refs"][key]):
                raise ValueError()
        if not re.fullmatch(r"semaphoreui/semaphore:[A-Za-z0-9_.-]+@sha256:[0-9a-f]{64}", r.get("prepare_ref", "")):
            raise ValueError()
        snaps = r.get("snapshots")
        if (not isinstance(snaps, list) or len(snaps) != len(EXEC_LEAVES)
                or any(not isinstance(s, list) or len(s) != 3
                       or s[0] != ds + "@" + recovery_name({"job_id": r["backup_job_id"]})
                       or type(s[1]) is not int or s[1] <= 0
                       or type(s[2]) is not int or s[2] <= 0
                       for s, ds in zip(snaps, EXEC_LEAVES))):
            raise ValueError()
        if r["state"] in {"VERIFIED", "COMPLETE"} and tn._utc_parse(r.get("verified_at")) is None:
            raise ValueError()
        if r["state"] == "COMPLETE" and (type(r.get("postbackup_job_id")) is not int
                or r["postbackup_job_id"] <= 0 or r["postbackup_job_id"] == r["backup_job_id"]
                or tn._utc_parse(r.get("post_archive_utc")) is None):
            raise ValueError()
        return r
    except (ValueError, TypeError, KeyError, OSError):
        raise RuntimeError("Rolling receipt invalid; owner inspection required.") from None


def prior_clear(backup_job_id):
    paths = list(EXEC_ROOT.glob("rolling-semaphore-*.json"))
    if len(paths) >= 128:
        return False
    for path in paths:
        match = re.fullmatch(r"rolling-semaphore-([0-9a-f]{64})\.json", path.name)
        if not match:
            return False
        r = exec_load(match[1])
        if not r or r["state"] != "COMPLETE" or r["backup_job_id"] == backup_job_id:
            return False
    return True


async def tracked_backup():
    r = routine.load(EXEC_PROFILE)
    if not r or r["state"] != "COMPLETE":
        return None
    stamp = tn._utc_parse(r["new_archive_utc"])
    evidence = await tn._db_archive_evidence(EXEC_PROFILE)
    if (stamp is None or not 0 <= (tn._utc_now() - stamp).total_seconds() <= 7200
            or evidence.get("archive_metadata_verified") is not True
            or tn._utc_parse(evidence.get("latest_archive_utc")) != stamp):
        return None
    return r


def recovery_name(backup):
    return "before-rolling-semaphore-" + str(backup["job_id"])


async def cold_points(backup):
    """Verify owner-prepared snapshots by identity and age, not quiescence."""
    pools = await tn._read("pool.query", [])
    if not isinstance(pools, list) or not all(any(isinstance(p, dict) and p.get("name") == name
            and p.get("status") == "ONLINE" and p.get("healthy") is True for p in pools)
            for name in ("NVMe", "Backup")):
        raise ValueError("Source and independent backup pools must be healthy.")
    result = []
    for ds in EXEC_LEAVES:
        for name in (ds, SEMAPHORE_BACKUP + ds[len(SEMAPHORE_SOURCE):]):
            row = await tn._exact_dataset(name)
            if int(row.get("available", {}).get("rawvalue", 0)) < 2 * 1024**3:
                raise ValueError("Insufficient recovery headroom.")
        children = await tn._read("pool.dataset.query", [[["id", "^", ds + "/"]],
                        {"limit": 1, "extra": {"flat": True, "retrieve_user_props": False}}])
        if children != []:
            raise ValueError("Unexpected nested source datasets.")
        ident = ds + "@" + recovery_name(backup)
        rows = await tn._read("pool.snapshot.query", [[["id", "=", ident]],
                          {"limit": 2, "extra": {"properties": ["guid", "creation"]}}])
        if not isinstance(rows, list) or len(rows) != 1 or rows[0].get("id") != ident:
            raise ValueError("Exact owner-prepared recovery snapshot missing.")
        guid = tn._snapshot_number(rows[0], "guid")
        created = tn._snapshot_number(rows[0], "creation")
        if (not guid or not created or created < tn._utc_parse(backup["new_archive_utc"]).timestamp()
                or not 0 <= tn._utc_now().timestamp() - created <= 7200):
            raise ValueError("Recovery snapshot identity or freshness unverified.")
        result.append([ident, guid, created])
    if abs(result[0][2] - result[1][2]) > 120:
        raise ValueError("Recovery snapshots not from the same bounded maintenance window.")
    return result


def exact_pilot_config(private):
    before, after = private["before"], private["after"]
    if set(before.get("services", {})) != {"semaphore", "postgres", "prepare"}:
        raise ValueError("Unexpected Semaphore Compose layout.")
    services = before["services"]
    if any(k in before for k in ("include", "volumes")) or any(
            any(k in s for k in ("build", "extends", "volumes_from")) for s in services.values()):
        raise ValueError("Unsupported Compose storage or build indirection.")
    expected = copy.deepcopy(before)
    expected["services"]["semaphore"]["image"] = after["services"]["semaphore"]["image"]
    if expected != after:
        raise ValueError("Non-target services must already be pinned; only app image may change.")
    for name, (repo, tag) in PROFILES[EXEC_PROFILE]["services"].items():
        ref = canonical(services[name]["image"])
        if not re.fullmatch(re.escape(registry_name(repo) + ":" + tag + "@") + DIGEST.pattern, ref):
            raise ValueError("Both existing app and database images must be immutable.")
    prepare = canonical(services["prepare"]["image"])
    if not re.fullmatch(r"semaphoreui/semaphore:[A-Za-z0-9_.-]+@sha256:[0-9a-f]{64}", prepare):
        raise ValueError("Prepare image must remain exactly pinned.")
    return prepare


def exact_runtime_mounts(app, prepare):
    expected = {"semaphore": {("/mnt/" + EXEC_LEAVES[0], "/persistent", "bind")},
                "prepare": {("/mnt/" + EXEC_LEAVES[0], "/persistent", "bind")},
                "postgres": {("/mnt/" + EXEC_LEAVES[1], "/var/lib/postgresql/data", "bind")}}
    rows = app.get("active_workloads", {}).get("container_details")
    if not isinstance(rows, list) or len(rows) != 3:
        raise ValueError("Unexpected Semaphore service inventory.")
    seen = set()
    for row in rows:
        service = row.get("service_name")
        mounts = row.get("volume_mounts")
        if service not in expected or service in seen or not isinstance(mounts, list) or len(mounts) != 1:
            raise ValueError("Unexpected runtime mount inventory.")
        if {(m.get("source"), m.get("destination"), m.get("type", m.get("type_"))) for m in mounts} != expected[service]:
            raise ValueError("Runtime mount differs from fixed recovery coverage.")
        if service == "prepare" and (row.get("state") != "exited" or canonical(row.get("image")) != prepare):
            raise ValueError("Prepare service identity changed.")
        seen.add(service)


async def semaphore_replication_evidence(app):
    """Require the exact NVMe runtime mounts and all three recent replica identities."""
    runtime_refs(app, PROFILES["semaphore"])
    rows = app.get("active_workloads", {}).get("container_details")
    if not isinstance(rows, list):
        return False
    prepare_rows = [r for r in rows if isinstance(r, dict)
                    and r.get("service_name") == "prepare"]
    if len(prepare_rows) != 1:
        return False
    prepare = canonical(prepare_rows[0].get("image"))
    if not isinstance(prepare, str) or not re.fullmatch(
            r"semaphoreui/semaphore:[A-Za-z0-9_.-]+@sha256:[0-9a-f]{64}", prepare):
        return False
    exact_runtime_mounts(app, prepare)
    return await replication_evidence({"datasets": SEMAPHORE_REPLICA_DATASETS},
                                      source=SEMAPHORE_SOURCE, destination=SEMAPHORE_BACKUP,
                                      task_id=3)


async def execution_context(profile):
    exec_profile(profile)
    preview, private = await _private_plan(profile, "semaphore")
    backup = await tracked_backup()
    result = {"profile": profile, "enabled": exec_enabled(profile), "plan_available": False,
              "image_changes": preview["image_changes"], "blockers": [], "confirmation": None,
              "required_snapshot_name": recovery_name(backup) if backup else None}
    if private is None:
        result["blockers"].append("DIGEST_BOUND_PLAN_UNAVAILABLE")
        result["blockers"].extend(x for x in preview["blockers"] if x not in {
            "OWNER_RELEASE_AND_HELPER_REVIEW_REQUIRED", "TRACKED_BACKUP_AND_CONSISTENT_SNAPSHOTS_REQUIRED",
            "SEPARATE_EXECUTION_PREFLIGHT_REQUIRED"})
    if backup is None:
        result["blockers"].append("FRESH_TRACKED_ROUTINE_BACKUP_REQUIRED")
    if result["blockers"]:
        return result, None
    try:
        prepare = exact_pilot_config(private)
        exact_runtime_mounts(private["app"], prepare)
        snapshots = await cold_points(backup)
        if not prior_clear(backup["job_id"]):
            raise ValueError("Prior rolling attempt unresolved or backup already used.")
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError):
        result["blockers"].append("EXACT_CONFIG_MOUNTS_RECOVERY_OR_PRIOR_ATTEMPT_UNVERIFIED")
        return result, None
    images = private["images"]
    refs = {name: canonical(private["after"]["services"][name]["image"]) for name in images}
    ids = {name: (row["registry_candidate"]["image_config_id"] if name == "semaphore"
                  else row["running_identity"]["image_config_id"]) for name, row in images.items()}
    record = {"profile": profile, "source_hash": fingerprint(private["before"]),
              "target_hash": fingerprint(private["after"]), "backup_job_id": backup["job_id"],
              "backup_archive_utc": backup["new_archive_utc"], "expected_refs": refs,
              "expected_ids": ids, "prepare_ref": prepare, "snapshots": snapshots,
              "source_container_ids": private["container_ids"]}
    plan_id = fingerprint([preview["plan_id"], record])
    record["plan_id"] = plan_id
    result.update(plan_available=True, plan_id=plan_id, confirmation="rolling:semaphore:" + plan_id,
                  recovery_snapshots=[x[0] for x in snapshots], backup_job_id=backup["job_id"])
    return result, (record, private["after"])


async def execute(profile, confirmation, release_reviewed=False, recovery_reviewed=False):
    if not exec_enabled(profile) or release_reviewed is not True or recovery_reviewed is not True:
        raise ValueError("Explicit opt-in, release/config and cold recovery review required.")
    tn._write_credentials()
    async with EXEC_LOCK, routine.LOCK:
        plan, private = await execution_context(profile)
        if private is None or not plan["plan_available"] or confirmation != plan["confirmation"]:
            raise ValueError("Fresh exact execution confirmation required.")
        record, config = private
        # Recheck recovery identities and the exact private config immediately
        # before fencing. No broad write scope, no silent source drift.
        backup = await tracked_backup()
        if (not backup or backup["job_id"] != record["backup_job_id"]
                or backup["new_archive_utc"] != record["backup_archive_utc"]
                or await cold_points(backup) != record["snapshots"]):
            raise ValueError("Backup or recovery snapshots changed before submission.")
        rows = await tn._read("app.query", [[["id", "=", EXEC_PROFILE]], {"limit": 2,
                          "extra": {"retrieve_config": True, "include_app_schema": False}}])
        if (not isinstance(rows, list) or len(rows) != 1 or rows[0].get("id") != EXEC_PROFILE
                or fingerprint(rows[0].get("config")) != record["source_hash"]
                or runtime_ids(rows[0], PROFILES[EXEC_PROFILE]) != record["source_container_ids"]):
            raise ValueError("Source configuration or containers changed before submission.")
        runtime_refs(rows[0], PROFILES[EXEC_PROFILE])
        exact_runtime_mounts(rows[0], record["prepare_ref"])
        # Fence persists before request. No retry, rollback or generic action.
        record.update(state="PENDING", submitted_at=tn._utc_now().isoformat(), job_id=None)
        path = exec_path(record["plan_id"])
        save(path, record, initial=True)
        jid = await tn._admin_exchange("app.update", [EXEC_PROFILE, {"custom_compose_config": config}])
        if type(jid) is not int or jid < 1:
            raise RuntimeError("Update submission outcome unknown; inspect before retry.")
        record["job_id"] = jid
        save(path, record)
        return {"profile": profile, "plan_id": record["plan_id"], "job_id": jid, "state": "SUBMITTED"}


async def exec_job(record):
    jid = record.get("job_id")
    if type(jid) is not int:
        return "SUBMISSION_UNKNOWN"
    async with asyncio.timeout(20):
        async with tn._ADMIN_SESSION.use(tn._write_credentials()) as session:
            rows = await session.call("core.get_jobs", [[["id", "=", jid]], {"limit": 2}])
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return "UNKNOWN"
    row = rows[0]
    args = row.get("arguments")
    if (row.get("id") != jid or row.get("method") != "app.update" or not isinstance(args, list)
            or not args or args[0] != EXEC_PROFILE):
        return "IDENTITY_UNVERIFIED"
    state, started = row.get("state"), row.get("time_started")
    if isinstance(started, dict):
        try:
            millis = started.get("$date")
            if type(millis) not in (float, int):
                return "IDENTITY_UNVERIFIED"
            started = datetime.fromtimestamp(millis / 1000, timezone.utc).isoformat()
        except (ValueError, OverflowError, OSError):
            return "IDENTITY_UNVERIFIED"
    stamp = tn._utc_parse(started)
    if state == "WAITING" and stamp is None:
        return state
    if (stamp is None or (stamp - tn._utc_parse(record["submitted_at"])).total_seconds() < -5
            or state not in {"WAITING", "RUNNING", "SUCCESS", "FAILED", "ABORTED"}):
        return "IDENTITY_UNVERIFIED"
    return state


async def target_verified(record):
    try:
        rows = await tn._read("app.query", [[["id", "=", EXEC_PROFILE]], {"limit": 2,
                         "extra": {"retrieve_config": True, "include_app_schema": False}}])
        if not isinstance(rows, list) or len(rows) != 1 or rows[0].get("id") != EXEC_PROFILE:
            return False
        app = rows[0]
        spec = PROFILES[EXEC_PROFILE]
        if (fingerprint(app["config"]) != record["target_hash"]
                or runtime_refs(app, spec) != record["expected_refs"]):
            return False
        exact_runtime_mounts(app, record["prepare_ref"])
        inventory = await tn._read("app.image.query", [[], {"limit": 201}])
        if not isinstance(inventory, list) or len(inventory) >= 201:
            return False
        evidence = await owner_runtime_evidence(EXEC_PROFILE, app, spec, inventory)
        return bool(evidence and {k: v["image_config_id"] for k, v in evidence.items()} == record["expected_ids"])
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError):
        return False


async def _exec_status(profile, plan_id):
    exec_profile(profile)
    record = exec_load(plan_id)
    if record is None:
        return {"profile": profile, "state": "NOT_STARTED"}
    path = exec_path(plan_id)
    state = record["state"]
    if state == "PENDING":
        state = await exec_job(record)
        if state in {"SUCCESS", "FAILED", "ABORTED"}:
            record["state"] = state
            save(path, record)
    verified = None
    if state in {"SUCCESS", "VERIFIED", "COMPLETE"}:
        verified = await target_verified(record)
        if verified and state == "SUCCESS":
            record.update(state="VERIFIED", verified_at=tn._utc_now().isoformat())
            save(path, record)
            state = "VERIFIED"
    return {"profile": profile, "plan_id": plan_id, "job_id": record["job_id"],
            "state": state, "runtime_verified": verified,
            "coverage": "Tracked job, exact private config, mount and owner image identity markers; not login or restore proof. Publish fresh markers after deployment. No retry."}


async def finish(profile, plan_id, confirmation, functional_reviewed=False):
    if not exec_enabled(profile) or functional_reviewed is not True or confirmation != "finish:semaphore:" + plan_id:
        raise ValueError("Explicit opt-in, exact confirmation and owner functional review required.")
    async with EXEC_LOCK:
        status = await _exec_status(profile, plan_id)
        record = exec_load(plan_id)
        if status["state"] != "VERIFIED" or status["runtime_verified"] is not True:
            raise ValueError("Verified updated runtime required.")
        backup = await tracked_backup()
        if (not backup or backup["job_id"] == record["backup_job_id"]
                or tn._utc_parse(backup["submitted_at"]) < tn._utc_parse(record["verified_at"])):
            raise ValueError("Fresh tracked post-update backup started after runtime verification required.")
        record.update(state="COMPLETE", postbackup_job_id=backup["job_id"],
                      post_archive_utc=backup["new_archive_utc"])
        save(exec_path(plan_id), record)
        return {"profile": profile, "plan_id": plan_id, "state": "COMPLETE",
                "postbackup_job_id": backup["job_id"], "coverage": "Owner functional review and new archive metadata; not full restore proof."}



# Fixed recovery inventory, not an update authorization or generic path reader.
ROMM_SOURCE = "NVMe/appdata"
ROMM_BACKUP = "Backup/NVMe-appdata"
ROMM_ROOT = ROMM_SOURCE + "/romm"
ROMM_REPLICA = ROMM_BACKUP + "/romm"
ROMM_DATASETS = ("romm", "romm/database", "romm/resources", "romm/redis")
ROMM_LEGACY = "USB_Storage_Space/subvol-105-disk-1"
ROMM_LIBRARY = "/mnt/" + ROMM_LEGACY + "/data/apps/romm"
ROMM_MOUNTS = {
    "romm": (
        ("bind", "/mnt/" + ROMM_ROOT + "/resources", "/romm/resources"),
        ("bind", "/mnt/" + ROMM_ROOT + "/redis", "/redis-data"),
        ("bind", ROMM_LIBRARY, "/romm/library"),
        ("bind", ROMM_LIBRARY + "/assets", "/romm/assets"),
        ("bind", ROMM_LIBRARY + "/config", "/romm/config"),
        ("volume", None, "/romm"),
    ),
    "romm-db": (("bind", "/mnt/" + ROMM_ROOT + "/database", "/var/lib/mysql"),),
}


def romm_layout(app):
    """Return an internal identity only for the exact reviewed runtime layout."""
    spec = PROFILES["romm"]
    refs = runtime_refs(app, spec)
    ids = runtime_ids(app, spec)
    for row in app["active_workloads"]["container_details"]:
        service = row["service_name"]
        mounts = row.get("volume_mounts")
        expected = ROMM_MOUNTS[service]
        if not isinstance(mounts, list) or len(mounts) != len(expected):
            raise ValueError("Unexpected RomM mount count.")
        actual = []
        for raw in mounts:
            mount = tn._mount_projection(raw)
            actual.append((mount["type"], mount["source"], mount["destination"]))
        if len(set(actual)) != len(actual) or set(actual) != set(expected):
            raise ValueError("Unexpected RomM mount layout.")
    return ids, refs


async def romm_roots():
    for leaf in ROMM_DATASETS:
        await tn._dataset_root_stat(ROMM_SOURCE + "/" + leaf)
    return True


async def romm_replication_evidence():
    # Only the established local NVMe replication task; all four exact recent
    # GUID/creation matches must exist, including the private-env parent.
    return await replication_evidence({"datasets": ROMM_DATASETS},
                                      source=ROMM_SOURCE, destination=ROMM_BACKUP,
                                      task_id=3)


async def romm_private_metadata(dataset):
    # Callers cannot choose paths. Only fixed, nonempty protected env metadata.
    if dataset not in (ROMM_ROOT, ROMM_REPLICA):
        raise ValueError("Unexpected RomM dataset.")
    root = await tn._dataset_root_stat(dataset)
    mount_id = root["stat"].get("mount_id")
    if type(mount_id) is not int:
        return False
    base = "/mnt/" + dataset + "/private"
    for path, kind in ((base, "DIRECTORY"), (base + "/romm.env", "FILE"),
                       (base + "/database.env", "FILE")):
        tn._restore_private_stat(await tn._read("filesystem.stat", [path]),
                                 path, mount_id, kind)
    return True


async def romm_legacy_metadata():
    root = await tn._dataset_root_stat(ROMM_LEGACY)
    mount_id = root["stat"].get("mount_id")
    if type(mount_id) is not int:
        return False
    for path in (ROMM_LIBRARY, ROMM_LIBRARY + "/assets", ROMM_LIBRARY + "/config"):
        row = await tn._read("filesystem.stat", [path])
        if (not isinstance(row, dict) or row.get("realpath") != path
                or row.get("type") != "DIRECTORY" or row.get("is_mountpoint") is not False
                or row.get("mount_id") != mount_id):
            return False
    return True


async def romm_legacy_cron_metadata():
    rows = await tn._read("cronjob.query", [[["id", "=", 1]], {"limit": 2}])
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return False
    row = rows[0]
    # Schedule alone never establishes command scope or successful copying.
    return (row.get("id") == 1 and row.get("enabled") is True
            and row.get("schedule") == {"minute": "0", "hour": "2",
                                       "dom": "*", "month": "*", "dow": "*"})


async def romm_archive_metadata():
    row = await tn._db_archive_evidence("romm")
    return row.get("archive_metadata_verified") is True and row.get("fresh_within_36h") is True


async def romm_restore_metadata():
    row = await tn._db_restore_evidence("romm")
    return (row.get("evidence_metadata_verified") is True
            and row.get("last_success_within_8d") is True
            and (row.get("latest_attempt") or {}).get("state") == "RESTORE_VERIFIED")


async def romm_recovery_preflight():
    # No caller arguments, writes, raw config, volume contents, or cron commands.
    checks = {}
    async def check(name, awaitable):
        try:
            async with asyncio.timeout(60):
                checks[name] = await awaitable is True
        except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError, TimeoutError):
            checks[name] = None  # unavailable/ambiguous, not an affirmative check

    identity = None
    try:
        identity = romm_layout(await tn._installed_app("romm"))
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError):
        pass
    await check("source_dataset_roots", romm_roots())
    await check("recent_matching_appdata_replica", romm_replication_evidence())
    await check("fresh_logical_archive", romm_archive_metadata())
    await check("recent_isolated_restore_evidence", romm_restore_metadata())
    await check("private_env_source_metadata", romm_private_metadata(ROMM_ROOT))
    await check("private_env_replica_metadata", romm_private_metadata(ROMM_REPLICA))
    await check("legacy_bind_directory_metadata", romm_legacy_metadata())
    await check("legacy_cron_schedule_metadata", romm_legacy_cron_metadata())
    try:
        checks["stable_exact_runtime_mounts"] = (
            identity is not None and identity == romm_layout(await tn._installed_app("romm")))
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError):
        checks["stable_exact_runtime_mounts"] = None
    blockers = [name.upper() + "_UNVERIFIED" for name, value in checks.items() if value is not True]
    blockers.extend(("ROMM_VOLUME_CONTENTS_UNCLASSIFIED", "LEGACY_COPY_SCOPE_AND_COMPLETION_UNVERIFIED",
                     "PRIVATE_CONFIG_RECOVERY_UNVERIFIED", "FULL_APPLICATION_RESTORE_UNVERIFIED",
                     "WRITE_WORKFLOW_NOT_IMPLEMENTED"))
    return {"profile": "romm", "observed_at": tn._utc_now().isoformat(), "checks": checks,
            "mount_classes": {"appdata": ["/romm/resources", "/redis-data", "/var/lib/mysql"],
                              "legacy": ["/romm/library", "/romm/assets", "/romm/config"],
                              "unclassified_volume": ["/romm"]}
                             if checks["stable_exact_runtime_mounts"] is True else None,
            "expected_appdata_source": ROMM_ROOT, "expected_appdata_replica": ROMM_REPLICA,
            "expected_replication_task": 3,
            "legacy_copy_verified": False, "private_config_recovery_verified": False,
            "volume_contents_classified": False, "full_application_restore_verified": False,
            "execution_ready": False, "blockers": blockers,
            "coverage": "Fixed NVMe appdata and SATA legacy runtime layout; recent matching NVMe replica identities, logical archive, prior isolated database restore marker and protected env metadata only. Retained SATA appdata is not current coverage. Owner-side volume classification, legacy copy, private configuration and application smoke-test evidence are separate and not ingested here. Unverified fields mean not established by this action, not that an owner test failed. No contents, quiescence, full recovery proof, offsite or write workflow."}

def register(mcp):
    @mcp.tool
    async def truenas_romm_recovery_preflight():
        """Read fixed RomM recovery evidence and explicit unverified volume, legacy copy and configuration gaps. No writes."""
        return await romm_recovery_preflight()

    @mcp.tool
    async def truenas_rolling_image_preflight(profile: str):
        """Compare fixed custom app rolling tags with registry digests and backup evidence. No pull or update."""
        return await preflight(profile)

    @mcp.tool
    async def truenas_rolling_update_plan(profile: str, service: str):
        """Preview digest-bound custom app image-only changes without exposing private Compose or writing."""
        return await update_plan(profile, service)

    @mcp.tool
    async def truenas_rolling_execute_preflight(profile: str):
        """Read exact Semaphore application-image execution plan; owner-prepared stopped snapshots and tracked backup required. No writes."""
        async with EXEC_LOCK:
            result, _ = await execution_context(profile)
            return result

    @mcp.tool
    async def truenas_rolling_execute(profile: str, confirmation: str,
            release_reviewed: bool = False, recovery_reviewed: bool = False):
        """Submit one exact opt-in Semaphore application image update; no database or prepare change, no arbitrary Compose, no retry."""
        return await execute(profile, confirmation, release_reviewed, recovery_reviewed)

    @mcp.tool
    async def truenas_rolling_execute_status(profile: str, plan_id: str):
        """Check tracked update and exact running identity; never starts or retries a job."""
        async with EXEC_LOCK:
            return await _exec_status(profile, plan_id)

    @mcp.tool
    async def truenas_rolling_execute_finish(profile: str, plan_id: str, confirmation: str,
            functional_reviewed: bool = False):
        """Close verified update after owner functional test and fresh tracked routine post-backup; no restore claim."""
        return await finish(profile, plan_id, confirmation, functional_reviewed)
