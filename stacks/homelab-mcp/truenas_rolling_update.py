"""Read-only rolling image review for fixed custom-app profiles.

Never calls admin RPC, pulls images, reads container secrets or treats a local
tag as proof of the running image ID. Execution is deliberately not exposed.
"""
import asyncio
import copy
import hashlib
import time
import json
import re

import httpx
import truenas_read as tn
from truenas_nvme import replicated_snapshot

DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
PARENT = "USB_Storage_Space/appdata"
BACKUP = "Backup/appdata"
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


async def replication_evidence(spec):
    rows = await tn._read("replication.query", [])
    if not isinstance(rows, list):
        return False
    matches = [r for r in rows if isinstance(r, dict)
               and r.get("source_datasets") == [PARENT]
               and r.get("target_dataset") == BACKUP]
    if len(matches) != 1:
        return False
    task = matches[0]
    state, job = task.get("state"), task.get("job")
    if (task.get("enabled") is not True or task.get("recursive") is not True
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
    if (not ds.startswith(PARENT + "/") and ds != PARENT) or not re.fullmatch(
            r"auto-[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}", snap):
        return False
    for leaf in spec["datasets"]:
        if not await replicated_snapshot(PARENT + "/" + leaf, BACKUP + "/" + leaf, snap):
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
        replica = await replication_evidence(spec)
    except (ValueError, RuntimeError, OSError):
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
                        ["WRITE_WORKFLOW_NOT_IMPLEMENTED"],
            "coverage": "Read-only registry and cached rolling-tag comparison; no pull, update, "
                        "application health proof or release review. Running identity requires fresh owner-published markers; "
                        "a configured pin alone is not running-image attestation."}


async def update_plan(profile, service):
    """Generate an image-only private Compose diff; no write authorization."""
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
    return {"profile": profile, "service": service, "image_changes": changes,
            "plan_id": plan_id, "plan_available": plan_id is not None,
            "execution_ready": False,
            "blockers": blockers + ["OWNER_RELEASE_AND_HELPER_REVIEW_REQUIRED",
                                    "TRACKED_BACKUP_AND_CONSISTENT_SNAPSHOTS_REQUIRED",
                                    "WRITE_WORKFLOW_NOT_IMPLEMENTED"],
            "coverage": "Private image-only draft; pins non-target services to their observed old digests. "
                        "No config, secrets, image pull, stop, update, rollback or helper changes."}


def register(mcp):
    @mcp.tool
    async def truenas_rolling_image_preflight(profile: str):
        """Compare fixed custom app rolling tags with registry digests and backup evidence. No pull or update."""
        return await preflight(profile)

    @mcp.tool
    async def truenas_rolling_update_plan(profile: str, service: str):
        """Preview digest-bound custom app image-only changes without exposing private Compose or writing."""
        return await update_plan(profile, service)
