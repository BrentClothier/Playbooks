"""Disposable, network-isolated compatibility test. Never point at real MCP."""
import asyncio
import importlib.metadata
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time

from fastmcp import Client

FIXTURE = "http://127.0.0.1:18000/mcp"
PCTX = "http://127.0.0.1:18080/mcp"


def wait_for_port(proc, port):
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"service exited: {proc.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            time.sleep(0.25)
    raise TimeoutError(f"service not ready on {port}")


def text_result(result):
    return "\n".join(part.text for part in result.content if part.type == "text")


async def check():
    async with Client(FIXTURE, timeout=60) as client:
        assert {tool.name for tool in await client.list_tools()} == {"probe"}
        direct = [
            await client.call_tool("probe", {"value": value})
            for value in (7, 11)
        ]
        raw_bytes = sum(len(text_result(result).encode()) for result in direct)
        for value, result in zip((7, 11), direct):
            assert f"fixture-{value}" in text_result(result)

    async with Client(PCTX, timeout=60) as client:
        tools = {tool.name for tool in await client.list_tools()}
        assert tools == {"list_functions", "get_function_details", "execute_typescript"}, tools
        listing = text_result(await client.call_tool("list_functions", {}))
        assert "Fixture" in listing and "probe" in listing, listing
        details = text_result(await client.call_tool(
            "get_function_details", {"functions": ["Fixture.probe"]}))
        assert "probe" in details and "value" in details, details
        started = time.monotonic()
        response = await client.call_tool("execute_typescript", {"code": """
async function run() {
    const a = await Fixture.probe({value: 7});
    const b = await Fixture.probe({value: 11});
    return {
        passed: JSON.stringify(a).includes("fixture-7") &&
                JSON.stringify(b).includes("fixture-11"),
        calls: 2
    };
}
"""})
        output = text_result(response)
        assert output.startswith("Code Executed Successfully: true"), output[:1000]
        match = re.search(r"# Return Value\s*```json\s*(.*?)\s*```", output, re.S)
        assert match, output[:1000]
        assert json.loads(match.group(1)) == {"passed": True, "calls": 2}
        assert "x" * 100 not in output
        execution_bytes = len(output.encode())
        assert execution_bytes < raw_bytes
        print(json.dumps({
            "synthetic_only": True,
            "catalog_verified": True,
            "batched_calls": 2,
            "direct_result_text_bytes": raw_bytes,
            "code_mode_result_text_bytes": execution_bytes,
            "discovery_text_bytes": len(listing.encode()) + len(details.encode()),
            "execution_seconds": round(time.monotonic() - started, 3),
            "fastmcp_version": importlib.metadata.version("fastmcp"),
            "mcp_sdk_version": importlib.metadata.version("mcp"),
        }, sort_keys=True))


def main():
    assert os.getuid() != 0
    Path(os.environ["HOME"]).mkdir(mode=0o700, exist_ok=True)
    processes = []
    try:
        fixture = subprocess.Popen([sys.executable, "/pilot/fixture.py"])
        processes.append(fixture)
        wait_for_port(fixture, 18000)
        pctx = subprocess.Popen([
            "/usr/local/bin/pctx", "--config", "/pilot/pctx.json",
            "code-mode", "start", "--host", "127.0.0.1", "--port", "18080", "--no-banner"
        ])
        processes.append(pctx)
        wait_for_port(pctx, 18080)
        asyncio.run(asyncio.wait_for(check(), timeout=90))
        print("PCTX synthetic HTTP Code Mode compatibility passed")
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
