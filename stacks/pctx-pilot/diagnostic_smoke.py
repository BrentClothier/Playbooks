"""Isolated CI test for the fixed diagnostic MCP and PCTX authentication."""
import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from unittest.mock import AsyncMock, patch

import httpx
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from diagnostics import TrueNASReadOnly, project, settings, QUERIES, collect_health, HEALTH_GROUPS, collect_backup, backup_query, root_pair_evidence, BACKUP_PROFILES, audit_app_updates, collect_app_updates, audit_storage, collect_storage
from smoke import wait_for_port, text_result, FIXTURE, PCTX


async def check_transport():
    config = settings({"DIAGNOSTICS_TRUENAS_URL": "https://fixture.invalid",
                       "DIAGNOSTICS_TRUENAS_USERNAME": "fixture-reader",
                       "DIAGNOSTICS_TRUENAS_API_KEY": "synthetic-only"})
    assert config[0] == "wss://fixture.invalid/api/current"
    for bad in ("http://fixture.invalid", "https://user@fixture.invalid",
                "https://fixture.invalid/unapproved", "https://fixture.invalid?q=x"):
        try:
            settings({"DIAGNOSTICS_TRUENAS_URL": bad,
                      "DIAGNOSTICS_TRUENAS_USERNAME": "fixture-reader",
                      "DIAGNOSTICS_TRUENAS_API_KEY": "synthetic-only"})
        except ValueError:
            pass
        else:
            raise AssertionError("Accepted invalid upstream")
    reader = TrueNASReadOnly(config)
    with patch("diagnostics.NoRedirect", new_callable=AsyncMock) as connect:
        ws = connect.return_value
        ws.recv = AsyncMock(side_effect=[
            json.dumps({"id": 1, "result": {"response_type": "SUCCESS"}}),
            json.dumps({"id": 2, "result": [{"name": "fixture-pool"}]})])
        ws.send = AsyncMock()
        ws.close = AsyncMock()
        result = await reader.query("pools")
        assert result == [{"name": "fixture-pool"}]
        assert connect.call_args.kwargs["ssl"].check_hostname
        assert connect.call_args.kwargs["proxy"] is None
        messages = [json.loads(call.args[0]) for call in ws.send.await_args_list]
        assert [message["method"] for message in messages] == ["auth.login_ex", "pool.query"]
        assert messages[1]["params"] == QUERIES["pools"][1]
        try:
            await reader.query("app.stop")
        except ValueError:
            pass
        else:
            raise AssertionError("Arbitrary method accepted")
        assert ws.send.await_count == 2
        await reader.close()
    assert project("pools", [{"name": "x", "size": {"secret": "blocked"}}])["items"][0]["size"] is None
    assert project("alerts", [{"klass": "Fixture"}] * 101)["possibly_more"]
    assert set(QUERIES) == {"pools", "apps", "alerts", "snapshot_tasks", "replication_tasks"}
    assert QUERIES["snapshot_tasks"] == ("pool.snapshottask.query", [[], {"limit": 100}])
    assert QUERIES["replication_tasks"] == ("replication.query", [[], {"limit": 100}])
    row = project("replication_tasks", [{"id": 1, "enabled": "true", "recursive": True,
                  "state": {"state": "ERROR", "last_snapshot": "private@DO_NOT_RETURN_FIXTURE"},
                  "job": {"state": "FAILED", "progress": {"percent": 120}, "error": "DO_NOT_RETURN_FIXTURE"}}])["items"][0]
    assert row["enabled"] is None and row["state"] == "ERROR" and row["job_state"] == "FAILED"
    assert row["last_snapshot"] is None and row["job_percent"] is None
    assert "DO_NOT_RETURN_FIXTURE" not in json.dumps(row)
    assert project("snapshot_tasks", [{"state": "bad", "enabled": True}])["items"][0]["state"] is None

    # Exact bounded queries cannot be supplied arbitrary paths or suffixes.
    for profile, (_, _, src, dst, _) in BACKUP_PROFILES.items():
        suffix = "auto-2025-01-02_04-15"
        method, params = backup_query("backup_root_pair", profile, suffix)
        assert method == "pool.snapshot.query"
        assert params == [[["id", "in", [src + "@" + suffix, dst + "@" + suffix]]],
                          {"limit": 3, "extra": {"properties": ["guid", "creation"]}}]
        rows = [{"id": ds + "@" + suffix, "properties": {"guid": {"rawvalue": "123"},
                 "creation": {"rawvalue": "1735791300"}}} for ds in (src, dst)]
        assert root_pair_evidence(profile, suffix, rows, 1735794900) == ("fresh", 1.0)
        assert root_pair_evidence(profile, suffix, rows, 1735791300 + 37 * 3600) == ("stale", 37.0)
        assert root_pair_evidence(profile, suffix, rows[:1], 1735794900) == ("missing", None)
        assert root_pair_evidence(profile, suffix, rows + rows, 1735794900) == ("unverified", None)
        assert root_pair_evidence(profile, suffix, rows, 1735791299) == ("unverified", None)
        rows[1]["properties"]["guid"]["rawvalue"] = "456"
        assert root_pair_evidence(profile, suffix, rows, 1735794900) == ("mismatch", None)
    for profile, suffix in (("arbitrary/path", "auto-2025-01-02_04-15"),
                            ("personal", "private@auto-2025-01-02_04-15"),
                            ("personal", "x" * 200)):
        try:
            backup_query("backup_root_pair", profile, suffix)
        except ValueError:
            pass
        else:
            raise AssertionError("Accepted unapproved snapshot query")
    from diagnostic_fixture import Fixture
    fixture = Fixture()
    storage = await collect_storage(fixture)
    assert storage["inventory_complete"] and storage["status"] == "complete"
    pool = storage["items"][0]
    assert pool["allocated_percent"] == 25 and pool["fragmentation_percent"] == 24
    assert pool["vdevs"]["topology_complete"]
    assert pool["vdevs"]["leaf_disks"] == 2 and pool["vdevs"]["non_online_disks"] == 1
    assert pool["vdevs"]["error_counter_nodes"] == 1
    assert pool["vdevs"]["nodes_with_reported_errors"] == 1
    assert pool["latest_reported_scan"]["errors"] == 0
    assert pool["latest_reported_scan"]["ended_at"] == "2026-01-02T03:04:05+00:00"
    assert "DO_NOT_RETURN_FIXTURE" not in json.dumps(storage)
    pool_row = (await fixture.query("pools"))[0]
    for allocated, expected in ((80000, "below_investigation_threshold"), (80001, "investigate"),
                                (90000, "investigate"), (90001, "urgent"),
                                (True, "unknown"), (100001, "unknown"), (None, "unknown")):
        item = audit_storage([{**pool_row, "allocated": allocated}])["items"][0]
        assert item["capacity_assessment"] == expected, item
    item = audit_storage([{**pool_row, "topology": None, "scan": None, "fragmentation": "-"}])["items"][0]
    assert not item["vdevs"]["topology_complete"]
    assert item["latest_reported_scan"]["errors"] is None and item["fragmentation_percent"] is None
    huge = {**pool_row["topology"], "data": pool_row["topology"]["data"] * 300}
    item = audit_storage([{**pool_row, "topology": huge}])["items"][0]
    assert not item["vdevs"]["topology_complete"] and item["vdevs"]["nodes"] <= 256
    assert not audit_storage([pool_row, pool_row])["inventory_complete"]
    assert audit_storage([pool_row] * 33)["possibly_more"]
    assert not audit_storage([pool_row] * 33)["inventory_complete"]
    item = audit_storage([{**pool_row, "scan": {"function": "RESILVER", "state": "FINISHED",
                                              "end_time": "DO_NOT_RETURN_FIXTURE"}}])["items"][0]
    assert item["latest_reported_scan"]["function"] == "RESILVER"
    assert item["latest_reported_scan"]["ended_at"] is None

    updates = await collect_app_updates(fixture)
    assert updates["inventory_complete"] and updates["status"] == "complete"
    assert updates["items"][0]["classification"] == "same_reported_application_version"
    assert updates["items"][0]["installed_app_version"] == "2.3.4"
    assert updates["items"][0]["latest_catalog_version"] == "1.0.1"
    assert updates["maintenance_authorized"] is False
    assert "DO_NOT_RETURN_FIXTURE" not in json.dumps(updates)
    base = (await fixture.query("apps"))[0]
    for changes, classification in (
        ({"latest_app_version": "2.4.0"}, "different_reported_application_version"),
        ({"latest_app_version": {"secret": "DO_NOT_RETURN_FIXTURE"}}, "target_or_version_unknown"),
        ({"latest_version": "1.0.0"}, "inconsistent_catalog_metadata"),
        ({"human_version": "2.3.4"}, "target_or_version_unknown"),
        ({"upgrade_available": "true"}, "unknown"),
        ({"custom_app": True, "upgrade_available": False, "image_updates_available": True}, "custom_image_update_reported"),
        ({"upgrade_available": False, "latest_version": "1.0.0"}, "no_update_reported"),
    ):
        item = audit_app_updates([{**base, **changes}])["items"][0]
        assert item["classification"] == classification, item
        assert item["maintenance_authorized"] is False
        assert "DO_NOT_RETURN_FIXTURE" not in json.dumps(item)
    assert not audit_app_updates([base, base])["inventory_complete"]
    assert not audit_app_updates([base] * 101)["inventory_complete"]
    assert audit_app_updates([base] * 101)["possibly_more"]
    assert not audit_app_updates([{**base, "name": {"secret": "DO_NOT_RETURN_FIXTURE"}}])["inventory_complete"]

    audit = await collect_backup(fixture, now=1735794900)
    assert audit["task_inventory_complete"]
    assert set(audit["profiles"]) == set(BACKUP_PROFILES)
    assert all(r["assessment"] == "fresh_matching_root_pair" for r in audit["profiles"].values())
    assert all(r["age_hours"] == 1.0 for r in audit["profiles"].values())
    assert "DO_NOT_RETURN_FIXTURE" not in json.dumps(audit)
    assert "USB_Storage_Space" not in json.dumps(audit)
    assert "12345" not in json.dumps(audit)

    class FailedFixture(Fixture):
        async def query(self, kind, profile=None, suffix=None):
            rows = await super().query(kind, profile, suffix)
            if kind == "replication_tasks":
                rows[0]["job"]["state"] = "FAILED"
                rows[1]["target_dataset"] = "unapproved"
                rows.pop()
            return rows
    audit = await collect_backup(FailedFixture(), now=1735794900)
    assert audit["profiles"]["nvme-appdata"]["assessment"] == "reported_failure"
    assert audit["profiles"]["personal"]["assessment"] == "layout_or_enablement_mismatch"
    assert audit["profiles"]["sata-appdata"]["assessment"] == "missing_or_unavailable_task"

    class SlowFixture(Fixture):
        async def query(self, kind, profile=None, suffix=None):
            await asyncio.sleep(1)
            return await super().query(kind, profile, suffix)
    assert (await collect_storage(SlowFixture(), timeout=0.01))["status"] == "unavailable"
    assert (await collect_app_updates(SlowFixture(), timeout=0.01))["status"] == "unavailable"
    audit = await collect_backup(SlowFixture(), timeout=0.01)
    assert not audit["task_inventory_complete"]
    assert all(r["assessment"] == "deadline_or_unavailable" for r in audit["profiles"].values())

    async def partial(kind):
        if kind == "replication_tasks":
            return {"items": None, "error": "unavailable"}
        if kind == "apps":
            return project(kind, [{"name": "fixture", "state": "RUNNING"}] * 100)
        return project(kind, [])
    summary = await collect_health(partial)
    assert not summary["collection_complete"]
    assert summary["groups"]["apps"]["status"] == "partial"
    assert summary["groups"]["replication_tasks"]["status"] == "unavailable"
    assert summary["groups"]["pools"]["count"] == 0
    assert "healthy" not in summary

    async def slow(kind):
        await asyncio.sleep(1)
        return project(kind, [])
    summary = await collect_health(slow, timeout=0.01)
    assert not summary["collection_complete"]
    assert set(summary["groups"]) == set(HEALTH_GROUPS)
    assert all(g["status"] == "unavailable" for g in summary["groups"].values())


async def check(token):
    await check_transport()
    async with httpx.AsyncClient(timeout=5, trust_env=False) as http:
        payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            response = await http.post(FIXTURE, json=payload, headers=headers)
            assert response.status_code == 401, response.status_code
        response = await http.get(FIXTURE, headers={"Authorization": "Bearer wrong"})
        assert response.status_code == 401
        response = await http.delete(FIXTURE, headers={"Authorization": "Bearer wrong"})
        assert response.status_code == 401
        response = await http.post(FIXTURE, json=payload, headers=[
            ("Authorization", "Bearer " + token), ("Authorization", "Bearer wrong")])
        assert response.status_code == 401
    transport = StreamableHttpTransport(FIXTURE, headers={"Authorization": "Bearer " + token})
    async with Client(transport, timeout=30) as client:
        assert {tool.name for tool in await client.list_tools()} == {"pools", "apps", "alerts", "snapshot_tasks", "replication_tasks", "health_summary", "backup_audit", "app_update_audit", "storage_audit"}
        for name, marker in (("pools", "fixture-pool"), ("apps", "fixture-app"), ("alerts", "FixtureAlert")):
            output = text_result(await client.call_tool(name, {}))
            assert marker in output and "DO_NOT_RETURN_FIXTURE" not in output
        for name in ("snapshot_tasks", "replication_tasks", "health_summary", "backup_audit"):
            output = text_result(await client.call_tool(name, {}))
            assert "auto-2025-01-02_04-15" in output and "DO_NOT_RETURN_FIXTURE" not in output
        output = text_result(await client.call_tool("storage_audit", {}))
        assert "fixture-pool" in output and "DO_NOT_RETURN_FIXTURE" not in output
        output = text_result(await client.call_tool("app_update_audit", {}))
        assert "same_reported_application_version" in output and "DO_NOT_RETURN_FIXTURE" not in output
        result = await client.call_tool("app_stop", {}, raise_on_error=False)
        assert result.is_error, "Unexpected mutation tool available"

    async with Client(PCTX, timeout=60) as client:
        assert {tool.name for tool in await client.list_tools()} == {
            "list_functions", "get_function_details", "execute_typescript"}
        listing = text_result(await client.call_tool("list_functions", {}))
        assert "Diagnostics" in listing and all(name in listing for name in ("pools", "apps", "alerts", "snapshotTasks", "replicationTasks", "healthSummary", "backupAudit", "appUpdateAudit", "storageAudit")), listing
        assert "app_stop" not in listing
        output = text_result(await client.call_tool("execute_typescript", {"code": """
async function run() {
    const pools = await Diagnostics.pools();
    const apps = await Diagnostics.apps();
    const alerts = await Diagnostics.alerts();
    return {
        pool: JSON.stringify(pools).includes("fixture-pool"),
        app: JSON.stringify(apps).includes("fixture-app"),
        alert: JSON.stringify(alerts).includes("FixtureAlert"),
        leaked: [pools, apps, alerts].some(x => JSON.stringify(x).includes("DO_NOT_RETURN_FIXTURE"))
    };
}
"""}))
        assert output.startswith("Code Executed Successfully: true"), output[:1000]
        match = re.search(r"# Return Value\s*```json\s*(.*?)\s*```", output, re.S)
        assert match, output[:1000]
        assert json.loads(match.group(1)) == {"pool": True, "app": True, "alert": True, "leaked": False}
    print("Restricted diagnostics: authentication, fixed RPC, projection, denied mutation and PCTX batch passed")


def main():
    assert os.getuid() != 0
    Path(os.environ["HOME"]).mkdir(mode=0o700, exist_ok=True)
    token = secrets.token_urlsafe(32)
    env = {**os.environ, "DIAGNOSTICS_BEARER_TOKEN": token}
    processes = []
    try:
        fixture = subprocess.Popen([sys.executable, "/pilot/diagnostic_fixture.py"], env=env)
        processes.append(fixture)
        wait_for_port(fixture, 18000)
        pctx = subprocess.Popen([
            "/usr/local/bin/pctx", "--config", "/pilot/pctx-diagnostics.json",
            "code-mode", "start", "--host", "127.0.0.1", "--port", "18080", "--no-banner"
        ], env=env)
        processes.append(pctx)
        wait_for_port(pctx, 18080)
        asyncio.run(asyncio.wait_for(check(token), timeout=90))
    finally:
        for proc in reversed(processes):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

if __name__ == "__main__":
    main()
