"""CI-only external client for the actual two release-candidate images."""
import asyncio
import json
import os
import socket
import re

import httpx
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

URL = "http://pctx:18081/mcp"

def text(result):
    return "\n".join(part.text for part in result.content if part.type == "text")

async def main():
    # From a separate container, the raw PCTX socket must not be reachable.
    try:
        sock = socket.create_connection(("pctx", 18080), timeout=2)
    except OSError:
        pass
    else:
        sock.close()
        raise AssertionError("Raw PCTX exposed on the execution network")
    token = os.environ["PCTX_INGRESS_TOKEN"]
    async with httpx.AsyncClient(timeout=5, trust_env=False) as http:
        for headers in ({}, {"Authorization": "Bearer invalid"},
                        {"Authorization": "Bearer " + os.environ["DIAGNOSTICS_BEARER_TOKEN"]}):
            r = await http.post(URL, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                headers=headers)
            assert r.status_code == 401
        r = await http.post(URL, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                            headers=[("Authorization", "Bearer " + token),
                                     ("Authorization", "Bearer invalid")])
        assert r.status_code == 401
    transport = StreamableHttpTransport(URL, headers={"Authorization": "Bearer " + token})
    async with Client(transport, timeout=100) as client:
        assert {tool.name for tool in await client.list_tools()} == {
            "list_functions", "get_function_details", "execute_typescript", "health_summary", "backup_audit", "app_update_audit", "storage_audit"}
        listing = text(await client.call_tool("list_functions", {}))
        assert all(name in listing for name in ("pools", "apps", "alerts", "snapshotTasks", "replicationTasks", "healthSummary", "backupAudit", "appUpdateAudit", "storageAudit")), listing
        details = text(await client.call_tool("get_function_details", {"functions": ["Diagnostics.pools", "Diagnostics.snapshotTasks", "Diagnostics.replicationTasks", "Diagnostics.healthSummary", "Diagnostics.backupAudit", "Diagnostics.appUpdateAudit", "Diagnostics.storageAudit"]}))
        assert all(name in details for name in ("pools", "snapshotTasks", "replicationTasks", "healthSummary", "backupAudit", "appUpdateAudit", "storageAudit")), details
        for name, args in (
            ("execute_bash", {"command": "true"}),
            ("get_function_details", {"functions": ["Diagnostics.app_stop"]}),
            ("execute_typescript", {"code": "x" * 16385}),
            ("execute_typescript", {"code": 'async function run() { return "x".repeat(70000); }'}),
        ):
            result = await client.call_tool(name, args, raise_on_error=False)
            assert result.is_error, name
        output = text(await client.call_tool("execute_typescript", {"code": """
async function run() {
    const p = await Diagnostics.pools();
    const a = await Diagnostics.apps();
    const t = await Diagnostics.alerts();
    return {
        passed: JSON.stringify(p).includes("fixture-pool") &&
                JSON.stringify(a).includes("fixture-app") &&
                JSON.stringify(t).includes("FixtureAlert"),
        leaked: [p,a,t].some(x => JSON.stringify(x).includes("DO_NOT_RETURN_FIXTURE"))
    };
}
"""}))
        assert "Code Executed Successfully: true" in output, output[:1000]
        match = re.search(r"# Return Value\s*```json\s*(.*?)\s*```", output, re.S)
        assert match and json.loads(match.group(1)) == {"passed": True, "leaked": False}
        output = text(await client.call_tool("health_summary", {}))
        assert "Code Executed Successfully: true" in output, output[:1000]
        assert "DO_NOT_RETURN_FIXTURE" not in output
        match = re.search(r"# Return Value\s*```json\s*(.*?)\s*```", output, re.S)
        assert match, output[:1000]
        report = json.loads(match.group(1))
        assert report["workflow"] == "health_summary" and report["version"] == 1
        assert report["collection_complete"] is True
        groups = report["groups"]
        assert groups["pools"]["online"] == 1
        assert groups["apps"]["running"] == 1 and groups["apps"]["updates"] == ["fixture-app"]
        assert groups["alerts"]["active"][0]["level"] == "WARNING"
        assert groups["snapshot_tasks"]["tasks"][0]["last_snapshot"] == "auto-2025-01-02_04-15"
        assert groups["replication_tasks"]["tasks"][0]["job_state"] == "SUCCESS"
        assert groups["replication_tasks"]["tasks"][0]["job_percent"] == 100
        output = text(await client.call_tool("backup_audit", {}))
        assert "Code Executed Successfully: true" in output, output[:1000]
        assert all(private not in output for private in ("DO_NOT_RETURN_FIXTURE", "USB_Storage_Space", "12345"))
        match = re.search(r"# Return Value\s*```json\s*(.*?)\s*```", output, re.S)
        assert match, output[:1000]
        audit = json.loads(match.group(1))
        assert audit["workflow"] == "backup_audit" and audit["version"] == 1
        assert audit["task_inventory_complete"] is True
        assert set(audit["profiles"]) == {"nvme-appdata", "personal", "sata-appdata"}
        assert all(p["root_pair"] == "stale" and p["assessment"] == "root_pair_stale"
                   and p["expected_layout_matches"] is True and p["snapshot_labels_match"] is True
                   for p in audit["profiles"].values())
        output = text(await client.call_tool("app_update_audit", {}))
        assert "Code Executed Successfully: true" in output, output[:1000]
        assert "DO_NOT_RETURN_FIXTURE" not in output
        match = re.search(r"# Return Value\s*```json\s*(.*?)\s*```", output, re.S)
        assert match, output[:1000]
        updates = json.loads(match.group(1))
        assert updates["workflow"] == "app_update_audit" and updates["version"] == 1
        assert updates["inventory_complete"] and updates["maintenance_authorized"] is False
        assert updates["items"][0]["classification"] == "same_reported_application_version"
        assert updates["items"][0]["installed_app_version"] == "2.3.4"
        assert updates["items"][0]["latest_catalog_version"] == "1.0.1"
        output = text(await client.call_tool("storage_audit", {}))
        assert "Code Executed Successfully: true" in output, output[:1000]
        assert "DO_NOT_RETURN_FIXTURE" not in output
        match = re.search(r"# Return Value\s*```json\s*(.*?)\s*```", output, re.S)
        assert match, output[:1000]
        storage = json.loads(match.group(1))
        assert storage["workflow"] == "storage_audit" and storage["version"] == 1
        assert storage["inventory_complete"] and storage["maintenance_authorized"] is False
        pool = storage["items"][0]
        assert pool["allocated_percent"] == 25 and pool["fragmentation_percent"] == 24
        assert pool["vdevs"]["leaf_disks"] == 2 and pool["vdevs"]["non_online_disks"] == 1
        assert pool["vdevs"]["error_counter_nodes"] == 1
        assert pool["vdevs"]["nodes_with_reported_errors"] == 1
        assert pool["latest_reported_scan"]["errors"] == 0
    print("Release images: authenticated ingress, denied calls, raw port isolation, batched diagnostics and fixed health/backup workflows passed")

if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), timeout=150))
