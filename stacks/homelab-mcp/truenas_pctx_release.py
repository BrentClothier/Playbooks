"""Opt-in image-pair release for the independent native homelab-pctx app.

No arbitrary Compose, app name, registry, URL, command, secret, or RPC tool.
Never updates the administrative MCP. No retry or automatic rollback.
"""
import asyncio
import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re

import httpx
import truenas_read as tn
from truenas_catalog_upgrade import save
from truenas_rolling_update import ACCEPT, bounded_json, fingerprint, digest, platform_descriptor

APP = "homelab-pctx"
ROOT = Path("/data")
LOCK = asyncio.Lock()
HEX = re.compile(r"[a-f0-9]{64}")
COMMIT = re.compile(r"[a-f0-9]{40}")
SNAP = re.compile(r"auto-\d{4}-\d{2}-\d{2}_\d{2}-\d{2}")
REPOS = {"diagnostics": "brentclothier/homelab-diagnostics",
         "pctx": "brentclothier/homelab-pctx"}
TUNNEL = "ghcr.io/openai/tunnel-client@sha256:41d7c85dab37797a3eaa17c41b94a7206dd0bc186fd361034c9ec3863596ff6c"
NETWORKS = {"diagnostics": {"execution", "nas_read"},
            "pctx": {"execution", "ingress"},
            "tunnel": {"ingress", "tunnel_egress"}}
SOURCE = "NVMe/appdata/homelab-pctx-pilot"
REPLICA = "Backup/NVMe-appdata/homelab-pctx-pilot"
COVERAGE = ("Image references, saved config fingerprint, reported running containers, "
            "recent matched replica identity and private file metadata only. "
            "No actual cached image ID, env-file bytes, exhaustive isolation or restore proof. "
            "Owner must retain private rollback configuration and test both connectors and isolation.")


def enabled():
    return (os.getenv("TRUENAS_ADMIN_ENABLED") == "true"
            and os.getenv("TRUENAS_PCTX_RELEASE_ENABLED") == "true")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def exact_hex(value, pattern=HEX):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def refs_for(diagnostics_digest, pctx_digest):
    return {name: "ghcr.io/" + REPOS[name] + "@" + digest(value)
            for name, value in (("diagnostics", diagnostics_digest), ("pctx", pctx_digest))}


def checked_refs(refs):
    require(isinstance(refs, dict) and set(refs) == set(REPOS), "Invalid release pair.")
    for name, ref in refs.items():
        require(isinstance(ref, str) and re.fullmatch(
            re.escape("ghcr.io/" + REPOS[name] + "@") + r"sha256:[a-f0-9]{64}", ref),
            "Unexpected release repository or digest.")
    return refs


async def published_pair(commit, refs):
    """Check exact public main push CI and commit-tag contents. Not signed provenance."""
    require(exact_hex(commit, COMMIT), "Exact release commit SHA required.")
    checked_refs(refs)
    async with asyncio.timeout(45):
        async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client:
            obj, _, _ = await bounded_json(
                client, "https://api.github.com/repos/BrentClothier/Playbooks/actions/workflows/pctx-release.yml/runs",
                params={"head_sha": commit, "event": "push", "branch": "main",
                        "status": "success", "per_page": 10},
                headers={"Accept": "application/vnd.github+json",
                         "User-Agent": "homelab-pctx-release-review"})
            rows = obj.get("workflow_runs")
            require(isinstance(rows, list) and len(rows) <= 10, "Release CI unavailable.")
            matches = [r for r in rows if isinstance(r, dict)
                       and r.get("head_sha") == commit and r.get("head_branch") == "main"
                       and r.get("event") == "push" and r.get("status") == "completed"
                       and r.get("conclusion") == "success"
                       and type(r.get("id")) is int and r["id"] > 0]
            require(bool(matches), "Successful main release workflow not verified.")
            run_id = max(r["id"] for r in matches)
            jobs, _, _ = await bounded_json(client,
                "https://api.github.com/repos/BrentClothier/Playbooks/actions/runs/" + str(run_id) + "/jobs",
                params={"filter": "latest", "per_page": 20},
                headers={"Accept": "application/vnd.github+json",
                         "User-Agent": "homelab-pctx-release-review"})
            require(isinstance(jobs.get("jobs"), list) and jobs.get("total_count") == len(jobs["jobs"])
                    and len(jobs["jobs"]) <= 20, "Release job inventory unavailable.")
            for stage in ("validate", "publish"):
                matched = [j for j in jobs["jobs"] if isinstance(j, dict) and j.get("name") == stage]
                require(len(matched) == 1 and matched[0].get("status") == "completed"
                        and matched[0].get("conclusion") == "success",
                        "Release validation or publication job not successful.")
            for name, ref in refs.items():
                await manifest(client, name, commit, ref)
            return run_id


async def manifest(client, name, selector, ref):
    require(name in REPOS and (exact_hex(selector, COMMIT) or
            isinstance(selector, str) and re.fullmatch(r"sha256:[a-f0-9]{64}", selector)),
            "Invalid registry selector.")
    repo = REPOS[name]
    require(ref.startswith("ghcr.io/" + repo + "@"), "Invalid image repository.")
    expected = digest(ref.rsplit("@", 1)[1])
    token_obj, _, _ = await bounded_json(client, "https://ghcr.io/token",
                    params={"service": "ghcr.io", "scope": "repository:" + repo + ":pull"})
    token = token_obj.get("token")
    require(isinstance(token, str) and 0 < len(token) <= 16384, "Registry token unavailable.")
    headers = {"Authorization": "Bearer " + token, "Accept": ACCEPT}
    base = "https://ghcr.io/v2/" + repo + "/manifests/"
    obj, computed, reported = await bounded_json(client, base + selector, headers=headers)
    require(computed == reported == expected, "Registry digest mismatch.")
    # Release CI publishes an OCI index with one Linux amd64 platform.
    require(obj.get("schemaVersion") == 2 and "manifests" in obj, "Expected release image index.")
    platform = platform_descriptor(obj)
    obj, computed, reported = await bounded_json(client, base + platform, headers=headers)
    require(computed == reported == platform and obj.get("schemaVersion") == 2
            and isinstance(obj.get("config"), dict), "Invalid platform manifest.")
    digest(obj["config"].get("digest"))


async def retained_pair(refs):
    checked_refs(refs)
    async with asyncio.timeout(30):
        async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client:
            for name, ref in refs.items():
                await manifest(client, name, ref.rsplit("@", 1)[1], ref)


def config_layout(config):
    require(isinstance(config, dict) and set(config) <= {"services", "networks", "name", "version"},
            "Unsupported private Compose layout.")
    require(config.get("name", "ix-homelab-pctx") == "ix-homelab-pctx", "Unexpected Compose project.")
    services = config.get("services")
    networks = config.get("networks")
    require(isinstance(services, dict) and set(services) == set(NETWORKS)
            and isinstance(networks, dict) and set(networks) == set().union(*NETWORKS.values()),
            "Unexpected service or network inventory.")
    for name, net in networks.items():
        # TrueNAS normalizes default IPAM to an empty mapping. Preserve it
        # verbatim; never accept caller-selected subnets, gateways or drivers.
        require(isinstance(net, dict) and set(net) <= {"driver", "internal", "name", "external", "ipam"}
                and net.get("ipam", {}) == {}
                and net.get("driver", "bridge") == "bridge" and not net.get("external")
                and net.get("name", "ix-homelab-pctx_" + name) == "ix-homelab-pctx_" + name
                and net.get("internal", False) is (name in {"execution", "ingress"}),
                "Unexpected network configuration.")
    paths = {}
    for name, s in services.items():
        require(isinstance(s, dict), "Invalid private service configuration.")
        # Do not accept unreviewed Compose indirection or privilege expansion.
        require(not any(s.get(k) for k in (
            "ports", "volumes", "volumes_from", "privileged", "network_mode", "pid", "ipc",
            "devices", "device_cgroup_rules", "cap_add", "build", "extends", "container_name",
            "secrets", "configs", "extra_hosts", "links", "external_links", "provider",
            "post_start", "pre_stop", "environment")),
            "Unexpected service privilege, mount, environment or indirection.")
        nets = s.get("networks")
        require(isinstance(nets, (dict, list)) and set(nets) == NETWORKS[name],
                "Unexpected service network membership.")
        if isinstance(nets, dict):
            require(all(v is None or v == {} for v in nets.values()),
                    "Unexpected network overrides.")
        if name != "tunnel":
            require(s.get("read_only") is True and s.get("cap_drop") == ["ALL"]
                    and s.get("security_opt") == ["no-new-privileges:true"]
                    and s.get("user") == "10001:10001"
                    and not s.get("command") and not s.get("entrypoint"),
                    "Diagnostic security configuration differs.")
        files = s.get("env_file")
        require(isinstance(files, list) and len(files) == 1 and isinstance(files[0], dict)
                and set(files[0]) <= {"path", "format", "required"}
                and files[0].get("format") == "raw" and files[0].get("required", True) is True,
                "Expected one private raw env file per service.")
        path = files[0].get("path")
        require(isinstance(path, str) and re.fullmatch(
            re.escape("/mnt/" + SOURCE + "/") + r"native\.[A-Za-z0-9]{6,32}/" +
            re.escape(name + ".env"), path), "Unexpected private environment file layout.")
        paths[name] = path
    require(len({str(Path(p).parent) for p in paths.values()}) == 1,
            "Expected one private environment directory.")
    refs = checked_refs({name: services[name].get("image") for name in REPOS})
    require(services["tunnel"].get("image") == TUNNEL, "Tunnel pin differs from reviewed baseline.")
    return refs, paths


def candidate(config, refs):
    checked_refs(refs)
    before, _ = config_layout(config)
    require(before != refs, "Requested pair already configured.")
    after = copy.deepcopy(config)
    for name, ref in refs.items():
        after["services"][name]["image"] = ref
    config_layout(after)
    return after


async def current():
    rows = await tn._read("app.query", [[["id", "=", APP]], {"limit": 2,
                         "extra": {"retrieve_config": True, "include_app_schema": False}}])
    require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict),
            "Exact PCTX app unavailable.")
    app = rows[0]
    require(app.get("id") == APP and app.get("custom_app") is True and app.get("state") == "RUNNING",
            "Expected running native PCTX custom app.")
    config = app.get("config")
    refs, paths = config_layout(config)
    workloads = app.get("active_workloads")
    require(isinstance(workloads, dict), "Runtime inventory unavailable.")
    rows = workloads.get("container_details")
    require(isinstance(rows, list) and len(rows) == 3 and workloads.get("volumes") == [],
            "Unexpected runtime inventory or volumes.")
    ids = {}
    for row in rows:
        require(isinstance(row, dict), "Invalid runtime service.")
        name = row.get("service_name")
        require(name in NETWORKS and name not in ids and row.get("state") == "running"
                and row.get("image") == (TUNNEL if name == "tunnel" else refs[name])
                and row.get("volume_mounts") == [] and exact_hex(row.get("id")),
                "Runtime references, mounts or state differ.")
        ids[name] = row["id"]
    require(set(ids) == set(NETWORKS), "Missing runtime service.")
    return config, refs, paths, ids


async def recovery(paths):
    pools = await tn._read("pool.query", [])
    require(isinstance(pools, list) and all(any(isinstance(p, dict) and p.get("name") == name
             and p.get("status") == "ONLINE" and p.get("healthy") is True for p in pools)
             for name in ("NVMe", "Backup")), "Recovery pools not healthy.")
    task = await tn._read("replication.query", [[["id", "=", 3]], {"limit": 2}])
    require(isinstance(task, list) and len(task) == 1 and isinstance(task[0], dict),
            "Replication task unavailable.")
    task = task[0]
    state, job = task.get("state"), task.get("job")
    require(task.get("id") == 3 and task.get("enabled") is True and task.get("recursive") is True
            and task.get("auto") is True and task.get("direction") == "PUSH"
            and task.get("transport") == "LOCAL" and task.get("source_datasets") == ["NVMe/appdata"]
            and task.get("target_dataset") == "Backup/NVMe-appdata"
            and isinstance(state, dict) and state.get("state") == "FINISHED"
            and isinstance(job, dict) and job.get("state") == "SUCCESS",
            "Expected successful NVMe replica task.")
    last = state.get("last_snapshot")
    require(isinstance(last, str) and last.count("@") == 1, "Missing replica baseline.")
    ds, snap = last.split("@")
    require((ds == "NVMe/appdata" or ds.startswith("NVMe/appdata/")) and SNAP.fullmatch(snap),
            "Unexpected replica baseline.")
    identities = []
    for dataset in (SOURCE, REPLICA):
        row = await tn._exact_dataset(dataset)
        require(row.get("readonly", {}).get("rawvalue") == ("on" if dataset == REPLICA else "off"),
                "Expected writable source and read-only replica.")
        ident = dataset + "@" + snap
        rows = await tn._read("pool.snapshot.query", [[["id", "=", ident]],
                             {"limit": 2, "extra": {"properties": ["guid", "creation"]}}])
        require(isinstance(rows, list) and len(rows) == 1 and rows[0].get("id") == ident,
                "Exact config snapshot missing.")
        guid, stamp = (tn._snapshot_number(rows[0], key) for key in ("guid", "creation"))
        require(guid and stamp and 0 <= tn._utc_now().timestamp() - stamp <= 36 * 3600,
                "Config snapshot identity or freshness unverified.")
        identities.append((guid, stamp))
    require(identities[0] == identities[1], "Source and replica snapshot identity differs.")
    # Both live sets must be root-private, on their own exact dataset, with
    # matching size/mtime no newer than the matched snapshot. Not a byte comparison.
    metadata = []
    for dataset in (SOURCE, REPLICA):
        root = await tn._dataset_root_stat(dataset)
        mount_id = root["stat"].get("mount_id")
        require(type(mount_id) is int, "Dataset mount identity unavailable.")
        entries = {}
        for name, original in sorted(paths.items()):
            path = "/mnt/" + dataset + original[len("/mnt/" + SOURCE):]
            directory = str(Path(path).parent)
            tn._restore_private_stat(await tn._read("filesystem.stat", [directory]),
                                     directory, mount_id, "DIRECTORY")
            st = tn._restore_private_stat(await tn._read("filesystem.stat", [path]),
                                          path, mount_id, "FILE")
            require(st["mtime"] <= identities[0][1], "Private config newer than replica.")
            entries[name] = [st["size"], st["mtime"]]
        metadata.append(entries)
    require(metadata[0] == metadata[1], "Private env metadata differs from replica.")
    return {"snapshot": snap, "guid": identities[0][0], "creation": identities[0][1],
            "env_metadata_hash": fingerprint(metadata[0])}


def receipt_path(plan_id):
    require(exact_hex(plan_id), "Exact plan ID required.")
    return ROOT / ("pctx-release-" + plan_id + ".json")


def load(plan_id):
    path = receipt_path(plan_id)
    if not path.exists() and not path.is_symlink():
        return None
    try:
        require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 32768
                and path.stat().st_mode & 0o077 == 0, "Invalid receipt file.")
        rec = json.loads(path.read_text(encoding="utf-8"))
        p = rec["plan"]
        require(rec["plan_id"] == plan_id == fingerprint(p) and p["app"] == APP
                and p["kind"] in ("release", "rollback") and exact_hex(p["commit"], COMMIT)
                and ((p["kind"] == "release" and p["rollback_of"] is None
                      and type(p["ci_run_id"]) is int and p["ci_run_id"] > 0)
                     or (p["kind"] == "rollback" and exact_hex(p["rollback_of"]) and p["ci_run_id"] is None))
                and rec["phase"] in ("PENDING", "COMPLETE")
                and tn._utc_parse(rec["submitted_at"]) is not None
                and exact_hex(p["source_hash"]) and exact_hex(p["target_hash"])
                and set(p["container_ids"]) == set(NETWORKS)
                and all(exact_hex(v) for v in p["container_ids"].values())
                and checked_refs(p["before"]) != checked_refs(p["after"])
                and (rec["job_id"] is None or type(rec["job_id"]) is int and rec["job_id"] > 0)
                and (rec["phase"] != "COMPLETE" or rec["job_id"] is not None
                     and tn._utc_parse(rec.get("completed_at")) is not None),
                "Invalid release receipt.")
        return rec
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        raise RuntimeError("Private release receipt invalid; owner inspection required.") from None


def prior_clear(rollback_of=None):
    paths = list(ROOT.glob("pctx-release-*.json"))
    require(len(paths) < 128, "Release receipt inventory limit reached.")
    records = {}
    for path in paths:
        match = re.fullmatch(r"pctx-release-([a-f0-9]{64})\.json", path.name)
        require(match is not None, "Unexpected release receipt.")
        rec = load(match[1])
        require(rec is not None, "Release receipt unavailable.")
        records[match[1]] = rec
    resolved = set()
    for rec in records.values():
        plan = rec["plan"]
        if plan["kind"] != "rollback":
            continue
        parent = records.get(plan["rollback_of"])
        require(parent is not None and parent["plan"]["kind"] == "release"
                and parent["plan"]["source_hash"] == plan["target_hash"]
                and parent["plan"]["target_hash"] == plan["source_hash"]
                and parent["plan"]["before"] == plan["after"]
                and parent["plan"]["after"] == plan["before"],
                "Rollback receipt linkage invalid.")
        if rec["phase"] == "COMPLETE":
            resolved.add(plan["rollback_of"])
    for ident, rec in records.items():
        require(rec["phase"] == "COMPLETE" or ident in resolved
                or (ident == rollback_of and rec["plan"]["kind"] == "release"),
                "Prior release unresolved; owner inspection required.")


async def context(commit=None, refs=None, rollback_of=None):
    prior_clear(rollback_of)
    config, before, paths, ids = await current()
    if rollback_of is None:
        require(exact_hex(commit, COMMIT), "Exact commit SHA required.")
        checked_refs(refs)
        require(all(before[name] != refs[name] for name in REPOS),
                "Release must change both image references together.")
        run_id = await published_pair(commit, refs)
    else:
        rec = load(rollback_of)
        require(rec is not None and rec["plan"]["kind"] == "release",
                "Rollback requires an exact prior release receipt.")
        if rec["phase"] == "PENDING":
            # A functional/isolation check may fail even though the tracked job
            # completed and all reported target references match. Permit only
            # this known state, not a failed, interrupted or unknown update.
            require(await job_state(rec) == "SUCCESS", "Rollback source job not verified.")
        prev = rec["plan"]
        require(fingerprint(config) == prev["target_hash"] and before == prev["after"],
                "Current configuration differs from completed release.")
        refs, commit, run_id = prev["before"], prev["commit"], None
        await retained_pair(refs)
    after = candidate(config, refs)
    if rollback_of is not None:
        require(fingerprint(after) == prev["source_hash"], "Rollback not exact prior configuration.")
    baseline = await recovery(paths)
    # Re-read source after external reads and recovery checks.
    live, live_refs, live_paths, live_ids = await current()
    require(fingerprint(live) == fingerprint(config) and live_refs == before
            and live_paths == paths and live_ids == ids, "Source changed during release review.")
    plan = {"app": APP, "kind": "release" if rollback_of is None else "rollback",
            "commit": commit, "ci_run_id": run_id, "rollback_of": rollback_of,
            "before": before, "after": refs, "source_hash": fingerprint(config),
            "target_hash": fingerprint(after), "container_ids": ids, "recovery": baseline}
    plan_id = fingerprint(plan)
    require(load(plan_id) is None, "Exact release already attempted.")
    public = {"app": APP, "kind": plan["kind"], "enabled": enabled(),
              "plan_available": True, "plan_id": plan_id, "commit": commit,
              "ci_run_id": run_id, "image_changes": [{"service": name, "before": before[name],
              "after": refs[name]} for name in REPOS], "recovery_snapshot": baseline["snapshot"],
              "confirmation": "pctx-" + plan["kind"] + ":" + plan_id,
              "execution_ready": False, "owner_review_required": True, "coverage": COVERAGE}
    return public, plan, after


async def baseline_preflight():
    """Verify current prerequisites even when no new release exists."""
    async with LOCK:
        result = {"app": APP, "enabled": enabled(), "execution_ready": False,
                  "checks": {"prior_receipts_clear": False, "exact_config_and_runtime_refs": False,
                             "recent_config_replica": False, "retained_pair_available": False},
                  "coverage": COVERAGE}
        try:
            async with asyncio.timeout(90):
                prior_clear()
                result["checks"]["prior_receipts_clear"] = True
                config, refs, paths, ids = await current()
                result["checks"]["exact_config_and_runtime_refs"] = True
                result["current_refs"] = refs
                baseline = await recovery(paths)
                result["checks"]["recent_config_replica"] = True
                result["recovery_snapshot"] = baseline["snapshot"]
                await retained_pair(refs)
                result["checks"]["retained_pair_available"] = True
                live, _, _, live_ids = await current()
                require(fingerprint(live) == fingerprint(config) and live_ids == ids,
                        "Current configuration changed.")
                result["stable_source"] = True
        except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError,
                TimeoutError, httpx.HTTPError):
            result["stable_source"] = False
        return result


async def preview(commit=None, refs=None, rollback_of=None):
    async with LOCK:
        try:
            async with asyncio.timeout(90):
                public, _, _ = await context(commit, refs, rollback_of)
            return public
        except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError,
                TimeoutError, httpx.HTTPError):
            return {"app": APP, "enabled": enabled(), "plan_available": False,
                    "execution_ready": False, "blocker": "Release, exact config, recovery or receipt evidence unavailable",
                    "coverage": COVERAGE}


async def submit(confirmation, release_reviewed, recovery_reviewed, commit=None, refs=None, rollback_of=None):
    require(enabled() and release_reviewed is True and recovery_reviewed is True,
            "Explicit opt-in and owner release/config/recovery review required.")
    tn._write_credentials()
    async with LOCK:
        try:
            async with asyncio.timeout(90):
                public, plan, after = await context(commit, refs, rollback_of)
                require(confirmation == public["confirmation"], "Fresh exact release confirmation required.")
                async with tn._ADMIN_SESSION.use(tn._write_credentials()) as session:
                    active = await session.call("core.get_jobs", [[["method", "=", "app.update"],
                                      ["state", "in", ["WAITING", "RUNNING"]]], {"limit": 2}])
                require(active == [], "Application update already active or job inventory unavailable.")
                config, before, paths, ids = await current()
                require(fingerprint(config) == plan["source_hash"] and before == plan["before"]
                        and ids == plan["container_ids"] and await recovery(paths) == plan["recovery"],
                        "Source or recovery evidence changed.")
                config, before, _, ids = await current()
                require(fingerprint(config) == plan["source_hash"] and before == plan["before"]
                        and ids == plan["container_ids"] and candidate(config, plan["after"]) == after,
                        "Source changed before submission.")
                prior_clear(rollback_of)
                rec = {"plan": plan, "plan_id": public["plan_id"], "phase": "PENDING",
                       "submitted_at": tn._utc_now().isoformat(), "job_id": None}
                path = receipt_path(rec["plan_id"])
                save(path, rec, initial=True)
                jid = await tn._admin_exchange("app.update", [APP, {"custom_compose_config": after}])
                require(type(jid) is int and jid > 0, "Submission outcome unknown.")
                rec["job_id"] = jid
                save(path, rec)
                return {"app": APP, "plan_id": rec["plan_id"], "job_id": jid, "state": "SUBMITTED"}
        except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError,
                TimeoutError, httpx.HTTPError):
            raise RuntimeError("Release not confirmed or submission outcome unknown; inspect receipt and live state. Never retry automatically.") from None


async def job_state(rec):
    jid = rec["job_id"]
    if jid is None:
        return "SUBMISSION_UNKNOWN"
    async with asyncio.timeout(20):
        async with tn._ADMIN_SESSION.use(tn._write_credentials()) as session:
            rows = await session.call("core.get_jobs", [[["id", "=", jid]], {"limit": 2}])
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return "UNKNOWN"
    row = rows[0]
    args = row.get("arguments")
    if row.get("id") != jid or row.get("method") != "app.update" or not isinstance(args, list) or not args or args[0] != APP:
        return "IDENTITY_UNVERIFIED"
    state = row.get("state")
    started = row.get("time_started")
    if isinstance(started, dict):
        millis = started.get("$date")
        if type(millis) not in (int, float):
            return "IDENTITY_UNVERIFIED"
        try:
            started = datetime.fromtimestamp(millis / 1000, timezone.utc).isoformat()
        except (ValueError, OverflowError, OSError):
            return "IDENTITY_UNVERIFIED"
    stamp = tn._utc_parse(started)
    if state == "WAITING" and stamp is None:
        return state
    if (stamp is None or (stamp - tn._utc_parse(rec["submitted_at"])).total_seconds() < -5
            or state not in {"WAITING", "RUNNING", "SUCCESS", "FAILED", "ABORTED"}):
        return "IDENTITY_UNVERIFIED"
    return state


async def status(plan_id):
    rec = load(plan_id)
    if rec is None:
        return {"app": APP, "state": "NOT_STARTED"}
    try:
        state = await job_state(rec)
        verified = False
        if state == "SUCCESS":
            config, refs, _, _ = await current()
            verified = fingerprint(config) == rec["plan"]["target_hash"] and refs == rec["plan"]["after"]
        return {"app": APP, "plan_id": plan_id, "job_id": rec["job_id"], "phase": rec["phase"],
                "state": state, "runtime_references_verified": verified,
                "coverage": COVERAGE}
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError, TimeoutError):
        return {"app": APP, "plan_id": plan_id, "phase": rec["phase"], "state": "UNVERIFIED",
                "runtime_references_verified": False, "coverage": COVERAGE}


ISOLATION_ROOT = "/mnt/Backup/system/pctx-isolation"
ISOLATION_MARKER = re.compile(
    r"isolation-v1--(PASS|FAIL|UNVERIFIED)--([0-9]{8}T[0-9]{12}Z)--([a-f0-9]{64})\.evidence")
ISOLATION_MAX_AGE = 900
ISOLATION_COVERAGE = ("Root-owned host-verifier marker metadata, current container identity binding "
                      "and successful tracked release only. Fixed IPv4 TCP probes and Docker "
                      "boundary metadata, not exhaustive isolation, signed attestation or restore proof.")


def isolation_marker(name, row, now, submitted, binding):
    match = ISOLATION_MARKER.fullmatch(name) if isinstance(name, str) else None
    require(match is not None, "Unexpected isolation marker.")
    state, stamp, observed_binding = match.groups()
    started = datetime.strptime(stamp, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
    age = (now - started).total_seconds()
    require(0 <= age <= ISOLATION_MAX_AGE and started >= submitted,
            "Isolation evidence stale or predates release.")
    require(started.timestamp() <= row["mtime"] <= now.timestamp()
            and row["mtime"] - started.timestamp() <= 120,
            "Isolation marker publication time inconsistent.")
    require(observed_binding == binding, "Isolation evidence does not match running containers.")
    return {"state": state, "checked_at": started.isoformat(), "age_seconds": round(age, 1),
            "isolation_verified": state == "PASS"}


async def isolation_binding(rec):
    cfg, refs, _, ids = await current()
    require(fingerprint(cfg) == rec["plan"]["target_hash"] and refs == rec["plan"]["after"],
            "Release target differs.")
    rows = await tn._read("app.query", [[["id", "=", "homelab-mcp"]],
                         {"limit": 2, "extra": {"retrieve_config": False, "include_app_schema": False}}])
    require(isinstance(rows, list) and len(rows) == 1 and rows[0].get("id") == "homelab-mcp"
            and rows[0].get("state") == "RUNNING", "Administrative app unavailable.")
    details = rows[0]["active_workloads"]["container_details"]
    admin = [r for r in details if r.get("service_name") == "homelab-mcp"]
    require(len(admin) == 1 and admin[0].get("state") == "running" and exact_hex(admin[0].get("id")),
            "Administrative identity unavailable.")
    return fingerprint({**ids, "admin": admin[0]["id"]})


async def read_isolation(plan_id):
    base = {"app": APP, "plan_id": plan_id, "isolation_verified": False,
            "coverage": ISOLATION_COVERAGE}
    try:
        require(exact_hex(plan_id), "Exact release ID required.")
        async with asyncio.timeout(45):
            rec = load(plan_id)
            require(rec is not None and await job_state(rec) == "SUCCESS",
                    "Successful tracked release required.")
            binding = await isolation_binding(rec)
            await tn._dataset_root_stat("Backup/system")
            root = await tn._read("filesystem.stat", ["/mnt/Backup/system"])
            require(root.get("realpath") == "/mnt/Backup/system"
                    and root.get("type") == "DIRECTORY" and root.get("is_mountpoint") is True
                    and type(root.get("mount_id")) is int and root.get("uid") == 0
                    and root.get("acl") is False and type(root.get("mode")) is int
                    and not root["mode"] & 0o022, "Evidence dataset root not verified.")
            mount_id = root["mount_id"]
            markers = ISOLATION_ROOT + "/markers"
            for path in (ISOLATION_ROOT, markers):
                tn._restore_private_stat(await tn._read("filesystem.stat", [path]),
                                         path, mount_id, "DIRECTORY")
            async def listing():
                rows = await tn._read("filesystem.listdir", [markers, [],
                                      {"limit": 2, "select": ["name", "type"]}])
                require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict)
                        and rows[0].get("type") == "FILE" and isinstance(rows[0].get("name"), str)
                        and ISOLATION_MARKER.fullmatch(rows[0]["name"]), "Marker inventory invalid.")
                return rows[0]["name"]
            name = await listing()
            path = markers + "/" + name
            row = tn._restore_private_stat(await tn._read("filesystem.stat", [path]),
                                          path, mount_id, "FILE", 2)
            evidence = isolation_marker(name, row, tn._utc_now(),
                                        tn._utc_parse(rec["submitted_at"]), binding)
            require(await listing() == name and await isolation_binding(rec) == binding,
                    "Isolation evidence or runtime changed during read.")
            final = tn._restore_private_stat(await tn._read("filesystem.stat", [path]),
                                            path, mount_id, "FILE", 2)
            require(final["mtime"] == row["mtime"], "Marker changed during read.")
            return {**base, **evidence}
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, AttributeError, TimeoutError):
        return {**base, "state": "UNAVAILABLE_OR_INCONSISTENT"}


async def finish(plan_id, confirmation, functional_reviewed, isolation_reviewed, host_evidence_reviewed=False):
    require(enabled() and functional_reviewed is True and isolation_reviewed is True
            and exact_hex(plan_id) and confirmation == "finish:pctx:" + plan_id,
            "Explicit opt-in, exact confirmation and owner functional/isolation review required.")
    async with LOCK:
        rec = load(plan_id)
        require(rec is not None and rec["phase"] == "PENDING", "No pending release receipt.")
        result = await status(plan_id)
        require(result["state"] == "SUCCESS" and result["runtime_references_verified"] is True,
                "Tracked successful job and exact saved/running references required.")
        if host_evidence_reviewed is True:
            evidence = await read_isolation(plan_id)
            require(evidence.get("isolation_verified") is True,
                    "Fresh matching host isolation evidence required.")
            rec["isolation_evidence"] = {"source": "host-marker-v1",
                                         "checked_at": evidence["checked_at"]}
        rec.update(phase="COMPLETE", completed_at=tn._utc_now().isoformat())
        save(receipt_path(plan_id), rec)
        return {"app": APP, "plan_id": plan_id, "state": "COMPLETE", "coverage": COVERAGE}


def register(mcp):
    @mcp.tool
    async def pctx_release_preflight():
        """Review current PCTX config, running references, retained manifests and replica evidence. Read-only."""
        return await baseline_preflight()

    @mcp.tool
    async def pctx_release_plan(commit: str, diagnostics_digest: str, pctx_digest: str):
        """Preview only two pinned image changes for independent homelab-pctx. No write."""
        return await preview(commit, refs_for(diagnostics_digest, pctx_digest))

    @mcp.tool
    async def pctx_release_apply(commit: str, diagnostics_digest: str, pctx_digest: str,
                                 confirmation: str, release_reviewed: bool = False,
                                 recovery_reviewed: bool = False):
        """Submit exact owner-approved PCTX release pair only. Disabled by default; no retry."""
        return await submit(confirmation, release_reviewed, recovery_reviewed,
                            commit, refs_for(diagnostics_digest, pctx_digest))

    @mcp.tool
    async def pctx_release_status(plan_id: str):
        """Read tracked PCTX update job and saved/running image references. No retry."""
        async with LOCK:
            return await status(plan_id)

    @mcp.tool
    async def pctx_release_isolation(plan_id: str):
        """Read fresh host-side isolation evidence bound to the exact successful release. No host execution."""
        async with LOCK:
            return await read_isolation(plan_id)

    @mcp.tool
    async def pctx_release_finish(plan_id: str, confirmation: str, functional_reviewed: bool = False,
                                  isolation_reviewed: bool = False,
                                  host_evidence_reviewed: bool = False):
        """Close successful release after owner review. Host evidence mode also rechecks the fresh marker; manual tests remain supported."""
        return await finish(plan_id, confirmation, functional_reviewed, isolation_reviewed,
                            host_evidence_reviewed)

    @mcp.tool
    async def pctx_release_rollback_plan(plan_id: str):
        """Preview retained pair from an exact verified target; no failed-job recovery or write."""
        return await preview(rollback_of=plan_id)

    @mcp.tool
    async def pctx_release_rollback(plan_id: str, confirmation: str,
                                    release_reviewed: bool = False, recovery_reviewed: bool = False):
        """Restore exact previous pair only from unchanged verified target. Separate approval."""
        return await submit(confirmation, release_reviewed, recovery_reviewed, rollback_of=plan_id)
