"""Independent read-only TrueNAS diagnostics candidate for PCTX.

No imports from the administrative MCP. No caller-controlled URLs, RPC
methods, query filters, or credentials. Production deployment is gated.
"""
import asyncio
from datetime import datetime, timezone
import hmac
import json
import os
import re
import ssl
import time
from urllib.parse import urlsplit, urlunsplit

from fastmcp import FastMCP
from starlette.responses import PlainTextResponse
from websockets.asyncio.client import connect
from websockets.protocol import State

MAX_ROWS = 100
# Internal fixed queries; never a public MCP tool or arbitrary forwarding API.
QUERIES = {
    "pools": ("pool.query", [[], {"limit": MAX_ROWS}]),
    "apps": ("app.query", [[], {"limit": MAX_ROWS,
        "extra": {"retrieve_config": False, "include_app_schema": False}}]),
    "alerts": ("alert.list", []),
    "snapshot_tasks": ("pool.snapshottask.query", [[], {"limit": MAX_ROWS}]),
    "replication_tasks": ("replication.query", [[], {"limit": MAX_ROWS}]),
}


# Only these fixed profiles and their root snapshot pairs are eligible.
# Names are public labels; never return private paths, GUIDs or raw RPC rows.
BACKUP_PROFILES = {
    "nvme-appdata": (7, 3, "NVMe/appdata", "Backup/NVMe-appdata", True),
    "personal": (5, 2, "USB_Storage_Space/Personal", "Backup/Personal", False),
    "sata-appdata": (3, 1, "USB_Storage_Space/appdata", "Backup/appdata", True),
}
AUTO_SNAPSHOT = re.compile(r"auto-\d{4}-\d{2}-\d{2}_\d{2}-\d{2}")
BACKUP_FRESH_SECONDS = 36 * 3600


def backup_query(kind, profile=None, suffix=None):
    if kind in QUERIES and profile is None and suffix is None:
        return QUERIES[kind]
    if (kind != "backup_root_pair" or profile not in BACKUP_PROFILES
            or not isinstance(suffix, str) or not AUTO_SNAPSHOT.fullmatch(suffix)):
        raise ValueError("Unsupported fixed backup query")
    _, _, source, replica, _ = BACKUP_PROFILES[profile]
    return ("pool.snapshot.query", [[["id", "in", [source + "@" + suffix,
            replica + "@" + suffix]]], {"limit": 3, "extra": {"properties": ["guid", "creation"]}}])


class NoRedirect(connect):
    def process_redirect(self, exc):
        return exc


def settings(env):
    url = urlsplit(env["DIAGNOSTICS_TRUENAS_URL"])
    if (url.scheme not in ("https", "wss") or not url.hostname
            or url.username is not None or url.password is not None
            or url.path not in ("", "/", "/api/current")
            or url.query or url.fragment):
        raise ValueError("Expected verified HTTPS origin or WSS endpoint")
    _ = url.port
    username = env["DIAGNOSTICS_TRUENAS_USERNAME"]
    key = env["DIAGNOSTICS_TRUENAS_API_KEY"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", username) or not key:
        raise ValueError("Dedicated read-only identity required")
    return urlunsplit(("wss", url.netloc, "/api/current", "", "")), username, key


class TrueNASReadOnly:
    """Serialized fixed reads over a reusable verified TLS session.

    Server-side role must independently be read-only. No automatic retries.
    """
    def __init__(self, config):
        self.uri, self.username, self.key = config
        self.lock = asyncio.Lock()
        self.ws = None
        self.opened = 0.0
        self.cooldown = 0.0
        self.request_id = 0

    async def exchange(self, method, params):
        self.request_id += 1
        ident = self.request_id
        await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": ident,
                                      "method": method, "params": params}))
        for _ in range(50):
            reply = json.loads(await self.ws.recv())
            if not isinstance(reply, dict):
                raise RuntimeError("Invalid RPC response")
            if reply.get("id") != ident:
                continue
            if "error" in reply or "result" not in reply:
                raise RuntimeError("RPC rejected")
            return reply["result"]
        raise RuntimeError("RPC response limit exceeded")

    async def close(self):
        ws, self.ws = self.ws, None
        if ws is not None:
            await ws.close()

    async def query(self, kind, profile=None, suffix=None):
        method, params = backup_query(kind, profile, suffix)
        # One in-flight upstream call, no unbounded queue.
        if self.lock.locked():
            raise RuntimeError("Diagnostic endpoint busy")
        async with self.lock:
            try:
                async with asyncio.timeout(20):
                    if (self.ws is None or self.ws.state is not State.OPEN
                            or time.monotonic() - self.opened > 1800):
                        await self.close()
                        if time.monotonic() < self.cooldown:
                            raise RuntimeError("Authentication cooling down")
                        # Rate-limit reconnects and fail closed for auth failures.
                        self.cooldown = time.monotonic() + 600
                        self.ws = await NoRedirect(
                            self.uri, ssl=ssl.create_default_context(), proxy=None,
                            open_timeout=5, close_timeout=2, max_size=2 * 1024 * 1024)
                        auth = await self.exchange("auth.login_ex", [{
                            "mechanism": "API_KEY_PLAIN", "username": self.username,
                            "api_key": self.key, "login_options": {"user_info": False}
                        }])
                        if not isinstance(auth, dict) or auth.get("response_type") != "SUCCESS":
                            raise RuntimeError("Authentication failed")
                        self.opened = time.monotonic()
                        self.cooldown = self.opened + 4
                    return await self.exchange(method, params)
            except BaseException:
                await self.close()
                raise


# Whitelist only bounded scalar metadata. No alert text, app configuration,
# pool topology, paths, serials, raw errors, or arbitrary nested structures.
FIELDS = {
    "pools": ("name", "status", "healthy", "warning", "size", "allocated", "free", "fragmentation"),
    "apps": ("name", "state", "version", "human_version", "upgrade_available", "image_updates_available"),
    "alerts": ("klass", "level", "dismissed"),
    "snapshot_tasks": ("id", "enabled", "recursive"),
    "replication_tasks": ("id", "enabled", "recursive"),
}
COVERAGE = {
    "pools": "Imported pool summary; not a vdev, SMART, or restore test.",
    "apps": "Reported application state and updates; not endpoint health.",
    "alerts": "Alert classes and severity only; no free text or arguments.",
    "snapshot_tasks": "Reported periodic snapshot task state; not snapshot identity or freshness proof.",
    "replication_tasks": "Reported replication task/job state; not matching GUID, freshness, or restore proof.",
}


def scalar(value):
    if value is None or type(value) is bool:
        return value
    if type(value) is int and -(2**63) <= value < 2**64:
        return value
    if isinstance(value, str) and len(value) <= 160 and re.fullmatch(r"[A-Za-z0-9_ .:+/-]*", value):
        return value
    return None


def project(kind, rows):
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows[:MAX_ROWS]):
        raise ValueError("Invalid diagnostic response")
    items = [{field: scalar(row.get(field)) for field in FIELDS[kind]}
             for row in rows[:MAX_ROWS]]
    if kind in ("snapshot_tasks", "replication_tasks"):
        for item, row in zip(items, rows[:MAX_ROWS]):
            state = row.get("state")
            state = state if isinstance(state, dict) else {}
            item["state"] = task_state(state.get("state"))
            # Only the standard snapshot timestamp suffix, never a dataset path.
            snap = state.get("last_snapshot")
            suffix = snap.rsplit("@", 1)[-1] if isinstance(snap, str) else ""
            item["last_snapshot"] = suffix if re.fullmatch(r"auto-\d{4}-\d{2}-\d{2}_\d{2}-\d{2}", suffix) else None
            if kind == "replication_tasks":
                job = row.get("job")
                job = job if isinstance(job, dict) else {}
                progress = job.get("progress")
                progress = progress if isinstance(progress, dict) else {}
                pct = progress.get("percent")
                item["job_state"] = task_state(job.get("state"))
                item["job_id"] = job["id"] if type(job.get("id")) is int and 0 <= job["id"] < 2**63 else None
                item["job_percent"] = pct if type(pct) in (int, float) and 0 <= pct <= 100 else None
            item["id"] = item["id"] if type(item["id"]) is int and item["id"] >= 0 else None
            for field in ("enabled", "recursive"):
                item[field] = item[field] if type(item[field]) is bool else None
    return {"items": items, "possibly_more": len(rows) >= MAX_ROWS,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "coverage": COVERAGE[kind]}



def task_state(value):
    return value if isinstance(value, str) and value in {
        "FINISHED", "SUCCESS", "RUNNING", "ERROR", "FAILED", "ABORTED",
        "WAITING", "PENDING", "HOLD", "UNKNOWN", "STOPPED", "LOCKED",
    } else None


HEALTH_GROUPS = ("pools", "apps", "alerts", "snapshot_tasks", "replication_tasks")


async def collect_health(read, timeout=65):
    """Versioned pre-generated assessment; never a maintenance decision or restore gate."""
    groups = {}
    try:
        async with asyncio.timeout(timeout):
            for kind in HEALTH_GROUPS:
                result = await read(kind)
                if not isinstance(result, dict) or not isinstance(result.get("items"), list) or result.get("error"):
                    groups[kind] = {"status": "unavailable", "coverage": COVERAGE[kind]}
                    continue
                rows = result["items"]
                complete = result.get("possibly_more") is False
                entry = {"status": "complete" if complete else "partial",
                         "observed_at": result.get("observed_at"), "count": len(rows),
                         "possibly_more": result.get("possibly_more"), "coverage": COVERAGE[kind]}
                if kind == "pools":
                    entry["online"] = sum(r.get("status") == "ONLINE" for r in rows)
                    entry["exceptions"] = [r for r in rows if r.get("status") != "ONLINE" or r.get("healthy") is False or r.get("warning") is True]
                    entry["unknown_health"] = sum(r.get("healthy") is None for r in rows)
                elif kind == "apps":
                    entry["running"] = sum(r.get("state") == "RUNNING" for r in rows)
                    entry["exceptions"] = [r for r in rows if r.get("state") != "RUNNING"]
                    entry["updates"] = [r["name"] for r in rows if r.get("upgrade_available") is True or r.get("image_updates_available") is True]
                    entry["unknown_update_flags"] = sum(r.get("upgrade_available") is None or r.get("image_updates_available") is None for r in rows)
                elif kind == "alerts":
                    entry["active"] = [r for r in rows if r.get("dismissed") is False]
                    entry["unknown_dismissal"] = sum(r.get("dismissed") is None for r in rows)
                else:
                    entry["tasks"] = rows
                groups[kind] = entry
    except TimeoutError:
        pass
    for kind in HEALTH_GROUPS:
        groups.setdefault(kind, {"status": "unavailable", "coverage": COVERAGE[kind],
                                 "reason": "Workflow deadline or not collected"})
    return {"workflow": "health_summary", "version": 1,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "collection_complete": all(g["status"] == "complete" for g in groups.values()),
            "groups": groups,
            "coverage": "Reported metadata only; no expected-inventory reconciliation, independent replica GUID, backup freshness, database archive, restore, endpoint or maintenance readiness proof."}


def exact_task(rows, ident):
    if not isinstance(rows, list) or len(rows) >= MAX_ROWS or any(not isinstance(r, dict) for r in rows):
        return None
    matches = [r for r in rows if type(r.get("id")) is int and r["id"] == ident]
    return matches[0] if len(matches) == 1 else None


def standard_suffix(value, source, recursive):
    if not isinstance(value, str):
        return None
    if "@" in value:
        ds, suffix = value.rsplit("@", 1)
        if ds != source and not (recursive and ds.startswith(source + "/")):
            return None
    else:
        suffix = value
    return suffix if AUTO_SNAPSHOT.fullmatch(suffix) else None


def snapshot_number(row, name):
    props = row.get("properties")
    value = props.get(name) if isinstance(props, dict) else None
    raw = value.get("rawvalue") if isinstance(value, dict) else None
    if isinstance(raw, str) and re.fullmatch(r"[0-9]{1,20}", raw):
        raw = int(raw)
    return raw if type(raw) is int and 0 < raw < 2**64 else None


def root_pair_evidence(profile, suffix, rows, now):
    """Return only evidence state and age; never disclose paths or GUIDs."""
    _, _, src, dst, _ = BACKUP_PROFILES[profile]
    expected = {src + "@" + suffix, dst + "@" + suffix}
    if not isinstance(rows, list) or len(rows) > 2 or any(not isinstance(r, dict) for r in rows):
        return "unverified", None
    identities = {}
    for row in rows:
        ident = row.get("id")
        if not isinstance(ident, str) or ident not in expected or ident in identities:
            return "unverified", None
        guid, created = snapshot_number(row, "guid"), snapshot_number(row, "creation")
        if guid is None or created is None:
            return "unverified", None
        identities[ident] = (guid, created)
    if set(identities) != expected:
        return "missing", None
    if len(set(identities.values())) != 1:
        return "mismatch", None
    age = now - next(iter(identities.values()))[1]
    if age < 0:
        return "unverified", None
    return ("fresh" if age <= BACKUP_FRESH_SECONDS else "stale"), round(age / 3600, 2)


async def collect_backup(backend, timeout=65, now=None):
    """Fixed, read-only root-pair audit; not a recursive or restore gate."""
    report = {}
    observed = datetime.now(timezone.utc)
    now = observed.timestamp() if now is None else now
    inventory = {}
    try:
        async with asyncio.timeout(timeout):
            for kind in ("snapshot_tasks", "replication_tasks"):
                try:
                    rows = await backend.query(kind)
                    if isinstance(rows, list) and len(rows) < MAX_ROWS and all(isinstance(r, dict) for r in rows):
                        inventory[kind] = rows
                except Exception:
                    pass
            for name, (sid, rid, source, replica, recursive) in BACKUP_PROFILES.items():
                entry = {"snapshot_task_id": sid, "replication_task_id": rid,
                         "snapshot_state": None, "replication_state": None, "job_state": None,
                         "expected_layout_matches": None, "latest_snapshot": None,
                         "replicated_snapshot": None, "snapshot_labels_match": None,
                         "root_pair": "unverified", "age_hours": None, "assessment": "unverified"}
                report[name] = entry
                task = exact_task(inventory.get("snapshot_tasks"), sid)
                rep = exact_task(inventory.get("replication_tasks"), rid)
                if task is None or rep is None:
                    entry["assessment"] = "missing_or_unavailable_task"
                    continue
                ts = task.get("state")
                rs = rep.get("state")
                job = rep.get("job")
                ts = ts if isinstance(ts, dict) else {}
                rs = rs if isinstance(rs, dict) else {}
                job = job if isinstance(job, dict) else {}
                entry.update(snapshot_state=task_state(ts.get("state")),
                             replication_state=task_state(rs.get("state")),
                             job_state=task_state(job.get("state")))
                assoc = rep.get("periodic_snapshot_tasks")
                ids = [x.get("id") if isinstance(x, dict) else x for x in assoc] if isinstance(assoc, list) else None
                layout = (task.get("enabled") is True and rep.get("enabled") is True
                          and task.get("dataset") == source and task.get("recursive") is recursive
                          and rep.get("source_datasets") == [source] and rep.get("target_dataset") == replica
                          and rep.get("recursive") is recursive and rep.get("direction") == "PUSH"
                          and rep.get("transport") == "LOCAL" and rep.get("auto") is True
                          and ids == [sid])
                entry["expected_layout_matches"] = layout
                if not layout:
                    entry["assessment"] = "layout_or_enablement_mismatch"
                    continue
                latest = standard_suffix(ts.get("last_snapshot"), source, recursive)
                replicated = standard_suffix(rs.get("last_snapshot"), source, recursive)
                entry.update(latest_snapshot=latest, replicated_snapshot=replicated,
                             snapshot_labels_match=latest == replicated if latest and replicated else None)
                if replicated:
                    try:
                        rows = await backend.query("backup_root_pair", name, replicated)
                        entry["root_pair"], entry["age_hours"] = root_pair_evidence(name, replicated, rows, now)
                    except Exception:
                        pass
                if any(entry[k] in {"ERROR", "FAILED", "ABORTED"} for k in
                       ("snapshot_state", "replication_state", "job_state")):
                    entry["assessment"] = "reported_failure"
                elif (entry["snapshot_state"] != "FINISHED" or entry["replication_state"] != "FINISHED"
                      or entry["job_state"] != "SUCCESS"):
                    entry["assessment"] = "task_not_confirmed_finished"
                elif entry["root_pair"] != "fresh":
                    entry["assessment"] = "root_pair_" + entry["root_pair"]
                elif entry["snapshot_labels_match"] is not True:
                    entry["assessment"] = "latest_snapshot_not_confirmed_replicated"
                else:
                    entry["assessment"] = "fresh_matching_root_pair"
    except TimeoutError:
        pass
    for name, (sid, rid, *_) in BACKUP_PROFILES.items():
        report.setdefault(name, {"snapshot_task_id": sid, "replication_task_id": rid,
                                 "assessment": "deadline_or_unavailable", "root_pair": "unverified"})
    return {"workflow": "backup_audit", "version": 1,
            "observed_at": observed.isoformat(), "freshness_limit_hours": 36,
            "task_inventory_complete": len(inventory) == 2,
            "profiles": report,
            "coverage": ("Fixed task/layout metadata and exact root snapshot GUID/creation equality "
                         "at the latest reported replicated label; 36-hour freshness threshold. "
                         "No recursive descendant inventory, retention-policy audit, file bytes, "
                         "database archives, HA backups, offsite copies, restore or maintenance readiness proof.")}


# Separate projection: leave existing apps and health_summary contracts unchanged.
def audit_version(value):
    return value if isinstance(value, str) and re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,79}", value) else None


def audit_app_updates(rows):
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows[:MAX_ROWS]):
        raise ValueError("Invalid application inventory")
    items = []
    for row in rows[:MAX_ROWS]:
        name = audit_version(row.get("name"))
        installed_catalog = audit_version(row.get("version"))
        display = audit_version(row.get("human_version"))
        target_catalog = audit_version(row.get("latest_version"))
        target_app = audit_version(row.get("latest_app_version"))
        installed_app = None
        # TrueNAS catalog human_version convention: app_version + "_" + catalog version.
        # Do not guess when the suffix is absent, or treat custom versions as upstream versions.
        custom = row.get("custom_app")
        custom = custom if type(custom) is bool else None
        if custom is False and display and installed_catalog:
            suffix = "_" + installed_catalog
            if display.endswith(suffix):
                installed_app = audit_version(display[:-len(suffix)])
        flags = {field: row[field] if type(row.get(field)) is bool else None
                 for field in ("upgrade_available", "image_updates_available", "action_required")}
        catalog_update, image_update = flags["upgrade_available"], flags["image_updates_available"]
        if catalog_update is None or image_update is None or custom is None:
            change = "unknown"
        elif custom:
            change = "custom_image_update_reported" if image_update else "custom_review_required"
            if catalog_update:
                change = "unknown"
        elif catalog_update:
            if not all((installed_catalog, target_catalog, installed_app, target_app)):
                change = "target_or_version_unknown"
            elif installed_catalog == target_catalog:
                change = "inconsistent_catalog_metadata"
            elif installed_app == target_app:
                change = "same_reported_application_version"
            else:
                change = "different_reported_application_version"
        elif image_update:
            change = "image_update_reported"
        elif target_catalog and installed_catalog and target_catalog != installed_catalog:
            change = "inconsistent_catalog_metadata"
        else:
            change = "no_update_reported"
        state = row.get("state")
        if not isinstance(state, str) or state not in {
                "RUNNING", "STOPPED", "STOPPING", "DEPLOYING", "CRASHED", "ERROR"}:
            state = None
        items.append({"name": name, "state": state, "custom_app": custom,
                      "installed_catalog_version": installed_catalog,
                      "installed_human_version": display,
                      "installed_app_version": installed_app,
                      "latest_catalog_version": target_catalog,
                      "latest_app_version": target_app, **flags,
                      "classification": change,
                      "database_review_required": name in {"authentik-catalog", "mealie", "romm", "semaphore"},
                      "maintenance_authorized": False})
    names = [item["name"] for item in items]
    complete = len(rows) < MAX_ROWS and None not in names and len(set(names)) == len(names)
    return {"items": items, "count": len(items), "inventory_complete": complete,
            "possibly_more": len(rows) >= MAX_ROWS}


APP_AUDIT_COVERAGE = (
    "Reported app.query metadata and exact version-string comparison only. "
    "No changelog, security advisory, database engine, runtime digest, backup, restore, "
    "endpoint or maintenance readiness proof. Same app version is not a harmless update. "
    "Custom apps require separate release review. Review exact catalog diffs, official "
    "release notes and direct recovery evidence outside PCTX before recommending maintenance."
)


async def collect_app_updates(backend, timeout=25):
    report = {"workflow": "app_update_audit", "version": 1,
              "coverage": APP_AUDIT_COVERAGE, "maintenance_authorized": False}
    try:
        async with asyncio.timeout(timeout):
            report.update(audit_app_updates(await backend.query("apps")))
        report["status"] = "complete" if report["inventory_complete"] else "partial"
    except Exception:
        report.update({"items": None, "count": None, "inventory_complete": False,
                       "possibly_more": None, "status": "unavailable"})
    report["observed_at"] = datetime.now(timezone.utc).isoformat()
    return report


# Storage audit: reuse pool.query; do not return device paths, GUIDs, serials,
# raw topology, status detail or arbitrary nested scan metadata.
STORAGE_MAX_POOLS = 32
STORAGE_MAX_NODES = 256
STORAGE_GROUPS = ("data", "cache", "log", "spare", "special", "dedup")
VDEV_STATES = {"ONLINE", "DEGRADED", "FAULTED", "OFFLINE", "UNAVAIL",
               "REMOVED", "AVAIL", "INUSE", "UNKNOWN", "SUSPENDED"}
ERROR_FIELDS = ("read_errors", "write_errors", "checksum_errors")


def storage_uint(value):
    return value if type(value) is int and 0 <= value < 2**64 else None


def storage_percent(value):
    # TrueNAS fragmentation may be a decimal string; bool and "-" are unknown.
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}", value):
        value = int(value)
    return value if type(value) is int and 0 <= value <= 100 else None


def storage_enum(value, allowed):
    return value if isinstance(value, str) and value in allowed else None


def storage_timestamp(value):
    # Accept only timezone-aware ISO timestamps, not arbitrary text or guessed time zones.
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.utcoffset() is None:
            return None
        return stamp.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        return None


def summarize_vdevs(topology):
    result = {"topology_complete": True, "nodes": 0, "leaf_disks": 0,
              "non_online_disks": 0, "unknown_disk_state": 0,
              "non_online_nodes": 0, "unknown_node_state": 0,
              "spare_available": 0, "error_counter_nodes": 0,
              "nodes_with_reported_errors": 0}
    if not isinstance(topology, dict):
        result["topology_complete"] = False
        return result
    stack = []
    for group in STORAGE_GROUPS:
        roots = topology.get(group)
        if not isinstance(roots, list) or (group == "data" and not roots):
            result["topology_complete"] = False
            continue
        if len(stack) + len(roots) > STORAGE_MAX_NODES:
            result["topology_complete"] = False
        stack.extend((node, group, 0) for node in roots[:max(0, STORAGE_MAX_NODES-len(stack))])
    while stack:
        if result["nodes"] >= STORAGE_MAX_NODES:
            result["topology_complete"] = False
            break
        node, group, depth = stack.pop()
        if not isinstance(node, dict):
            result["topology_complete"] = False
            continue
        result["nodes"] += 1
        status = storage_enum(node.get("status"), VDEV_STATES)
        available_spare = group == "spare" and status == "AVAIL"
        if available_spare:
            result["spare_available"] += 1
        elif status is None or status == "UNKNOWN":
            result["unknown_node_state"] += 1
        elif status != "ONLINE" and not (group == "spare" and status == "INUSE"):
            result["non_online_nodes"] += 1
        errors = [storage_uint(node.get(key)) for key in ERROR_FIELDS]
        if all(value is not None for value in errors):
            result["error_counter_nodes"] += 1
        if any(value is not None and value > 0 for value in errors):
            result["nodes_with_reported_errors"] += 1
        children = node.get("children")
        if not isinstance(children, list):
            result["topology_complete"] = False
            continue
        if node.get("type") == "DISK" and not children:
            result["leaf_disks"] += 1
            if status is None or status == "UNKNOWN":
                result["unknown_disk_state"] += 1
            elif status != "ONLINE" and not (group == "spare" and status in {"AVAIL", "INUSE"}):
                result["non_online_disks"] += 1
        elif not children:
            # File, missing, or unexpected leaf type is not a confirmed disk.
            result["topology_complete"] = False
        if children:
            remaining = max(0, STORAGE_MAX_NODES - result["nodes"] - len(stack))
            if depth >= 8 or len(children) > remaining:
                result["topology_complete"] = False
            if depth < 8:
                stack.extend((child, group, depth + 1) for child in children[:remaining])
    return result


def summarize_scan(scan):
    if not isinstance(scan, dict):
        return {"function": None, "state": None, "errors": None,
                "started_at": None, "ended_at": None}
    return {"function": storage_enum(scan.get("function"), {"SCRUB", "RESILVER", "NONE"}),
            "state": storage_enum(scan.get("state"), {"FINISHED", "SCANNING", "CANCELED", "NONE", "PAUSED"}),
            "errors": storage_uint(scan.get("errors")),
            "started_at": storage_timestamp(scan.get("start_time")),
            "ended_at": storage_timestamp(scan.get("end_time"))}


def audit_storage(rows):
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows[:STORAGE_MAX_POOLS]):
        raise ValueError("Invalid pool inventory")
    items = []
    for row in rows[:STORAGE_MAX_POOLS]:
        size, allocated, free = (storage_uint(row.get(k)) for k in ("size", "allocated", "free"))
        valid = size is not None and size > 0 and allocated is not None and allocated <= size
        pct = round(100 * allocated / size, 2) if valid else None
        if not valid:
            capacity = "unknown"
        elif allocated * 100 > size * 90:
            capacity = "urgent"
        elif allocated * 100 > size * 80:
            capacity = "investigate"
        else:
            capacity = "below_investigation_threshold"
        items.append({"name": audit_version(row.get("name")),
                      "status": storage_enum(row.get("status"), VDEV_STATES),
                      "healthy": row["healthy"] if type(row.get("healthy")) is bool else None,
                      "warning": row["warning"] if type(row.get("warning")) is bool else None,
                      "size_bytes": size, "allocated_bytes": allocated, "free_bytes": free,
                      "allocated_percent": pct, "capacity_assessment": capacity,
                      "fragmentation_percent": storage_percent(row.get("fragmentation")),
                      "vdevs": summarize_vdevs(row.get("topology")),
                      "latest_reported_scan": summarize_scan(row.get("scan"))})
    names = [item["name"] for item in items]
    complete = len(rows) <= STORAGE_MAX_POOLS and None not in names and len(set(names)) == len(names)
    return {"items": items, "count": len(items), "inventory_complete": complete,
            "possibly_more": len(rows) > STORAGE_MAX_POOLS}


STORAGE_AUDIT_COVERAGE = (
    "Imported pools from one fixed pool.query. Capacity uses reported allocated/size "
    "with investigation above 80% and urgent above 90%; not usable dataset space. "
    "Vdev/leaf state and error-counter coverage are separate; missing counters are unknown. "
    "Latest reported scan may be a resilver, not a scrub; missing timestamps do not prove freshness. "
    "No SMART, temperatures, scrub schedule, dataset quotas, historical growth forecast, "
    "restore or maintenance readiness proof. Compare dated samples outside PCTX."
)


async def collect_storage(backend, timeout=25):
    report = {"workflow": "storage_audit", "version": 1,
              "coverage": STORAGE_AUDIT_COVERAGE, "maintenance_authorized": False}
    try:
        async with asyncio.timeout(timeout):
            report.update(audit_storage(await backend.query("pools")))
        report["status"] = "complete" if report["inventory_complete"] else "partial"
    except Exception:
        report.update({"items": None, "count": None, "inventory_complete": False,
                       "possibly_more": None, "status": "unavailable"})
    report["observed_at"] = datetime.now(timezone.utc).isoformat()
    return report


class BearerGate:
    """Require one exact bearer header for every HTTP request, including discovery."""
    def __init__(self, app, token):
        if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
            raise ValueError("Dedicated endpoint bearer token required")
        self.app = app
        self.expected = b"Bearer " + token.encode("ascii")

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        supplied = [v for k, v in scope["headers"] if k.lower() == b"authorization"]
        if len(supplied) != 1 or not hmac.compare_digest(supplied[0], self.expected):
            await PlainTextResponse("Unauthorized", 401)(scope, receive, send)
            return
        await self.app(scope, receive, send)


def build_app(backend, token):
    mcp = FastMCP("HomeLab read-only diagnostics")

    async def read(kind):
        try:
            return project(kind, await backend.query(kind))
        except Exception:
            # Return an explicit error, not an empty healthy inventory.
            return {"items": None, "error": "Diagnostic unavailable; inspect role and connectivity.",
                    "coverage": COVERAGE[kind]}

    @mcp.tool()
    async def pools() -> dict:
        """Read imported ZFS pool summary. No filesystem access or mutation."""
        return await read("pools")

    @mcp.tool()
    async def apps() -> dict:
        """Read reported app status and update flags. No app configuration."""
        return await read("apps")

    @mcp.tool()
    async def alerts() -> dict:
        """Read alert class, severity, and dismissal metadata. No alert contents."""
        return await read("alerts")

    @mcp.tool()
    async def snapshot_tasks() -> dict:
        """Read bounded periodic snapshot task state and standard snapshot timestamp labels."""
        return await read("snapshot_tasks")

    @mcp.tool()
    async def replication_tasks() -> dict:
        """Read bounded replication task and job state. No raw configuration or errors."""
        return await read("replication_tasks")

    @mcp.tool()
    async def health_summary() -> dict:
        """Run the versioned fixed read-only health summary. Not a restore or readiness gate."""
        return await collect_health(read)

    @mcp.tool()
    async def backup_audit() -> dict:
        """Audit fixed snapshot and replication profiles and recent matching root snapshot identities. Read-only."""
        return await collect_backup(backend)

    @mcp.tool()
    async def app_update_audit() -> dict:
        """Audit reported installed and target app versions. Read-only metadata, not upgrade readiness."""
        return await collect_app_updates(backend)

    @mcp.tool()
    async def storage_audit() -> dict:
        """Audit pool capacity, aggregate vdev evidence and latest reported scan. Read-only."""
        return await collect_storage(backend)

    return BearerGate(mcp.http_app(), token)


if __name__ == "__main__":
    import uvicorn
    # This is a deployment candidate only. CI injects a fake backend instead.
    uvicorn.run(build_app(TrueNASReadOnly(settings(os.environ)),
                          os.environ["DIAGNOSTICS_BEARER_TOKEN"]),
                host="0.0.0.0", port=18000, access_log=False)
