"""Read-only rolling image review for fixed custom-app profiles.

Never calls admin RPC, pulls images, reads container secrets or treats a local
tag as proof of the running image ID. Execution is deliberately not exposed.
"""
import hashlib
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
                "candidate_pin": registry_name(repo) + "@" + manifest_hash}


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
        if service == "prepare" and row.get("state") == "exited":
            if canonical(row.get("image")) != "semaphoreui/semaphore:latest":
                raise ValueError("Unexpected prepare image.")
            continue
        if service not in spec["services"] or service in result:
            raise ValueError("Unexpected runtime service.")
        repo, tag = spec["services"][service]
        if (row.get("state") != "running"
                or canonical(row.get("image")) != registry_name(repo) + ":" + tag):
            raise ValueError("Unexpected runtime reference or state.")
        result[service] = registry_name(repo) + ":" + tag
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


async def preflight(profile):
    if profile not in PROFILES:
        raise ValueError("Unknown rolling image profile.")
    spec = PROFILES[profile]
    app = await tn._installed_app(profile)
    refs = runtime_refs(app, spec)
    rows = await tn._read("app.image.query", [[], {"limit": 201}])
    if not isinstance(rows, list) or len(rows) >= 201:
        raise ValueError("Local image inventory incomplete.")
    images = []
    for service, (repo, tag) in spec["services"].items():
        cached = cached_image(rows, repo, tag)
        try:
            candidate = await registry_candidate(repo, tag)
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            candidate = None
        images.append({"service": service, "runtime_reference": refs[service],
                       "cached_image": cached, "registry_candidate": candidate,
                       "cached_image_differs": (cached["image_config_id"] !=
                            candidate["image_config_id"] if cached and candidate else None),
                       "running_image_id_verified": False})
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
            "blockers": ["RUNNING_IMAGE_ID_UNVERIFIED", "WRITE_WORKFLOW_NOT_IMPLEMENTED"],
            "coverage": "Read-only registry and cached-image comparison; no pull, update, "
                        "application health proof, release review or running image ID attestation."}


def register(mcp):
    @mcp.tool
    async def truenas_rolling_image_preflight(profile: str):
        """Compare fixed custom app rolling tags with registry digests and backup evidence. No pull or update."""
        return await preflight(profile)
