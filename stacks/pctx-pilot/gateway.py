"""Authenticated, bounded MCP interface to a loopback-only PCTX process.

No generic proxy, arbitrary upstream, or direct administrative MCP route.
"""
import asyncio
import os
from fastmcp import Client, FastMCP
from diagnostics import BearerGate

UPSTREAM = "http://127.0.0.1:18080/mcp"
MAX_OUTPUT = 65536
MAX_CODE = 16384

def build_gateway(token):
    mcp = FastMCP("HomeLab PCTX read-only pilot")
    lock = asyncio.Lock()

    async def invoke(name, args):
        if lock.locked():
            raise RuntimeError("Code Mode busy; no request queued")
        async with lock:
            try:
                async with asyncio.timeout(100):
                    async with Client(UPSTREAM, timeout=90) as client:
                        result = await client.call_tool(name, args)
                        if result.is_error:
                            raise RuntimeError("Code Mode tool failed")
                        parts = []
                        size = 0
                        for part in result.content:
                            if part.type != "text":
                                raise RuntimeError("Unexpected Code Mode content")
                            size += len(part.text.encode("utf-8"))
                            if size > MAX_OUTPUT:
                                raise RuntimeError("Code Mode result too large")
                            parts.append(part.text)
                        return "\n".join(parts)
            except Exception:
                raise RuntimeError("Code Mode unavailable, failed or exceeded limits; inspect before retry") from None

    @mcp.tool()
    async def list_functions() -> str:
        """Discover the restricted read-only HomeLab diagnostic functions."""
        return await invoke("list_functions", {})

    @mcp.tool()
    async def get_function_details(functions: list[str]) -> str:
        """Get TypeScript details for selected read-only diagnostic functions."""
        allowed = {"Diagnostics." + name for name in (
            "pools", "apps", "alerts", "snapshotTasks", "replicationTasks", "healthSummary", "backupAudit", "appUpdateAudit", "storageAudit"
        )}
        if not 1 <= len(functions) <= len(allowed) or any(name not in allowed for name in functions):
            raise ValueError("Unknown or excessive diagnostic function request")
        return await invoke("get_function_details", {"functions": functions})

    @mcp.tool()
    async def execute_typescript(code: str) -> str:
        """Define async function run() using discovered read-only Diagnostics functions. Return compact results only."""
        if not code or len(code.encode("utf-8")) > MAX_CODE:
            raise ValueError("Code Mode input exceeds bounds")
        return await invoke("execute_typescript", {"code": code})

    @mcp.tool()
    async def health_summary() -> str:
        """Run the fixed versioned HomeLab health summary without generating TypeScript. Read-only."""
        return await invoke("execute_typescript", {
            "code": "async function run() { return await Diagnostics.healthSummary(); }"
        })

    @mcp.tool()
    async def backup_audit() -> str:
        """Run the fixed read-only backup root-pair audit without generating TypeScript."""
        return await invoke("execute_typescript", {
            "code": "async function run() { return await Diagnostics.backupAudit(); }"
        })

    @mcp.tool()
    async def app_update_audit() -> str:
        """Run fixed read-only app version audit; no changelog fetch or maintenance."""
        return await invoke("execute_typescript", {
            "code": "async function run() { return await Diagnostics.appUpdateAudit(); }"
        })

    @mcp.tool()
    async def storage_audit() -> str:
        """Run fixed read-only pool capacity, vdev and scan audit."""
        return await invoke("execute_typescript", {
            "code": "async function run() { return await Diagnostics.storageAudit(); }"
        })

    return BearerGate(mcp.http_app(stateless_http=True), token)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(build_gateway(os.environ["PCTX_INGRESS_TOKEN"]),
                host="0.0.0.0", port=18081, access_log=False, limit_concurrency=16)
