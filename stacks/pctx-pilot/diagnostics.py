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
}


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

    async def query(self, kind):
        if kind not in QUERIES:
            raise ValueError("Unsupported diagnostic query")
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
                    method, params = QUERIES[kind]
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
}
COVERAGE = {
    "pools": "Imported pool summary; not a vdev, SMART, or restore test.",
    "apps": "Reported application state and updates; not endpoint health.",
    "alerts": "Alert classes and severity only; no free text or arguments.",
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
    return {"items": items, "possibly_more": len(rows) >= MAX_ROWS,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "coverage": COVERAGE[kind]}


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

    return BearerGate(mcp.http_app(), token)


if __name__ == "__main__":
    import uvicorn
    # This is a deployment candidate only. CI injects a fake backend instead.
    uvicorn.run(build_app(TrueNASReadOnly(settings(os.environ)),
                          os.environ["DIAGNOSTICS_BEARER_TOKEN"]),
                host="0.0.0.0", port=18000, access_log=False)
