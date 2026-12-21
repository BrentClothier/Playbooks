import json
import os
import re
import socket
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from fastmcp import FastMCP
from starlette.responses import JSONResponse

MCP_INSTRUCTIONS = """
This server manages the Clothier HomeLab. For HomeLab planning, architecture,
troubleshooting, migrations, or state-changing work, consult the HomeLab
knowledge base when intent, history, safety rules, or project context may
matter. Use homelab_kb_search and homelab_kb_read rather than relying on model
memory. Live APIs are authoritative for current runtime state; the knowledge
base is authoritative for intended architecture, conventions, and decisions.
Never infer or request secret values from the knowledge base.
"""

mcp = FastMCP(
    name="HomeLab MCP",
    instructions=MCP_INSTRUCTIONS,
)

HOMELAB_KB_BASE_URL = os.getenv(
    "HOMELAB_KB_BASE_URL",
    "https://raw.githubusercontent.com/BrentClothier/Playbooks/main/docs/homelab",
).rstrip("/")

HOMELAB_KB_DOCUMENTS: dict[str, str] = {
    "overview": "README.md",
    "architecture": "architecture.md",
    "inventory": "inventory.md",
    "inventory_yaml": "inventory.yaml",
    "automation": "automation.md",
    "storage_backups": "storage-backups.md",
    "operations": "operations.md",
    "truenas_migration": "truenas-migration.md",
    "model_access": "model-access.md",
    "humboldt": "projects/humboldt.md",
    "adr_control_plane": "decisions/0001-controlled-mcp-control-plane.md",
    "adr_portainer_redeploy": "decisions/0002-portainer-git-redeploy-safety.md",
    "adr_iac_state": "decisions/0003-isolate-project-iac-state.md",
    "adr_git_source_of_truth": "decisions/0004-git-source-of-truth.md",
}


# Proxmox
PVE_URL = os.environ["PVE_URL"].rstrip("/")
PVE_TOKEN_ID = os.environ["PVE_TOKEN_ID"]
PVE_TOKEN_SECRET = os.environ["PVE_TOKEN_SECRET"]
PVE_VERIFY_SSL = os.getenv("PVE_VERIFY_SSL", "true").lower() in {
    "1",
    "true",
    "yes",
    "on",
}

PVE_AUTH_HEADER = {
    "Authorization": f"PVEAPIToken={PVE_TOKEN_ID}={PVE_TOKEN_SECRET}",
}

# Semaphore (optional until configured in Portainer)
SEMAPHORE_URL = os.getenv("SEMAPHORE_URL", "").rstrip("/")
SEMAPHORE_API_TOKEN = os.getenv("SEMAPHORE_API_TOKEN", "")
SEMAPHORE_ALLOWED_TEMPLATES_RAW = os.getenv("SEMAPHORE_ALLOWED_TEMPLATES", "")
SEMAPHORE_VERIFY_SSL = os.getenv("SEMAPHORE_VERIFY_SSL", "true").lower() in {
    "1",
    "true",
    "yes",
    "on",
}

# Portainer (optional until configured in Portainer)
PORTAINER_URL = os.getenv("PORTAINER_URL", "").rstrip("/")
PORTAINER_API_TOKEN = os.getenv("PORTAINER_API_TOKEN", "")
PORTAINER_VERIFY_SSL = os.getenv("PORTAINER_VERIFY_SSL", "true").lower() in {
    "1",
    "true",
    "yes",
    "on",
}

# Humboldt public-records read-only query API
HUMBOLDT_API_URL = os.getenv(
    "HUMBOLDT_API_URL",
    "http://192.168.86.173:8780",
).rstrip("/")


async def humboldt_get(
    path: str,
    params: dict[str, Any] | None = None,
) -> Any:
    """
    Read from the narrow Humboldt public-records query API.

    The API exposes public-government data through fixed read-only endpoints;
    it does not accept SQL or state-changing requests.
    """
    async with httpx.AsyncClient(
        base_url=HUMBOLDT_API_URL,
        timeout=httpx.Timeout(30.0),
    ) as client:
        response = await client.get(path, params=params)
        response.raise_for_status()
        return response.json()


# UniFi Network local Integration API (optional until configured)
UNIFI_URL = os.getenv("UNIFI_URL", "").rstrip("/")
UNIFI_API_KEY = os.getenv("UNIFI_API_KEY", "")
UNIFI_VERIFY_SSL = os.getenv("UNIFI_VERIFY_SSL", "true").lower() in {
    "1",
    "true",
    "yes",
    "on",
}

# UniFi Protect sensor read-only Integration API (separate from Network).
# Credentials are runtime-only; use a dedicated least-privilege API key.
# An editor-managed Portainer stack may not be refreshed from Git Compose.
# Reuse the existing UniFi credentials unless separate Protect values are set.
UNIFI_PROTECT_URL = (os.getenv("UNIFI_PROTECT_URL") or UNIFI_URL).rstrip("/")
UNIFI_PROTECT_API_KEY = os.getenv("UNIFI_PROTECT_API_KEY") or UNIFI_API_KEY
UNIFI_PROTECT_VERIFY_SSL = os.getenv(
    "UNIFI_PROTECT_VERIFY_SSL", str(UNIFI_VERIFY_SSL)
).lower() in {"1", "true", "yes", "on"}

# UniFi CEF/syslog event collector
UNIFI_SYSLOG_ENABLED = os.getenv("UNIFI_SYSLOG_ENABLED", "true").lower() in {
    "1",
    "true",
    "yes",
    "on",
}
UNIFI_SYSLOG_LISTEN_PORT = 5514
UNIFI_EVENT_DB = os.getenv(
    "UNIFI_EVENT_DB",
    "/data/unifi_events.db",
)
UNIFI_EVENT_RETENTION_DAYS = max(
    1,
    int(os.getenv("UNIFI_EVENT_RETENTION_DAYS", "30")),
)

_unifi_syslog_state: dict[str, Any] = {
    "started": False,
    "listening": False,
    "error": None,
    "last_received_at": None,
    "last_source_ip": None,
}


def _homelab_kb_resolve(document: str) -> tuple[str, str]:
    """
    Resolve a public-safe KB document name or exact relative path.

    The allowlist prevents this read-only helper from becoming a generic HTTP
    fetcher or repository browser.
    """
    requested = str(document or "").strip()
    if requested in HOMELAB_KB_DOCUMENTS:
        return requested, HOMELAB_KB_DOCUMENTS[requested]

    for name, path in HOMELAB_KB_DOCUMENTS.items():
        if requested == path:
            return name, path

    raise ValueError(
        "Unknown HomeLab KB document. Call homelab_kb_index() for the "
        "allowlisted document names."
    )


async def _homelab_kb_fetch(document: str) -> tuple[str, str, str]:
    name, path = _homelab_kb_resolve(document)
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(15.0),
        follow_redirects=True,
    ) as client:
        response = await client.get(f"{HOMELAB_KB_BASE_URL}/{path}")
        response.raise_for_status()
        content = response.text

    if len(content) > 200_000:
        raise RuntimeError(
            f"HomeLab KB document {path!r} exceeded the 200 KB safety limit."
        )

    return name, path, content


@mcp.tool
async def homelab_kb_index() -> Any:
    """
    List the HomeLab knowledge-base documents available to this MCP.

    Models should consult this KB when a request depends on architecture intent,
    migration plans, safety rules, known exceptions, or historical decisions.
    Use the live Proxmox/Portainer/Semaphore/UniFi tools for current runtime
    state instead of treating the KB as monitoring data.
    """
    return {
        "source": "BrentClothier/Playbooks:docs/homelab",
        "runtime_state_authority": "live HomeLab APIs",
        "intent_and_history_authority": "HomeLab knowledge base",
        "documents": [
            {"name": name, "path": path}
            for name, path in HOMELAB_KB_DOCUMENTS.items()
        ],
    }


@mcp.tool
async def homelab_kb_read(document: str) -> Any:
    """
    Read one allowlisted HomeLab knowledge-base document.

    Use this after homelab_kb_search identifies a relevant document, or when a
    known topic such as operations, storage/backups, automation, or Humboldt
    architecture is directly relevant to the user's request.
    """
    name, path, content = await _homelab_kb_fetch(document)
    return {
        "name": name,
        "path": path,
        "content": content,
    }


@mcp.tool
async def homelab_kb_search(query: str, max_results: int = 8) -> Any:
    """
    Search the public-safe HomeLab knowledge base for task-relevant context.

    IMPORTANT: Prefer this tool before planning or executing HomeLab changes
    when the request may depend on design intent, migration state, known
    exceptions, prior incidents, storage/backup policy, or project history.
    Live APIs remain authoritative for what is running right now.
    """
    normalized = str(query or "").strip().lower()
    if not normalized:
        raise ValueError("query must not be empty")

    terms = [
        term for term in re.split(r"\s+", normalized)
        if len(term) >= 2
    ]
    if not terms:
        terms = [normalized]

    matches: list[dict[str, Any]] = []
    for name, path in HOMELAB_KB_DOCUMENTS.items():
        try:
            _, _, content = await _homelab_kb_fetch(name)
        except httpx.HTTPError:
            continue

        lines = content.splitlines()
        for index, line in enumerate(lines):
            lowered = line.lower()
            score = sum(lowered.count(term) for term in terms)
            if not score:
                continue

            start = max(0, index - 1)
            end = min(len(lines), index + 2)
            matches.append(
                {
                    "document": name,
                    "path": path,
                    "score": score,
                    "line": index + 1,
                    "snippet": "\n".join(lines[start:end]),
                }
            )

    safe_limit = max(1, min(int(max_results), 20))
    matches.sort(
        key=lambda item: (
            -int(item["score"]),
            str(item["path"]),
            int(item["line"]),
        )
    )
    return {
        "query": query,
        "results": matches[:safe_limit],
    }


async def pve_get(path: str, params: dict[str, Any] | None = None) -> Any:
    """Make an authenticated read-only request to the Proxmox VE API."""
    async with httpx.AsyncClient(
        base_url=f"{PVE_URL}/api2/json",
        headers=PVE_AUTH_HEADER,
        verify=PVE_VERIFY_SSL,
        timeout=httpx.Timeout(20.0),
    ) as client:
        response = await client.get(path, params=params)
        response.raise_for_status()
        payload = response.json()
        return payload.get("data", payload)


def semaphore_ready() -> bool:
    return bool(SEMAPHORE_URL and SEMAPHORE_API_TOKEN)


from semaphore_policy import parse as parse_semaphore_scope, authorize as authorize_semaphore
from semaphore_policy import verify_project as verify_semaphore_project, template_safe as semaphore_template_safe


def semaphore_allow_all_templates():
    return parse_semaphore_scope(SEMAPHORE_ALLOWED_TEMPLATES_RAW)[0]


def semaphore_allowed_template_pairs():
    return parse_semaphore_scope(SEMAPHORE_ALLOWED_TEMPLATES_RAW)[1]


def semaphore_scoped_projects():
    return parse_semaphore_scope(SEMAPHORE_ALLOWED_TEMPLATES_RAW)[2]


async def semaphore_get(path: str, params: dict[str, Any] | None = None) -> Any:
    """Make an authenticated read-only request to the Semaphore UI API."""
    if not semaphore_ready():
        raise RuntimeError(
            "Semaphore is not configured. Set SEMAPHORE_URL and "
            "SEMAPHORE_API_TOKEN in the HomeLab MCP container."
        )

    headers = {
        "Authorization": f"Bearer {SEMAPHORE_API_TOKEN}",
        "Accept": "application/json",
    }

    async with httpx.AsyncClient(
        base_url=f"{SEMAPHORE_URL}/api",
        headers=headers,
        verify=SEMAPHORE_VERIFY_SSL,
        timeout=httpx.Timeout(30.0),
    ) as client:
        response = await client.get(path, params=params)
        response.raise_for_status()
        if not response.content:
            return None
        return response.json()


async def semaphore_post(path: str, payload: dict[str, Any]) -> Any:
    """Make an authenticated, allowlisted write request to the Semaphore UI API."""
    if not semaphore_ready():
        raise RuntimeError(
            "Semaphore is not configured. Set SEMAPHORE_URL and "
            "SEMAPHORE_API_TOKEN in the HomeLab MCP container."
        )

    headers = {
        "Authorization": f"Bearer {SEMAPHORE_API_TOKEN}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }

    async with httpx.AsyncClient(
        base_url=f"{SEMAPHORE_URL}/api",
        headers=headers,
        verify=SEMAPHORE_VERIFY_SSL,
        timeout=httpx.Timeout(30.0),
    ) as client:
        response = await client.post(path, json=payload)
        response.raise_for_status()
        if not response.content:
            return None
        return response.json()


def portainer_ready() -> bool:
    return bool(PORTAINER_URL and PORTAINER_API_TOKEN)


PORTAINER_REDACTED_VALUE = "<redacted>"


def portainer_sensitive_key(key: str) -> bool:
    """
    Identify Portainer/Docker response fields that may contain credentials.
    """
    normalized = (
        str(key)
        .lower()
        .replace("-", "_")
        .replace(".", "_")
    )

    sensitive_terms = (
        "password",
        "passwd",
        "secret",
        "api_key",
        "apikey",
        "access_token",
        "refresh_token",
        "auth_token",
        "bearer_token",
        "client_secret",
        "private_key",
        "credential",
        "credentials",
        "authorization",
        "authentication",
    )

    return any(term in normalized for term in sensitive_terms)


def redact_portainer_env(env: Any) -> Any:
    """
    Preserve environment-variable names while removing every value.

    Handles:
      ["FOO=bar", "PASSWORD=secret"]

    and Portainer-style:
      [{"name": "FOO", "value": "bar"}]
    """
    if not isinstance(env, list):
        return PORTAINER_REDACTED_VALUE

    result = []

    for entry in env:
        if isinstance(entry, str):
            if "=" in entry:
                name = entry.split("=", 1)[0]
                result.append(
                    f"{name}={PORTAINER_REDACTED_VALUE}"
                )
            else:
                result.append(entry)

        elif isinstance(entry, dict):
            cleaned = {}

            for key, value in entry.items():
                if str(key).lower() == "value":
                    cleaned[key] = PORTAINER_REDACTED_VALUE
                else:
                    cleaned[key] = sanitize_portainer_payload(value)

            result.append(cleaned)

        else:
            result.append(
                sanitize_portainer_payload(entry)
            )

    return result


def sanitize_portainer_payload(value: Any) -> Any:
    """
    Recursively sanitize JSON returned by Portainer.

    Environment-variable VALUES are always removed, regardless of their
    variable name. Other fields with credential-like names are also redacted.
    """
    if isinstance(value, dict):
        result: dict[str, Any] = {}

        for key, item in value.items():
            key_lower = str(key).lower()

            if key_lower == "env":
                result[key] = redact_portainer_env(item)

            elif portainer_sensitive_key(str(key)):
                result[key] = PORTAINER_REDACTED_VALUE

            else:
                result[key] = sanitize_portainer_payload(item)

        return result

    if isinstance(value, list):
        return [
            sanitize_portainer_payload(item)
            for item in value
        ]

    return value


async def _portainer_get_private_json(
    path: str,
    params: dict[str, Any] | None = None,
) -> Any:
    """
    Fetch unsanitized Portainer JSON for internal safety checks only.

    IMPORTANT: Results from this helper can contain credentials. Never return
    them directly from an MCP tool. Public Portainer tools must continue to use
    portainer_get(), which sanitizes JSON before it leaves this process.
    """
    if not portainer_ready():
        raise RuntimeError(
            "Portainer is not configured. Set PORTAINER_URL and "
            "PORTAINER_API_TOKEN in the HomeLab MCP container."
        )

    headers = {
        "X-API-Key": PORTAINER_API_TOKEN,
        "Accept": "application/json",
    }

    async with httpx.AsyncClient(
        base_url=f"{PORTAINER_URL}/api",
        headers=headers,
        verify=PORTAINER_VERIFY_SSL,
        timeout=httpx.Timeout(30.0),
    ) as client:
        response = await client.get(path, params=params)
        response.raise_for_status()
        if not response.content:
            return None
        return response.json()


async def portainer_get(
    path: str,
    params: dict[str, Any] | None = None,
    *,
    raw: bool = False,
) -> Any:
    """
    Make an authenticated read-only request to the Portainer API.

    JSON responses are sanitized before leaving the MCP.
    Raw responses, such as Docker logs, are returned unchanged.
    """
    if raw:
        if not portainer_ready():
            raise RuntimeError(
                "Portainer is not configured. Set PORTAINER_URL and "
                "PORTAINER_API_TOKEN in the HomeLab MCP container."
            )

        headers = {
            "X-API-Key": PORTAINER_API_TOKEN,
            "Accept": "*/*",
        }

        async with httpx.AsyncClient(
            base_url=f"{PORTAINER_URL}/api",
            headers=headers,
            verify=PORTAINER_VERIFY_SSL,
            timeout=httpx.Timeout(30.0),
        ) as client:
            response = await client.get(path, params=params)
            response.raise_for_status()
            return response.content

    payload = await _portainer_get_private_json(path, params=params)
    return sanitize_portainer_payload(payload)


async def portainer_post(
    path: str,
    params: dict[str, Any] | None = None,
) -> Any:
    """
    Make an authenticated state-changing POST request through Portainer.

    Any JSON returned by Portainer is sanitized before leaving the MCP.
    """
    if not portainer_ready():
        raise RuntimeError(
            "Portainer is not configured. Set PORTAINER_URL and "
            "PORTAINER_API_TOKEN in the HomeLab MCP container."
        )

    headers = {
        "X-API-Key": PORTAINER_API_TOKEN,
        "Accept": "application/json",
    }

    async with httpx.AsyncClient(
        base_url=f"{PORTAINER_URL}/api",
        headers=headers,
        verify=PORTAINER_VERIFY_SSL,
        timeout=httpx.Timeout(60.0),
    ) as client:
        response = await client.post(
            path,
            params=params,
        )
        response.raise_for_status()

        if not response.content:
            return {
                "ok": True,
                "status_code": response.status_code,
            }

        try:
            payload = response.json()

            return sanitize_portainer_payload(payload)

        except ValueError:
            return {
                "ok": True,
                "status_code": response.status_code,
                "text": response.text,
            }


async def portainer_put(
    path: str,
    params: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
) -> Any:
    """
    Make an authenticated state-changing PUT request to Portainer.

    Any JSON returned by Portainer is sanitized before leaving the MCP.
    """
    if not portainer_ready():
        raise RuntimeError(
            "Portainer is not configured. Set PORTAINER_URL and "
            "PORTAINER_API_TOKEN in the HomeLab MCP container."
        )

    headers = {
        "X-API-Key": PORTAINER_API_TOKEN,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }

    async with httpx.AsyncClient(
        base_url=f"{PORTAINER_URL}/api",
        headers=headers,
        verify=PORTAINER_VERIFY_SSL,
        timeout=httpx.Timeout(120.0),
    ) as client:
        response = await client.put(
            path,
            params=params,
            json=payload or {},
        )
        response.raise_for_status()

        if not response.content:
            return {
                "ok": True,
                "status_code": response.status_code,
            }

        try:
            result = response.json()

            return sanitize_portainer_payload(result)

        except ValueError:
            return {
                "ok": True,
                "status_code": response.status_code,
                "text": response.text,
            }


async def portainer_delete(
    path: str,
    params: dict[str, Any] | None = None,
) -> Any:
    """
    Make an authenticated state-changing DELETE request to Portainer.

    This helper is intentionally not exposed directly as an MCP tool. Public
    destructive actions must wrap it with action-specific safety checks.
    Any JSON returned by Portainer is sanitized before leaving the MCP.
    """
    if not portainer_ready():
        raise RuntimeError(
            "Portainer is not configured. Set PORTAINER_URL and "
            "PORTAINER_API_TOKEN in the HomeLab MCP container."
        )

    headers = {
        "X-API-Key": PORTAINER_API_TOKEN,
        "Accept": "application/json",
    }

    async with httpx.AsyncClient(
        base_url=f"{PORTAINER_URL}/api",
        headers=headers,
        verify=PORTAINER_VERIFY_SSL,
        timeout=httpx.Timeout(120.0),
    ) as client:
        response = await client.delete(path, params=params)
        response.raise_for_status()

        if not response.content:
            return {
                "ok": True,
                "status_code": response.status_code,
            }

        try:
            result = response.json()
            return sanitize_portainer_payload(result)
        except ValueError:
            return {
                "ok": True,
                "status_code": response.status_code,
                "text": response.text,
            }


def unifi_ready() -> bool:
    return bool(UNIFI_URL and UNIFI_API_KEY)


def unifi_api_base_url() -> str:
    """
    Return the base URL for the official local UniFi Network Integration API.

    UNIFI_URL may be either the console root, such as https://192.168.1.1,
    or the full Network Integration base ending in /proxy/network/integration.
    """
    if UNIFI_URL.endswith("/proxy/network/integration"):
        return UNIFI_URL
    return f"{UNIFI_URL}/proxy/network/integration"


async def unifi_get(
    path: str,
    params: dict[str, Any] | None = None,
) -> Any:
    """Make an authenticated read-only request to the local UniFi Network API."""
    if not unifi_ready():
        raise RuntimeError(
            "UniFi is not configured. Set UNIFI_URL and UNIFI_API_KEY "
            "in the HomeLab MCP container."
        )

    headers = {
        "X-API-Key": UNIFI_API_KEY,
        "Accept": "application/json",
    }

    async with httpx.AsyncClient(
        base_url=unifi_api_base_url(),
        headers=headers,
        verify=UNIFI_VERIFY_SSL,
        timeout=httpx.Timeout(30.0),
    ) as client:
        response = await client.get(path, params=params)
        response.raise_for_status()
        if not response.content:
            return None
        return response.json()


def unifi_protect_ready() -> bool:
    return bool(UNIFI_PROTECT_URL and UNIFI_PROTECT_API_KEY)


def unifi_protect_api_base_url() -> str:
    """Use only the official Protect Integration API on the configured console."""
    root = UNIFI_PROTECT_URL
    if root.endswith("/proxy/protect/integration"):
        return root
    if root.endswith("/proxy/network/integration"):
        root = root[: -len("/proxy/network/integration")]
    return f"{root}/proxy/protect/integration"


async def unifi_protect_get(path: str) -> Any:
    """Read only a sensor endpoint, never an arbitrary Protect API path."""
    if not unifi_protect_ready():
        raise RuntimeError(
            "UniFi Protect is not configured. Set UNIFI_PROTECT_URL and "
            "UNIFI_PROTECT_API_KEY in the HomeLab MCP runtime environment."
        )
    if path != "/v1/sensors" and not re.fullmatch(
        r"/v1/sensors/[A-Za-z0-9_-]{1,64}", path
    ):
        raise ValueError("Only read-only Protect sensor endpoints are permitted.")
    async with httpx.AsyncClient(
        base_url=unifi_protect_api_base_url(),
        headers={
            "X-API-Key": UNIFI_PROTECT_API_KEY,
            "Accept": "application/json",
        },
        verify=UNIFI_PROTECT_VERIFY_SSL,
        timeout=httpx.Timeout(30.0),
    ) as client:
        response = await client.get(path)
        response.raise_for_status()
        return response.json()


def _unifi_protect_sensor_summary(sensor: dict[str, Any]) -> dict[str, Any]:
    """Allowlist status and environmental measurements, not full device configs."""
    allowed = (
        "id", "name", "modelKey", "state", "mountType",
        "isOpened", "openStatusChangedAt", "isMotionDetected",
        "motionDetectedAt", "leakDetectedAt", "externalLeakDetectedAt",
        "tamperingDetectedAt", "batteryStatus", "wirelessConnectionState",
        "stats",
    )
    return {key: sensor[key] for key in allowed if key in sensor}


def _unescape_cef_value(value: str) -> str:
    return (
        value.replace(r"\n", "\n")
        .replace(r"\r", "\r")
        .replace(r"\=", "=")
        .replace(r"\\", "\\")
    )


def _split_cef_fields(payload: str) -> tuple[list[str], str]:
    """
    Split the seven CEF header fields while respecting backslash-escaped pipes.
    """
    fields: list[str] = []
    current: list[str] = []
    escaped = False
    index = 0

    for index, char in enumerate(payload):
        if escaped:
            current.append(char)
            escaped = False
            continue
        if char == "\\":
            escaped = True
            current.append(char)
            continue
        if char == "|" and len(fields) < 7:
            fields.append("".join(current))
            current = []
            if len(fields) == 7:
                return fields, payload[index + 1 :]
            continue
        current.append(char)

    raise ValueError("CEF message did not contain the expected header fields.")


def parse_unifi_cef(raw_message: str) -> dict[str, Any]:
    """Parse a UniFi Common Event Format log message."""
    cef_index = raw_message.find("CEF:")
    if cef_index < 0:
        raise ValueError("Message does not contain a CEF payload.")

    cef = raw_message[cef_index + 4 :]
    fields, extension = _split_cef_fields(cef)

    (
        cef_version,
        device_vendor,
        device_product,
        device_version,
        event_class_id,
        event_name,
        severity,
    ) = fields

    key_matches = list(
        re.finditer(
            r"(?:^| )([A-Za-z][A-Za-z0-9_.:-]*)=",
            extension,
        )
    )
    ext: dict[str, str] = {}
    for idx, match in enumerate(key_matches):
        key = match.group(1)
        value_start = match.end()
        value_end = (
            key_matches[idx + 1].start()
            if idx + 1 < len(key_matches)
            else len(extension)
        )
        value = extension[value_start:value_end].strip()
        ext[key] = _unescape_cef_value(value)

    return {
        "cef_version": cef_version,
        "device_vendor": device_vendor,
        "device_product": device_product,
        "device_version": device_version,
        "event_class_id": event_class_id,
        "name": _unescape_cef_value(event_name),
        "severity": severity,
        "category": ext.get("UNIFIcategory"),
        "subcategory": ext.get("UNIFIsubCategory"),
        "message": ext.get("msg"),
        "fields": ext,
    }


def _unifi_db_connect() -> sqlite3.Connection:
    connection = sqlite3.connect(UNIFI_EVENT_DB, timeout=10)
    connection.row_factory = sqlite3.Row
    return connection


def init_unifi_event_db() -> None:
    os.makedirs(os.path.dirname(UNIFI_EVENT_DB) or ".", exist_ok=True)
    with _unifi_db_connect() as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS unifi_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                received_at TEXT NOT NULL,
                source_ip TEXT,
                event_class_id TEXT,
                name TEXT,
                severity TEXT,
                category TEXT,
                subcategory TEXT,
                message TEXT,
                fields_json TEXT NOT NULL,
                raw TEXT NOT NULL
            )
            """
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_unifi_events_received "
            "ON unifi_events(received_at)"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_unifi_events_category "
            "ON unifi_events(category, subcategory)"
        )
        cutoff = (
            datetime.now(timezone.utc)
            - timedelta(days=UNIFI_EVENT_RETENTION_DAYS)
        ).isoformat()
        db.execute(
            "DELETE FROM unifi_events WHERE received_at < ?",
            (cutoff,),
        )


def store_unifi_event(raw_message: str, source_ip: str | None) -> None:
    parsed = parse_unifi_cef(raw_message)
    received_at = datetime.now(timezone.utc).isoformat()

    with _unifi_db_connect() as db:
        db.execute(
            """
            INSERT INTO unifi_events (
                received_at,
                source_ip,
                event_class_id,
                name,
                severity,
                category,
                subcategory,
                message,
                fields_json,
                raw
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                received_at,
                source_ip,
                parsed["event_class_id"],
                parsed["name"],
                parsed["severity"],
                parsed["category"],
                parsed["subcategory"],
                parsed["message"],
                json.dumps(parsed["fields"], separators=(",", ":")),
                raw_message,
            ),
        )

    _unifi_syslog_state["last_received_at"] = received_at
    _unifi_syslog_state["last_source_ip"] = source_ip


def _unifi_syslog_udp_loop() -> None:
    try:
        init_unifi_event_db()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("0.0.0.0", UNIFI_SYSLOG_LISTEN_PORT))
            _unifi_syslog_state["listening"] = True
            _unifi_syslog_state["error"] = None

            while True:
                data, address = sock.recvfrom(65535)
                raw_message = data.decode("utf-8", errors="replace").strip()
                if not raw_message:
                    continue
                try:
                    store_unifi_event(raw_message, address[0])
                except Exception as exc:
                    _unifi_syslog_state["error"] = (
                        f"Last event parse/store error: {exc}"
                    )
    except Exception as exc:
        _unifi_syslog_state["listening"] = False
        _unifi_syslog_state["error"] = str(exc)


def start_unifi_syslog_receiver() -> None:
    if not UNIFI_SYSLOG_ENABLED or _unifi_syslog_state["started"]:
        return

    _unifi_syslog_state["started"] = True
    thread = threading.Thread(
        target=_unifi_syslog_udp_loop,
        name="unifi-syslog",
        daemon=True,
    )
    thread.start()


def query_unifi_events(
    *,
    hours: int = 24,
    limit: int = 100,
    category: str | None = None,
    subcategory: str | None = None,
    search: str | None = None,
) -> list[dict[str, Any]]:
    safe_hours = max(1, min(hours, 24 * 90))
    safe_limit = max(1, min(limit, 1000))
    since = (
        datetime.now(timezone.utc) - timedelta(hours=safe_hours)
    ).isoformat()

    clauses = ["received_at >= ?"]
    values: list[Any] = [since]

    if category:
        clauses.append("LOWER(category) = LOWER(?)")
        values.append(category)
    if subcategory:
        clauses.append("LOWER(subcategory) = LOWER(?)")
        values.append(subcategory)
    if search:
        clauses.append(
            "(name LIKE ? OR message LIKE ? OR fields_json LIKE ? OR raw LIKE ?)"
        )
        term = f"%{search}%"
        values.extend([term, term, term, term])

    values.append(safe_limit)
    sql = (
        "SELECT * FROM unifi_events WHERE "
        + " AND ".join(clauses)
        + " ORDER BY id DESC LIMIT ?"
    )

    with _unifi_db_connect() as db:
        rows = db.execute(sql, values).fetchall()

    results: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["fields"] = json.loads(item.pop("fields_json"))
        item.pop("raw", None)
        results.append(item)
    return results


def unifi_event_count() -> int:
    if not os.path.exists(UNIFI_EVENT_DB):
        return 0
    try:
        with _unifi_db_connect() as db:
            row = db.execute(
                "SELECT COUNT(*) AS count FROM unifi_events"
            ).fetchone()
        return int(row["count"]) if row else 0
    except Exception:
        return 0


def unifi_latest_event_metadata() -> dict[str, str | None]:
    """
    Return the most recent persisted UniFi event timestamp and source.

    This reads SQLite instead of process memory so the values survive MCP
    container restarts and redeploys.
    """
    empty = {
        "last_received_at": None,
        "last_source_ip": None,
    }

    if not os.path.exists(UNIFI_EVENT_DB):
        return empty

    try:
        with _unifi_db_connect() as db:
            row = db.execute(
                """
                SELECT received_at, source_ip
                FROM unifi_events
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()

        if not row:
            return empty

        return {
            "last_received_at": row["received_at"],
            "last_source_ip": row["source_ip"],
        }
    except Exception:
        return empty


def decode_docker_logs(data: bytes) -> str:
    """
    Decode Docker log output.

    Docker may return raw text for TTY containers or multiplexed frames for
    non-TTY containers. This strips the 8-byte multiplex headers when present.
    """
    if not data:
        return ""

    chunks: list[bytes] = []
    offset = 0

    while offset + 8 <= len(data):
        stream_type = data[offset]
        if (
            stream_type not in {0, 1, 2}
            or data[offset + 1 : offset + 4] != b"\x00\x00\x00"
        ):
            break

        size = int.from_bytes(data[offset + 4 : offset + 8], "big")
        start = offset + 8
        end = start + size
        if end > len(data):
            break

        chunks.append(data[start:end])
        offset = end

    if chunks and offset == len(data):
        return b"".join(chunks).decode("utf-8", errors="replace")

    return data.decode("utf-8", errors="replace")


LOG_REDACTED_VALUE = "<redacted>"

_LOG_SECRET_ASSIGNMENT_RE = re.compile(
    r"""(?ix)
    (?P<prefix>
        ["']?
        (?:password|passwd|pwd|secret|client_secret|api_key|apikey|
           access_token|refresh_token|auth_token|bearer_token|
           private_key|credential|credentials|authorization|authentication)
        ["']?
        \s*(?:=|:)\s*
    )
    (?P<quote>["']?)
    (?P<value>[^\s,"';]+|[^\r\n]*?)
    (?P=quote)
    (?=\s|[,;}\]]|$)
    """
)

_LOG_AUTH_HEADER_RE = re.compile(
    r"""(?im)
    (?P<prefix>authorization\s*:\s*)
    (?:(?:bearer|basic)\s+)?[^\s,;]+
    """
)

_LOG_CREDENTIAL_URL_RE = re.compile(
    r"""(?i)
    (?P<scheme>[a-z][a-z0-9+.-]*://)
    (?P<user>[^\s:/@]+):
    (?P<password>[^\s/@]+)@
    """
)

_LOG_TOKEN_PREFIX_RE = re.compile(
    r"""(?x)
    \b(
        sk-[A-Za-z0-9_-]{20,}|
        github_pat_[A-Za-z0-9_]{20,}|
        gh[pousr]_[A-Za-z0-9]{20,}|
        ptr_[A-Za-z0-9_-]{20,}
    )\b
    """
)

_LOG_PRIVATE_KEY_RE = re.compile(
    r"""(?is)
    -----BEGIN(?: [A-Z0-9]+)? PRIVATE KEY-----
    .*?
    -----END(?: [A-Z0-9]+)? PRIVATE KEY-----
    """
)


def redact_log_secrets(text: str) -> str:
    """
    Redact common credentials from container logs before returning them.

    The scrubber intentionally targets recognizable secret-bearing syntax
    rather than arbitrary high-entropy strings, preserving useful diagnostics.
    """
    if not text:
        return text

    redacted = _LOG_PRIVATE_KEY_RE.sub(
        f"-----BEGIN PRIVATE KEY-----\n{LOG_REDACTED_VALUE}\n"
        "-----END PRIVATE KEY-----",
        text,
    )

    redacted = _LOG_AUTH_HEADER_RE.sub(
        lambda match: f"{match.group('prefix')}{LOG_REDACTED_VALUE}",
        redacted,
    )

    redacted = _LOG_CREDENTIAL_URL_RE.sub(
        lambda match: (
            f"{match.group('scheme')}{match.group('user')}:"
            f"{LOG_REDACTED_VALUE}@"
        ),
        redacted,
    )

    redacted = _LOG_SECRET_ASSIGNMENT_RE.sub(
        lambda match: (
            f"{match.group('prefix')}"
            f"{match.group('quote')}{LOG_REDACTED_VALUE}"
            f"{match.group('quote')}"
        ),
        redacted,
    )

    redacted = _LOG_TOKEN_PREFIX_RE.sub(LOG_REDACTED_VALUE, redacted)

    return redacted


@mcp.custom_route("/health", methods=["GET"])
async def health_check(request):
    latest_event = unifi_latest_event_metadata()
    return JSONResponse(
        {
            "status": "healthy",
            "service": "homelab-mcp",
            "mode": (
                "controlled-write"
                if (
                    semaphore_allow_all_templates()
                    or semaphore_allowed_template_pairs()
                or semaphore_scoped_projects()
                )
                else "read-only"
            ),
            "semaphore_configured": semaphore_ready(),
            "semaphore_allow_all_templates": semaphore_allow_all_templates(),
            "semaphore_allowed_template_count": (
                None
                if semaphore_allow_all_templates() or semaphore_scoped_projects()
                else len(semaphore_allowed_template_pairs())
            ),
            "portainer_configured": portainer_ready(),
            "unifi_configured": unifi_ready(),
            "unifi_syslog_enabled": UNIFI_SYSLOG_ENABLED,
            "unifi_syslog_listening": _unifi_syslog_state["listening"],
            "unifi_syslog_error": _unifi_syslog_state["error"],
            "unifi_syslog_last_received_at": latest_event["last_received_at"],
            "unifi_syslog_last_source_ip": latest_event["last_source_ip"],
            "unifi_event_count": unifi_event_count(),
        }
    )


@mcp.tool
async def homelab_mcp_info() -> dict[str, Any]:
    """Return basic information about the HomeLab MCP service."""
    latest_event = unifi_latest_event_metadata()
    integrations = ["proxmox"]
    if semaphore_ready():
        integrations.append("semaphore")
    if portainer_ready():
        integrations.append("portainer")
    if unifi_ready():
        integrations.append("unifi")
    if unifi_protect_ready():
        integrations.append("unifi-protect-sensors")
    if HUMBOLDT_API_URL:
        integrations.append("humboldt-public-records")

    return {
        "name": "HomeLab MCP",
        "mode": (
            "controlled-write"
            if (
                semaphore_allow_all_templates()
                or semaphore_allowed_template_pairs()
                or semaphore_scoped_projects()
            )
            else "read-only"
        ),
        "integrations": integrations,
        "proxmox_base_url": PVE_URL,
        "proxmox_ssl_verification": PVE_VERIFY_SSL,
        "semaphore_configured": semaphore_ready(),
        "semaphore_base_url": SEMAPHORE_URL if SEMAPHORE_URL else None,
        "semaphore_ssl_verification": SEMAPHORE_VERIFY_SSL,
        "semaphore_allow_all_templates": semaphore_allow_all_templates(),
        "semaphore_allowed_template_count": (
            None
            if semaphore_allow_all_templates() or semaphore_scoped_projects()
            else len(semaphore_allowed_template_pairs())
        ),
        "portainer_configured": portainer_ready(),
        "portainer_base_url": PORTAINER_URL if PORTAINER_URL else None,
        "portainer_ssl_verification": PORTAINER_VERIFY_SSL,
        "unifi_configured": unifi_ready(),
        "unifi_protect_sensors_configured": unifi_protect_ready(),
        "unifi_base_url": unifi_api_base_url() if UNIFI_URL else None,
        "unifi_ssl_verification": UNIFI_VERIFY_SSL,
        "unifi_syslog_enabled": UNIFI_SYSLOG_ENABLED,
        "unifi_syslog_listening": _unifi_syslog_state["listening"],
        "unifi_syslog_last_received_at": latest_event["last_received_at"],
        "unifi_syslog_last_source_ip": latest_event["last_source_ip"],
        "unifi_event_retention_days": UNIFI_EVENT_RETENTION_DAYS,
        "unifi_event_count": unifi_event_count(),
        "humboldt_api_url": HUMBOLDT_API_URL,
    }


# -------------------------
# Humboldt public-records read-only tools
# -------------------------

@mcp.tool
async def humboldt_data_status() -> Any:
    """
    Return health and row counts for the Humboldt public-records data platform.

    This is a read-only status endpoint over ingested public government data.
    """
    return await humboldt_get("/health")


@mcp.tool
async def humboldt_meetings(
    days_back: int = 90,
    limit: int = 50,
) -> Any:
    """
    Return recent Humboldt County public meetings ingested from Legistar.

    Use this for factual meeting/agenda research. Live source documents remain
    authoritative if a record is legally or operationally consequential.
    """
    safe_days = max(1, min(days_back, 3650))
    safe_limit = max(1, min(limit, 200))
    return await humboldt_get(
        "/v1/meetings",
        params={"days_back": safe_days, "limit": safe_limit},
    )


@mcp.tool
async def humboldt_search_agenda(
    query: str,
    limit: int = 25,
) -> Any:
    """
    Search ingested Humboldt County agenda/minutes text.

    This is factual public-record retrieval only. Results include source links
    where Legistar supplied them so important claims can be verified upstream.
    """
    safe_query = str(query or "").strip()
    if len(safe_query) < 2:
        raise ValueError("query must contain at least 2 characters")
    safe_limit = max(1, min(limit, 100))
    return await humboldt_get(
        "/v1/agenda/search",
        params={"q": safe_query, "limit": safe_limit},
    )


@mcp.tool
async def humboldt_zoning(
    parcel: str | None = None,
    zone: str | None = None,
    limit: int = 50,
) -> Any:
    """
    Query ingested Humboldt County residential zoning polygons by parcel/zone.

    County GIS data is planning/reference data and should be verified against
    authoritative legal records before property-specific decisions.
    """
    params: dict[str, Any] = {
        "limit": max(1, min(limit, 200)),
    }
    if parcel:
        params["parcel"] = parcel
    if zone:
        params["zone"] = zone
    return await humboldt_get("/v1/zoning", params=params)


@mcp.tool
async def humboldt_ingest_runs(limit: int = 20) -> Any:
    """Return recent Humboldt public-record ingestion run status."""
    return await humboldt_get(
        "/v1/ingest-runs",
        params={"limit": max(1, min(limit, 100))},
    )


# -------------------------
# Proxmox read-only tools
# -------------------------

@mcp.tool
async def proxmox_version() -> Any:
    """Return the Proxmox VE API/version information."""
    return await pve_get("/version")


@mcp.tool
async def proxmox_cluster_resources(resource_type: str | None = None) -> Any:
    """
    List Proxmox cluster resources.

    Use this for an overview of nodes, virtual machines, LXC containers,
    storage, and current state. resource_type can be vm, storage, node,
    or sdn; leave it blank for all resource types.
    """
    params = {"type": resource_type} if resource_type else None
    return await pve_get("/cluster/resources", params=params)


@mcp.tool
async def proxmox_nodes() -> Any:
    """List Proxmox nodes and their high-level status."""
    return await pve_get("/nodes")


@mcp.tool
async def proxmox_node_status(node: str) -> Any:
    """Return detailed CPU, memory, uptime, load, kernel, and status data for a node."""
    return await pve_get(f"/nodes/{node}/status")


@mcp.tool
async def proxmox_qemu_vms(node: str) -> Any:
    """List QEMU virtual machines on a Proxmox node."""
    return await pve_get(f"/nodes/{node}/qemu")


@mcp.tool
async def proxmox_lxc_containers(node: str) -> Any:
    """List LXC containers on a Proxmox node."""
    return await pve_get(f"/nodes/{node}/lxc")


@mcp.tool
async def proxmox_storage(node: str) -> Any:
    """List storage visible to a Proxmox node, including usage information."""
    return await pve_get(f"/nodes/{node}/storage")


@mcp.tool
async def proxmox_backup_jobs() -> Any:
    """List configured Proxmox cluster backup jobs."""
    return await pve_get("/cluster/backup")


@mcp.tool
async def proxmox_recent_tasks(node: str, limit: int = 25) -> Any:
    """
    Return recent administrative tasks for a Proxmox node.

    Useful for troubleshooting backups, migrations, VM operations, and
    other recent Proxmox activity.
    """
    safe_limit = max(1, min(limit, 100))
    return await pve_get(f"/nodes/{node}/tasks", params={"limit": safe_limit})


# -------------------------
# Pre-TrueNAS Proxmox disk and cluster diagnostics (read-only)
# -------------------------

@mcp.tool
async def proxmox_cluster_quorum() -> Any:
    """Inspect Proxmox cluster membership and quorum before retiring nodes.

    API status is a snapshot, not authorization to remove a node.
    """
    raw = await pve_get("/cluster/status")
    if not isinstance(raw, list):
        raise ValueError("Unexpected Proxmox cluster status response")
    allowed = {"type", "name", "nodeid", "online", "quorate", "ip", "local"}
    return {
        "members": [
            {k: entry[k] for k in allowed if k in entry}
            for entry in raw[:100]
            if isinstance(entry, dict)
        ],
        "truncated": len(raw) > 100,
    }


def _pve_safe_zfs_children(children: Any, depth: int = 0) -> list[dict[str, Any]]:
    """Bound pool/vdev trees and return only operational ZFS status fields."""
    if not isinstance(children, list) or depth >= 6:
        return []
    allowed = {"name", "state", "read", "write", "cksum", "msg"}
    result = []
    for entry in children[:64]:
        if not isinstance(entry, dict):
            continue
        data = {k: entry[k] for k in allowed if k in entry}
        if "children" in entry:
            data["children"] = _pve_safe_zfs_children(entry["children"], depth + 1)
        result.append(data)
    return result


@mcp.tool
async def proxmox_zfs_pool_detail(node: str, pool: str) -> Any:
    """Read pool/vdev state, error counters and last scrub/scan description.

    This is Proxmox's read-only ZFS details API, not a recursive dataset
    listing, snapshot inventory, backup or guarantee of disk health.
    """
    safe_node = _pve_safe_node(node)
    safe_pool = _pve_safe_storage(pool)
    raw = await pve_get(f"/nodes/{safe_node}/disks/zfs/{safe_pool}")
    if not isinstance(raw, dict):
        raise ValueError("Unexpected Proxmox ZFS pool details")
    allowed = {"name", "state", "status", "action", "scan", "errors"}
    return {
        "node": safe_node,
        "pool": safe_pool,
        "detail": {
            **{k: raw[k] for k in allowed if k in raw},
            "children": _pve_safe_zfs_children(raw.get("children")),
        },
    }


@mcp.tool
async def proxmox_physical_disks(node: str, limit: int = 100) -> Any:
    """List physical disks and selected identity/health/usage metadata.

    Useful to distinguish data disks from the OS boot disk before disassembly.
    Disk identity alone cannot prove membership in a ZFS pool: cross-check vdevs.
    """
    safe_node = _pve_safe_node(node)
    safe_limit = max(1, min(int(limit), 100))
    raw = await pve_get(f"/nodes/{safe_node}/disks/list")
    if not isinstance(raw, list):
        raise ValueError("Unexpected Proxmox disk inventory")
    allowed = {
        "devpath", "model", "serial", "size", "type", "health", "wearout",
        "used", "gpt", "rpm", "vendor",
    }
    return {
        "node": safe_node,
        "disks": [
            {k: entry[k] for k in allowed if k in entry}
            for entry in raw[:safe_limit] if isinstance(entry, dict)
        ],
        "total_returned_by_api": len(raw),
        "truncated": len(raw) > safe_limit,
    }


@mcp.tool
async def proxmox_disk_smart_health(node: str, disk: str) -> Any:
    """Read SMART health status for one local /dev disk.

    This uses healthonly=1; it cannot substitute for complete SMART history
    or a verified independent backup.
    """
    safe_node = _pve_safe_node(node)
    if not isinstance(disk, str) or not re.fullmatch(
        r"/dev/(?:sd[a-z]{1,3}|nvme[0-9]{1,3}n[0-9]{1,3})", disk
    ):
        raise ValueError("Disk must be a local /dev/sdX or /dev/nvmeXnY device")
    raw = await pve_get(
        f"/nodes/{safe_node}/disks/smart",
        {"disk": disk, "healthonly": 1},
    )
    if not isinstance(raw, dict):
        raise ValueError("Unexpected Proxmox SMART response")
    allowed = {"health", "status", "passed", "model", "type"}
    return {
        "node": safe_node,
        "disk": disk,
        "health": {k: raw[k] for k in allowed if k in raw},
    }


# -------------------------
# Read-only Proxmox migration and recovery diagnostics
# -------------------------

def _pve_safe_node(node: str) -> str:
    """Limit caller-controlled path segments to safe Proxmox node names."""
    candidate = str(node or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}", candidate):
        raise ValueError("Invalid Proxmox node name")
    return candidate


def _pve_safe_vmid(vmid: int) -> int:
    candidate = int(vmid)
    if candidate < 100 or candidate > 999_999_999:
        raise ValueError("Invalid Proxmox VM/LXC ID")
    return candidate


def _pve_safe_storage(storage: str) -> str:
    candidate = str(storage or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", candidate):
        raise ValueError("Invalid Proxmox storage ID")
    return candidate


def _pve_safe_upid(node: str, upid: str) -> str:
    """Task IDs are opaque; require matching node and safe hex-like UPID syntax."""
    candidate = str(upid or "")
    if len(candidate) > 260 or not re.fullmatch(
        r"UPID:[A-Za-z0-9._-]+:(?:[A-Fa-f0-9]+:){3}[^:\s/]{1,64}:[^:\s/]{0,64}:[^:\s/]{1,128}:",
        candidate,
    ):
        raise ValueError("Invalid Proxmox task UPID")
    if candidate.split(":", 2)[1] != node:
        raise ValueError("Task UPID node does not match selected node")
    return candidate


def _pve_safe_guest_config(raw: Any) -> dict[str, Any]:
    """Return selected infrastructure metadata, not cloud-init credentials."""
    if not isinstance(raw, dict):
        raise ValueError("Unexpected Proxmox guest configuration")
    allow = {
        "arch", "bios", "boot", "bootdisk", "cores", "cpu", "description",
        "features", "hostname", "machine", "memory", "name", "nameserver",
        "onboot", "ostype", "protection", "rootfs", "scsihw", "sockets",
        "startup", "swap", "tags", "template", "unprivileged", "vmgenid",
    }
    result: dict[str, Any] = {}
    for key, value in raw.items():
        if key in allow or re.fullmatch(
            r"(?:ide|sata|scsi|virtio|net|mp|unused|efidisk|tpmstate)\d{1,2}",
            key,
        ):
            # Avoid returning description: it is user-defined and may contain secrets.
            if key != "description":
                result[key] = value
    return result


@mcp.tool
async def proxmox_guest_config(node: str, vmid: int, guest_type: str = "qemu") -> Any:
    """
    Read the disk/network/boot configuration of a Proxmox VM or LXC.
    guest_type is 'qemu' or 'lxc'. Cloud-init secrets, SSH keys,
    passwords and arbitrary user-defined descriptions are excluded.
    This is configuration metadata, not a verified working backup.
    """
    safe_node = _pve_safe_node(node)
    safe_id = _pve_safe_vmid(vmid)
    if guest_type not in {"qemu", "lxc"}:
        raise ValueError("guest_type must be 'qemu' or 'lxc'")
    raw = await pve_get(f"/nodes/{safe_node}/{guest_type}/{safe_id}/config")
    return {
        "node": safe_node,
        "vmid": safe_id,
        "guest_type": guest_type,
        "config": _pve_safe_guest_config(raw),
    }


@mcp.tool
async def proxmox_migration_status(
    node: str, vmid: int | None = None, limit: int = 50,
) -> Any:
    """
    List recent Proxmox migration tasks and their observed status.
    This does not imply that guests, disks, or applications have been
    successfully migrated; verify destination storage and service health.
    """
    safe_node = _pve_safe_node(node)
    safe_limit = max(1, min(int(limit), 100))
    tasks = await pve_get(
        f"/nodes/{safe_node}/tasks", {"limit": safe_limit},
    )
    if not isinstance(tasks, list):
        raise ValueError("Unexpected Proxmox task response")
    selected = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        task_type = str(task.get("type", "")).lower()
        if task_type not in {"qmigrate", "vzmigrate", "qmremote"}:
            continue
        if vmid is not None and str(task.get("id", "")) != str(_pve_safe_vmid(vmid)):
            continue
        selected.append({
            key: task[key] for key in (
                "type", "id", "status", "exitstatus", "starttime", "endtime", "upid"
            ) if key in task
        })
    return {"node": safe_node, "migrations": selected, "scanned": len(tasks)}


@mcp.tool
async def proxmox_backup_status(node: str, limit: int = 30) -> Any:
    """
    Return configured backup jobs plus recent vzdump task outcomes on a node.
    Task success alone does not prove backup content, off-host protection,
    or restore success. This does not query PBS datastore snapshots.
    """
    safe_node = _pve_safe_node(node)
    safe_limit = max(1, min(int(limit), 100))
    jobs = await pve_get("/cluster/backup")
    tasks = await pve_get(
        f"/nodes/{safe_node}/tasks",
        {"limit": safe_limit, "typefilter": "vzdump"},
    )
    if not isinstance(tasks, list):
        raise ValueError("Unexpected Proxmox backup task response")
    sanitized = [
        {key: task[key] for key in (
            "type", "id", "status", "exitstatus", "starttime", "endtime", "upid"
        ) if key in task}
        for task in tasks if isinstance(task, dict) and task.get("type") == "vzdump"
    ]
    safe_jobs = [
        {k: job[k] for k in (
            "id", "enabled", "schedule", "storage", "mode", "exclude",
            "all", "vmid", "next-run", "prune-backups"
        ) if k in job}
        for job in (jobs if isinstance(jobs, list) else [])
        if isinstance(job, dict)
    ]
    return {"node": safe_node, "jobs": safe_jobs, "recent_backup_tasks": sanitized}


@mcp.tool
async def proxmox_task_log(node: str, upid: str, limit: int = 100) -> Any:
    """
    Read bounded, redacted Proxmox task log lines. Useful for migration
    errors and backup warnings. Never return raw unbounded log output.
    """
    safe_node = _pve_safe_node(node)
    safe_upid = _pve_safe_upid(safe_node, upid)
    safe_limit = max(1, min(int(limit), 200))
    from urllib.parse import quote
    raw = await pve_get(
        f"/nodes/{safe_node}/tasks/{quote(safe_upid, safe='')}/log",
        {"start": 0, "limit": safe_limit},
    )
    if not isinstance(raw, list):
        raise ValueError("Unexpected Proxmox task log response")
    lines = []
    for line in raw[:safe_limit]:
        if isinstance(line, dict):
            lines.append({
                "n": line.get("n"),
                "t": redact_log_secrets(str(line.get("t", "")))[:2048],
            })
    return {"node": safe_node, "upid": safe_upid, "lines": lines}


@mcp.tool
async def proxmox_zfs_pools(node: str) -> Any:
    """
    List ZFS pool summaries exposed by the Proxmox disk API.
    This is not zpool status -v, and it does not include per-disk scrub errors.
    """
    safe_node = _pve_safe_node(node)
    return {"node": safe_node, "pools": await pve_get(f"/nodes/{safe_node}/disks/zfs")}


@mcp.tool
async def proxmox_storage_content(
    node: str, storage: str, content: str | None = None, limit: int = 100,
) -> Any:
    """
    List selected Proxmox storage content volumes with bounded results.
    This is not a recursive native ZFS filesystem property/snapshot inventory;
    Proxmox may expose only VM/LXC volumes for a ZFS storage ID.
    """
    safe_node = _pve_safe_node(node)
    safe_storage = _pve_safe_storage(storage)
    safe_limit = max(1, min(int(limit), 200))
    if content is not None and content not in {"images", "rootdir", "backup", "iso"}:
        raise ValueError("Unsupported storage content filter")
    params = {"content": content} if content else None
    raw = await pve_get(f"/nodes/{safe_node}/storage/{safe_storage}/content", params)
    if not isinstance(raw, list):
        raise ValueError("Unexpected Proxmox storage content response")
    allowed_fields = {
        "volid", "format", "size", "used", "content", "vmid", "ctime",
        "subtype", "notes", "protected",
    }
    return {
        "node": safe_node,
        "storage": safe_storage,
        "total_returned_by_api": len(raw),
        "volumes": [
            {k: v for k, v in entry.items() if k in allowed_fields}
            for entry in raw[:safe_limit] if isinstance(entry, dict)
        ],
        "truncated": len(raw) > safe_limit,
    }


# -------------------------
# Semaphore read-only tools
# -------------------------

@mcp.tool
async def semaphore_projects() -> Any:
    """List Semaphore projects visible to the configured API token."""
    return await semaphore_get("/projects")


@mcp.tool
async def semaphore_project(project_id: int) -> Any:
    """Return details for one Semaphore project."""
    return await semaphore_get(f"/project/{project_id}/")


@mcp.tool
async def semaphore_templates(
    project_id: int,
    sort: str = "name",
    order: str = "asc",
) -> Any:
    """
    List task templates for a Semaphore project.

    sort may be name, playbook, ssh_key, inventory, environment, or repository.
    order may be asc or desc.
    """
    allowed_sort = {
        "name",
        "playbook",
        "ssh_key",
        "inventory",
        "environment",
        "repository",
    }
    if sort not in allowed_sort:
        raise ValueError(f"Invalid sort value: {sort}")
    if order not in {"asc", "desc"}:
        raise ValueError("order must be 'asc' or 'desc'")

    return await semaphore_get(
        f"/project/{project_id}/templates",
        params={"sort": sort, "order": order},
    )


@mcp.tool
async def semaphore_template(project_id: int, template_id: int) -> Any:
    """Return one Semaphore task template."""
    return await semaphore_get(
        f"/project/{project_id}/templates/{template_id}"
    )


@mcp.tool
async def semaphore_recent_tasks(project_id: int, limit: int = 25) -> Any:
    """
    Return recent Semaphore tasks for a project.

    Semaphore provides up to the last 200 tasks; this tool returns the newest
    requested subset, capped at 100 items.
    """
    safe_limit = max(1, min(limit, 100))
    tasks = await semaphore_get(f"/project/{project_id}/tasks/last")
    if isinstance(tasks, list):
        if any(not isinstance(t, dict) or type(t.get("id")) is not int
               or t["id"] <= 0 for t in tasks):
            raise RuntimeError("Unexpected Semaphore task inventory.")
        if len({t["id"] for t in tasks}) != len(tasks):
            raise RuntimeError("Duplicate Semaphore task IDs.")
        return sorted(tasks, key=lambda t: t["id"], reverse=True)[:safe_limit]
    raise RuntimeError("Unexpected Semaphore task inventory.")


@mcp.tool
async def semaphore_task(project_id: int, task_id: int) -> Any:
    """Return status and details for a single Semaphore task."""
    return await semaphore_get(f"/project/{project_id}/tasks/{task_id}")


@mcp.tool
async def semaphore_task_output(
    project_id: int,
    task_id: int,
    max_entries: int = 200,
) -> Any:
    """
    Return recent structured output entries for a Semaphore task.

    Output can contain operational details from playbooks, so use this when
    troubleshooting a specific task.
    """
    safe_limit = max(1, min(max_entries, 1000))
    output = await semaphore_get(
        f"/project/{project_id}/tasks/{task_id}/output"
    )
    if isinstance(output, list):
        return output[-safe_limit:]
    return output


@mcp.tool
async def semaphore_setup_humboldt_automation() -> Any:
    """
    One-time, narrowly scoped setup for the Humboldt public-records project.

    This creates the dedicated Semaphore project if needed and ensures four
    scoped Humboldt templates exist in project 1:
      - Humboldt OpenTofu Plan
      - Humboldt OpenTofu Apply
      - Humboldt Data Bootstrap
      - Humboldt Public Data Sync

    It intentionally does not expose generic project/template administration.
    """
    projects = await semaphore_get("/projects")
    if not isinstance(projects, list) or not any(isinstance(p, dict) and p.get("id") == 1 and p.get("name") == "Clothier HomeLab" for p in projects):
        raise RuntimeError("Legacy Humboldt bootstrap requires the original Clothier HomeLab project; not valid on the fresh native instance.")

    project_name = "Humboldt Government Intelligence"
    humboldt_project = next(
        (item for item in projects if item.get("name") == project_name),
        None,
    )

    if humboldt_project is None:
        humboldt_project = await semaphore_post(
            "/projects",
            {
                "name": project_name,
                "alert": True,
                "max_parallel_tasks": 2,
                "type": "",
                "demo": False,
            },
        )

    home_project_id = 1
    existing = await semaphore_get(
        f"/project/{home_project_id}/templates",
        params={"sort": "name", "order": "asc"},
    )
    if not isinstance(existing, list):
        raise RuntimeError("Semaphore template list was not returned as a list.")

    desired = [
        {
            "name": "Humboldt OpenTofu Plan",
            "payload": {
                "project_id": home_project_id,
                "inventory_id": 2,
                "repository_id": 1,
                "environment_id": 2,
                "environment_ids": [2],
                "name": "Humboldt OpenTofu Plan",
                "playbook": "opentofu/humboldt",
                "arguments": "[]",
                "app": "tofu",
                "git_branch": "main",
                "task_params": {"allow_override_inventory": False},
            },
        },
        {
            "name": "Humboldt OpenTofu Apply",
            "payload": {
                "project_id": home_project_id,
                "inventory_id": 4,
                "repository_id": 1,
                "environment_id": 2,
                "environment_ids": [2],
                "name": "Humboldt OpenTofu Apply",
                "playbook": "opentofu/humboldt",
                "arguments": "[]",
                "app": "tofu",
                "git_branch": "main",
                "task_params": {"auto_approve": True},
            },
        },
        {
            "name": "Humboldt Data Bootstrap",
            "payload": {
                "project_id": home_project_id,
                "inventory_id": 3,
                "repository_id": 1,
                "environment_id": 2,
                "environment_ids": [2],
                "name": "Humboldt Data Bootstrap",
                "playbook": "ansible/humboldt/bootstrap_humboldt_data.yml",
                "arguments": "[]",
                "app": "ansible",
                "git_branch": "main",
            },
        },
        {
            "name": "Humboldt Public Data Sync",
            "payload": {
                "project_id": home_project_id,
                "inventory_id": 3,
                "repository_id": 1,
                "environment_id": 2,
                "environment_ids": [2],
                "name": "Humboldt Public Data Sync",
                "playbook": "ansible/humboldt/run_etl.yml",
                "arguments": "[]",
                "app": "ansible",
                "git_branch": "main",
            },
        },
    ]

    created = []
    present = []
    for item in desired:
        found = next(
            (
                template
                for template in existing
                if template.get("name") == item["name"]
            ),
            None,
        )
        if found:
            present.append(
                {
                    "id": found.get("id"),
                    "name": found.get("name"),
                }
            )
            continue

        made = await semaphore_post(
            f"/project/{home_project_id}/templates",
            item["payload"],
        )
        created.append(made)

    return {
        "humboldt_project": humboldt_project,
        "iac_project_id": home_project_id,
        "created_templates": created,
        "existing_templates": present,
    }


@mcp.tool
async def semaphore_allowed_templates() -> Any:
    """List executable templates under exact pairs or native project:* scopes."""
    all_allowed, pairs, scoped = parse_semaphore_scope(SEMAPHORE_ALLOWED_TEMPLATES_RAW)
    results = {}
    projects = set(scoped)
    if all_allowed:
        rows = await semaphore_get("/projects")
        projects.update(p["id"] for p in (rows or []) if isinstance(p, dict) and type(p.get("id")) is int)
    for pid in sorted(projects):
        if pid in scoped:
            await verify_semaphore_project(semaphore_get, pid, SEMAPHORE_URL, SEMAPHORE_VERIFY_SSL)
        rows = await semaphore_get(f"/project/{pid}/templates", params={"sort": "name", "order": "asc"})
        for row in rows or []:
            tid = row.get("id")
            if type(tid) is not int:
                continue
            if pid in scoped:
                try:
                    semaphore_template_safe(row, pid, tid)
                except PermissionError:
                    continue
            results[(pid, tid)] = row
    for pid, tid in sorted(pairs):
        if (pid, tid) not in results:
            results[(pid, tid)] = await authorize_semaphore(
                semaphore_get, SEMAPHORE_ALLOWED_TEMPLATES_RAW, pid, tid, SEMAPHORE_URL, SEMAPHORE_VERIFY_SSL)
    return [{"project_id": pid, "template_id": tid, "name": row.get("name"),
             "playbook": row.get("playbook"), "app": row.get("app")}
            for (pid, tid), row in sorted(results.items())]


@mcp.tool
async def semaphore_run_template(
    project_id: int,
    template_id: int,
    message: str = "Started by ChatGPT HomeLab MCP",
) -> Any:
    """
    Start an existing authorized Semaphore template. Native project:* scope
    requires the dedicated HomeLab project and fixed-execution settings.
    No arbitrary playbook, shell command, inventory, branch, or argument overrides.
    """
    template = await authorize_semaphore(
        semaphore_get, SEMAPHORE_ALLOWED_TEMPLATES_RAW, project_id, template_id,
        SEMAPHORE_URL, SEMAPHORE_VERIFY_SSL)
    safe_message = message.strip()[:500] or "Started by ChatGPT HomeLab MCP"
    task = await semaphore_post(f"/project/{project_id}/tasks",
        {"template_id": template_id, "message": safe_message})
    return {"started": True, "project_id": project_id, "template_id": template_id,
            "template_name": template.get("name"), "message": safe_message, "task": task}


# -------------------------
# Portainer tools
# -------------------------

@mcp.tool
async def portainer_environments() -> Any:
    """
    List Portainer environments/endpoints visible to the configured API token.

    Use the returned environment ID with the container inspection tools.
    """
    return await portainer_get("/endpoints")


@mcp.tool
async def portainer_stacks() -> Any:
    """List Portainer stacks visible to the configured API token."""
    return await portainer_get("/stacks")


@mcp.tool
async def portainer_containers(
    environment_id: int,
    include_stopped: bool = True,
) -> Any:
    """
    List Docker containers in a Portainer environment.

    Set include_stopped=false to return only running containers.
    """
    return await portainer_get(
        f"/endpoints/{environment_id}/docker/containers/json",
        params={"all": "true" if include_stopped else "false"},
    )


@mcp.tool
async def portainer_container(
    environment_id: int,
    container_id: str,
) -> Any:
    """
    Inspect a Docker container through Portainer.

    container_id may be a full/short Docker ID or an unambiguous container name.
    """
    return await portainer_get(
        f"/endpoints/{environment_id}/docker/containers/{container_id}/json"
    )



@mcp.tool
async def portainer_authentik_recovery_inventory() -> Any:
    """Inspect only the legacy Authentik stack, named volumes and cached images.

    Read-only fixed recovery target; no raw environment, filesystem paths,
    secrets, image configuration, container execution or archive creation.
    A matching cached image is not proof of the last running image.
    """
    try:
        stacks = await _portainer_get_private_json("/stacks")
        if not isinstance(stacks, list):
            raise ValueError("stack list")
        matches = [s for s in stacks if isinstance(s, dict)
                   and s.get("Name") == "authentik" and s.get("Type") == 2]
        if len(matches) != 1:
            raise ValueError("stack identity")
        stack = matches[0]
        git = stack.get("GitConfig")
        if (not isinstance(git, dict)
                or git.get("URL") != "https://github.com/BrentClothier/Playbooks"
                or stack.get("EntryPoint") != "stacks/auth/authentik/docker-compose.yml"):
            raise ValueError("stack provenance")
        endpoint = stack.get("EndpointId")
        if type(endpoint) is not int or endpoint <= 0:
            raise ValueError("endpoint identity")
        endpoints = await _portainer_get_private_json("/endpoints")
        if not isinstance(endpoints, list) or len([
            e for e in endpoints if isinstance(e, dict)
            and e.get("Id") == endpoint and e.get("Name") == "admin-vm01"
            and e.get("Status") == 1
        ]) != 1:
            raise ValueError("endpoint availability")
        env = stack.get("Env")
        if not isinstance(env, list):
            raise ValueError("stack environment")
        tags = [e.get("value") for e in env if isinstance(e, dict)
                and e.get("name") == "AUTHENTIK_VERSION"]
        # Return only a release-shaped version, never arbitrary environment data.
        tag = tags[0] if len(tags) == 1 and isinstance(tags[0], str) and re.fullmatch(
            r"20[0-9]{2}\.[0-9]{1,2}\.[0-9]{1,3}", tags[0]) else None
        prefix = f"/endpoints/{endpoint}/docker"
        payload = await _portainer_get_private_json(prefix + "/volumes")
        containers = await _portainer_get_private_json(
            prefix + "/containers/json", params={"all": "true"})
        images = await _portainer_get_private_json(prefix + "/images/json")
        if (not isinstance(payload, dict) or not isinstance(payload.get("Volumes"), list)
                or not isinstance(containers, list) or not isinstance(images, list)
                or any(not isinstance(c, dict) or not isinstance(c.get("Mounts"), list)
                       or any(not isinstance(m, dict) for m in c["Mounts"])
                       for c in containers)):
            raise ValueError("Docker inventory")
        volumes = []
        for role in ("authentik_postgres", "authentik_redis"):
            expected = "authentik_" + role
            found = [v for v in payload["Volumes"] if isinstance(v, dict)
                     and v.get("Name") == expected]
            v = found[0] if len(found) == 1 else {}
            labels = v.get("Labels") or {}
            verified = (isinstance(labels, dict)
                        and labels.get("com.docker.compose.project") == "authentik"
                        and labels.get("com.docker.compose.volume") == role
                        and v.get("Driver") == "local" and not v.get("Options"))
            consumers = [c for c in containers if any(
                m.get("Name") == expected for m in c["Mounts"])]
            volumes.append({"role": role, "name": expected, "present": len(found) == 1,
                            "ownership_verified": bool(verified),
                            "container_references": len(consumers),
                            "running_or_unknown_references": sum(
                                c.get("State") not in ("exited", "created", "dead")
                                for c in consumers)})
        candidates = []
        allowed_tags = {"postgres:16", "redis:7-alpine"}
        if tag:
            allowed_tags.add("ghcr.io/goauthentik/server:" + tag)
        for image in images:
            if not isinstance(image, dict) or not isinstance(image.get("RepoTags"), list):
                continue
            matched = sorted(t for t in image["RepoTags"] if isinstance(t, str)
                             and t in allowed_tags)
            if not matched:
                continue
            digests = image.get("RepoDigests") or []
            safe_digests = sorted(d for d in digests if isinstance(d, str)
                                  and re.fullmatch(r"(?:ghcr\.io/goauthentik/server|postgres|redis|docker\.io/library/(?:postgres|redis))@sha256:[0-9a-f]{64}", d))
            image_id = image.get("Id")
            candidates.append({"tags": matched, "repo_digests": safe_digests,
                               "image_id": image_id if isinstance(image_id, str)
                               and re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) else None})
        return {"configured_release": tag, "volumes": volumes,
                "cached_image_candidates": candidates,
                "coverage": "Metadata only; no data, archive or restore verified."}
    except Exception:
        # Avoid propagating raw HTTP responses, private values or paths.
        raise RuntimeError("Authentik recovery inventory could not be verified.") from None


@mcp.tool
async def portainer_container_logs(
    environment_id: int,
    container_id: str,
    tail: int = 200,
    timestamps: bool = True,
) -> str:
    """
    Return recent stdout/stderr logs for a Docker container through Portainer.

    Common credentials are redacted before logs leave the MCP. tail is capped
    at 2000 lines to keep responses manageable.
    """
    safe_tail = max(1, min(tail, 2000))
    data = await portainer_get(
        f"/endpoints/{environment_id}/docker/containers/{container_id}/logs",
        params={
            "stdout": "true",
            "stderr": "true",
            "timestamps": "true" if timestamps else "false",
            "tail": str(safe_tail),
        },
        raw=True,
    )
    return redact_log_secrets(decode_docker_logs(data))


@mcp.tool
async def portainer_stack_logs(
    stack_id: int,
    tail: int = 200,
    timestamps: bool = True,
) -> Any:
    """
    Return recent logs from every container belonging to a Portainer stack.

    The stack is resolved to its Portainer environment, then containers are
    matched by the Docker Compose project label. Logs are returned per container
    with common credentials redacted before they leave the MCP.
    """
    safe_tail = max(1, min(tail, 2000))
    stack = await portainer_get(f"/stacks/{stack_id}")

    if not isinstance(stack, dict):
        return stack

    environment_id = stack.get("EndpointId")
    stack_name = stack.get("Name")

    if not environment_id or not stack_name:
        raise RuntimeError(
            "Portainer stack response did not include EndpointId and Name."
        )

    filters = json.dumps(
        {
            "label": [
                f"com.docker.compose.project={stack_name}",
            ]
        }
    )

    containers = await portainer_get(
        f"/endpoints/{environment_id}/docker/containers/json",
        params={
            "all": "true",
            "filters": filters,
        },
    )

    if not isinstance(containers, list):
        return {
            "stack_id": stack_id,
            "stack_name": stack_name,
            "environment_id": environment_id,
            "containers": containers,
        }

    results = []
    for container in containers:
        container_id = container.get("Id")
        names = container.get("Names") or []
        container_name = (
            names[0].lstrip("/")
            if names
            else container_id
        )

        if not container_id:
            continue

        try:
            data = await portainer_get(
                f"/endpoints/{environment_id}/docker/containers/"
                f"{container_id}/logs",
                params={
                    "stdout": "true",
                    "stderr": "true",
                    "timestamps": "true" if timestamps else "false",
                    "tail": str(safe_tail),
                },
                raw=True,
            )
            results.append(
                {
                    "container_id": container_id[:12],
                    "container_name": container_name,
                    "state": container.get("State"),
                    "status": container.get("Status"),
                    "logs": redact_log_secrets(decode_docker_logs(data)),
                }
            )
        except Exception as exc:
            results.append(
                {
                    "container_id": container_id[:12],
                    "container_name": container_name,
                    "state": container.get("State"),
                    "status": container.get("Status"),
                    "error": str(exc),
                }
            )

    return {
        "stack_id": stack_id,
        "stack_name": stack_name,
        "environment_id": environment_id,
        "containers": results,
    }


@mcp.tool
async def portainer_restart_container(
    environment_id: int,
    container_id: str,
    timeout_seconds: int = 10,
) -> Any:
    """
    Restart a Docker container through Portainer.

    This is a state-changing operation. timeout_seconds is capped at 120.
    """
    safe_timeout = max(0, min(timeout_seconds, 120))
    result = await portainer_post(
        f"/endpoints/{environment_id}/docker/containers/"
        f"{container_id}/restart",
        params={"t": safe_timeout},
    )
    return {
        "action": "restart",
        "environment_id": environment_id,
        "container_id": container_id,
        "timeout_seconds": safe_timeout,
        "result": result,
    }


@mcp.tool
async def portainer_start_container(
    environment_id: int,
    container_id: str,
) -> Any:
    """Start a stopped Docker container through Portainer."""
    result = await portainer_post(
        f"/endpoints/{environment_id}/docker/containers/"
        f"{container_id}/start"
    )
    return {
        "action": "start",
        "environment_id": environment_id,
        "container_id": container_id,
        "result": result,
    }


@mcp.tool
async def portainer_stop_container(
    environment_id: int,
    container_id: str,
    timeout_seconds: int = 10,
) -> Any:
    """
    Stop a Docker container through Portainer.

    This is a state-changing operation. timeout_seconds is capped at 120.
    """
    safe_timeout = max(0, min(timeout_seconds, 120))
    result = await portainer_post(
        f"/endpoints/{environment_id}/docker/containers/"
        f"{container_id}/stop",
        params={"t": safe_timeout},
    )
    return {
        "action": "stop",
        "environment_id": environment_id,
        "container_id": container_id,
        "timeout_seconds": safe_timeout,
        "result": result,
    }


def _portainer_version_tuple(version: Any) -> tuple[int, int, int]:
    """Parse a Portainer semantic version such as 2.45.1."""
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)", str(version or ""))
    if not match:
        raise RuntimeError(
            f"Could not parse Portainer server version: {version!r}"
        )
    return tuple(int(part) for part in match.groups())


async def _portainer_assert_redeploy_version() -> str:
    """
    Fail closed unless the Portainer Git redeploy path is a tested 2.45.x build.

    This deliberately requires review after a future LTS/STS jump instead of
    silently assuming the write API has identical semantics.
    """
    status = await _portainer_get_private_json("/status")
    if not isinstance(status, dict):
        raise RuntimeError("Portainer /status did not return a JSON object.")

    version = status.get("Version") or status.get("version")
    major, minor, patch = _portainer_version_tuple(version)

    if (major, minor) != (2, 45) or patch < 1:
        raise RuntimeError(
            "Portainer stack redeploy is safety-locked to tested 2.45.x "
            f"versions at or above 2.45.1. Server reported {version!r}. "
            "Review the Portainer API before enabling this write on another "
            "major/minor release."
        )

    return str(version)


def _portainer_compose_resource_matches(
    item: dict[str, Any],
    stack_name: str,
) -> bool:
    """
    Return True when a Docker resource appears to belong to a Compose project.

    Labels are authoritative when available. Name-prefix checks are an
    additional fail-safe for older or unusual Compose-created resources.
    """
    labels = item.get("Labels") or {}
    if isinstance(labels, dict):
        if labels.get("com.docker.compose.project") == stack_name:
            return True

    prefixes = (f"{stack_name}_", f"{stack_name}-")

    name = item.get("Name")
    if isinstance(name, str) and name.startswith(prefixes):
        return True

    names = item.get("Names") or []
    if isinstance(names, list):
        for value in names:
            if isinstance(value, str) and value.lstrip("/").startswith(prefixes):
                return True

    return False


@mcp.tool
async def portainer_delete_orphaned_stack(
    stack_id: int,
    confirm_stack_name: str,
    cleanup_environment_id: int,
    preflight_only: bool = True,
) -> Any:
    """
    Safely remove an orphaned Docker Compose stack record from Portainer.

    This destructive action is intentionally narrow. It only works when the
    stack's original Portainer environment no longer exists. Because Portainer
    2.45 requires a live endpointId even for orphaned-stack deletion, the caller
    supplies a cleanup environment. Before any DELETE, this tool verifies that
    the cleanup environment is online and contains no Compose containers,
    networks, volumes, or Portainer stack with the same project name.

    Safety behavior:
      * locked to tested Portainer 2.45.x builds at or above 2.45.1;
      * requires the exact current stack name as confirmation;
      * only supports Docker Compose stacks;
      * refuses to delete homelab-mcp;
      * refuses if the original environment still exists;
      * refuses if the cleanup environment is offline or has name/project
        collisions;
      * defaults to preflight-only;
      * verifies that the Portainer stack record is gone after deletion.

    This tool is for stale Portainer metadata cleanup during retirement or
    migration. It is not a general live-stack deletion primitive.
    """
    server_version = await _portainer_assert_redeploy_version()
    stack = await _portainer_get_private_json(f"/stacks/{stack_id}")

    if not isinstance(stack, dict):
        raise RuntimeError(
            f"Portainer stack {stack_id} did not return a JSON object."
        )

    stack_name = str(stack.get("Name") or "")
    original_environment_id = stack.get("EndpointId")
    stack_type = stack.get("Type")

    if not stack_name or original_environment_id is None:
        raise RuntimeError(
            "Portainer stack response did not include Name and EndpointId."
        )

    if confirm_stack_name != stack_name:
        raise PermissionError(
            "Stack-name confirmation did not exactly match the live Portainer "
            f"stack name {stack_name!r}."
        )

    if stack_name.lower() == "homelab-mcp":
        raise RuntimeError(
            "Refusing to delete homelab-mcp through its own MCP service."
        )

    # Portainer uses type 2 for Docker Compose stacks.
    if stack_type != 2:
        raise RuntimeError(
            "This cleanup action only supports orphaned Docker Compose stacks."
        )

    endpoints = await _portainer_get_private_json("/endpoints")
    if not isinstance(endpoints, list):
        raise RuntimeError("Portainer endpoint list was not returned as a list.")

    original_still_exists = any(
        endpoint.get("Id") == original_environment_id
        for endpoint in endpoints
        if isinstance(endpoint, dict)
    )
    if original_still_exists:
        raise RuntimeError(
            "The stack's original Portainer environment still exists. "
            "Refusing orphan-only deletion."
        )

    cleanup_endpoint = next(
        (
            endpoint
            for endpoint in endpoints
            if isinstance(endpoint, dict)
            and endpoint.get("Id") == cleanup_environment_id
        ),
        None,
    )
    if cleanup_endpoint is None:
        raise RuntimeError(
            f"Cleanup environment {cleanup_environment_id} does not exist."
        )

    if cleanup_environment_id == original_environment_id:
        raise RuntimeError(
            "Cleanup environment must differ from the missing original "
            "environment."
        )

    if cleanup_endpoint.get("Status") != 1:
        raise RuntimeError(
            "Cleanup environment is not online. Refusing a Portainer write."
        )

    # Portainer 2.45's orphan-stack DELETE still invokes Compose teardown on
    # the supplied live environment. Fail closed unless that environment is
    # demonstrably free of resources for this Compose project name.
    containers = await _portainer_get_private_json(
        f"/endpoints/{cleanup_environment_id}/docker/containers/json",
        params={"all": "true"},
    )
    networks = await _portainer_get_private_json(
        f"/endpoints/{cleanup_environment_id}/docker/networks"
    )
    volumes_payload = await _portainer_get_private_json(
        f"/endpoints/{cleanup_environment_id}/docker/volumes"
    )
    stacks = await _portainer_get_private_json("/stacks")

    if not isinstance(containers, list):
        raise RuntimeError(
            "Could not verify cleanup-environment containers. Refusing delete."
        )
    if not isinstance(networks, list):
        raise RuntimeError(
            "Could not verify cleanup-environment networks. Refusing delete."
        )
    if not isinstance(volumes_payload, dict):
        raise RuntimeError(
            "Could not verify cleanup-environment volumes. Refusing delete."
        )
    if not isinstance(stacks, list):
        raise RuntimeError(
            "Could not verify Portainer stack-name collisions. Refusing delete."
        )

    volumes = volumes_payload.get("Volumes") or []
    if not isinstance(volumes, list):
        raise RuntimeError(
            "Portainer volume response was unexpected. Refusing delete."
        )

    matching_containers = [
        item for item in containers
        if isinstance(item, dict)
        and _portainer_compose_resource_matches(item, stack_name)
    ]
    matching_networks = [
        item for item in networks
        if isinstance(item, dict)
        and _portainer_compose_resource_matches(item, stack_name)
    ]
    matching_volumes = [
        item for item in volumes
        if isinstance(item, dict)
        and _portainer_compose_resource_matches(item, stack_name)
    ]
    matching_other_stacks = [
        item for item in stacks
        if isinstance(item, dict)
        and item.get("Id") != stack_id
        and item.get("EndpointId") == cleanup_environment_id
        and item.get("Name") == stack_name
    ]

    collisions = {
        "containers": len(matching_containers),
        "networks": len(matching_networks),
        "volumes": len(matching_volumes),
        "other_portainer_stacks": len(matching_other_stacks),
    }
    if any(collisions.values()):
        raise RuntimeError(
            "Cleanup environment contains resources or another stack matching "
            f"{stack_name!r}; refusing orphan-stack deletion. "
            f"Collision counts: {collisions}"
        )

    preflight = {
        "action": "delete_orphaned_stack_preflight",
        "stack_id": stack_id,
        "stack_name": stack_name,
        "original_environment_id": original_environment_id,
        "original_environment_missing": True,
        "cleanup_environment_id": cleanup_environment_id,
        "cleanup_environment_name": cleanup_endpoint.get("Name"),
        "cleanup_environment_online": True,
        "collision_counts": collisions,
        "portainer_version": server_version,
        "safe_to_delete_orphaned_stack_record": True,
    }

    if preflight_only:
        return preflight

    try:
        result = await portainer_delete(
            f"/stacks/{stack_id}",
            params={
                "endpointId": cleanup_environment_id,
                "external": "false",
            },
        )
    except httpx.HTTPStatusError as exc:
        detail = redact_log_secrets(exc.response.text[:1000])
        raise RuntimeError(
            f"Portainer could not delete orphaned stack {stack_id}. "
            f"Portainer returned {exc.response.status_code}: {detail}"
        ) from exc

    stacks_after = await _portainer_get_private_json("/stacks")
    if not isinstance(stacks_after, list):
        raise RuntimeError(
            "CRITICAL: Portainer accepted the delete but the post-delete "
            "stack-list verification failed."
        )

    if any(
        isinstance(item, dict) and item.get("Id") == stack_id
        for item in stacks_after
    ):
        raise RuntimeError(
            "CRITICAL: Portainer returned success but the stack record still "
            "exists. Inspect Portainer before another destructive action."
        )

    return {
        **preflight,
        "action": "delete_orphaned_stack",
        "deleted": True,
        "result": result,
    }


def _portainer_env_fingerprint(env: Any) -> tuple[tuple[str, Any], ...]:
    """
    Capture Portainer stack environment state without exposing it.

    The returned structure is used only for in-process before/after comparison.
    """
    if not isinstance(env, list):
        raise RuntimeError(
            "Portainer stack Env is not an array. Refusing to redeploy because "
            "this is the metadata-corruption state that previously caused "
            "credential loss."
        )

    fingerprint: list[tuple[str, Any]] = []
    for entry in env:
        if not isinstance(entry, dict) or "name" not in entry:
            raise RuntimeError(
                "Portainer stack Env contains an unexpected entry. "
                "Refusing to redeploy."
            )
        fingerprint.append((str(entry["name"]), entry.get("value")))

    return tuple(fingerprint)


def _portainer_git_identity(git_config: Any) -> tuple[str, str, str]:
    """Return the non-secret Git fields that must survive a redeploy."""
    if not isinstance(git_config, dict):
        raise RuntimeError(
            "The selected Portainer stack is not Git-backed. "
            "Refusing to call the Git redeploy endpoint."
        )

    url = git_config.get("URL")
    reference = git_config.get("ReferenceName")
    config_path = git_config.get("ConfigFilePath")

    if not url or not reference or not config_path:
        raise RuntimeError(
            "Portainer GitConfig is incomplete. Refusing to redeploy because "
            "the repository URL, reference, and compose path must all be "
            "present."
        )

    return str(url), str(reference), str(config_path)


@mcp.tool
async def portainer_redeploy_stack(
    stack_id: int,
    pull_images: bool = True,
    prune: bool = False,
    force_redeploy: bool = True,
    preflight_only: bool = False,
) -> Any:
    """
    Safely redeploy a Git-backed Portainer stack on Portainer 2.45.x.

    Safety behavior:
      * uses the 2.45 Git-specific /git/redeploy endpoint only;
      * sends only RepullImageAndRedeploy and Prune to Portainer 2.45;
      * requires Env to be a real array before the write;
      * snapshots Env and Git identity privately and verifies both afterward;
      * refuses to redeploy the HomeLab MCP stack from inside itself;
      * permits a retry from Portainer Error status only when the latest
        deployment record is also an Error;
      * fails closed on Portainer major/minor versions not explicitly tested.

    force_redeploy is retained for backward compatibility with older MCP tool
    catalogs. force_redeploy=false is treated as preflight-only and performs no
    Portainer write. Portainer's Git redeploy endpoint is itself the explicit
    redeploy action, so this compatibility flag is not sent to Portainer.

    Newer clients may also set preflight_only=true directly.
    """
    # Backward compatibility: older MCP tool catalogs do not expose the
    # preflight_only argument yet. In those clients, force_redeploy=false is
    # treated as an explicit request for a no-write safety preflight.
    if not force_redeploy:
        preflight_only = True

    server_version = await _portainer_assert_redeploy_version()
    stack = await _portainer_get_private_json(f"/stacks/{stack_id}")

    if not isinstance(stack, dict):
        raise RuntimeError(
            f"Portainer stack {stack_id} did not return a JSON object."
        )

    environment_id = stack.get("EndpointId")
    stack_name = stack.get("Name")

    if not environment_id or not stack_name:
        raise RuntimeError(
            "Portainer stack response did not include EndpointId and Name."
        )

    if str(stack_name).lower() == "homelab-mcp":
        raise RuntimeError(
            "Refusing to redeploy homelab-mcp from inside homelab-mcp. "
            "A self-redeploy can terminate the tunnel before the operation "
            "finishes. Use Portainer directly or an external Semaphore "
            "automation for HomeLab MCP updates."
        )

    stack_status = stack.get("Status")
    if stack_status not in {1, 4}:
        raise RuntimeError(
            f"Portainer stack {stack_id} is neither active nor in a failed "
            "deployment state. Refusing to redeploy a stopped/inactive or "
            "already-deploying stack."
        )

    if stack_status == 4:
        deployment_history = stack.get("DeploymentStatus") or []
        if (
            not isinstance(deployment_history, list)
            or not deployment_history
            or deployment_history[-1].get("Status") != 4
        ):
            raise RuntimeError(
                "Portainer reports stack Error status without a matching "
                "failed deployment record. Refusing to retry automatically."
            )

    if not stack.get("WorkflowID"):
        raise RuntimeError(
            "The selected Portainer stack does not have a Git workflow. "
            "Refusing to call the Git redeploy endpoint."
        )

    env_before = _portainer_env_fingerprint(stack.get("Env"))
    git_before = _portainer_git_identity(stack.get("GitConfig"))

    safe_preflight = {
        "action": "redeploy_stack_preflight",
        "stack_id": stack_id,
        "stack_name": stack_name,
        "environment_id": environment_id,
        "portainer_version": server_version,
        "git_repository": git_before[0],
        "git_reference": git_before[1],
        "git_config_path": git_before[2],
        "environment_variable_count": len(env_before),
        "pull_images": pull_images,
        "prune": prune,
        "safe_to_call_git_redeploy": True,
    }

    if preflight_only:
        return safe_preflight

    try:
        result = await portainer_put(
            f"/stacks/{stack_id}/git/redeploy",
            params={"endpointId": environment_id},
            payload={
                "RepullImageAndRedeploy": pull_images,
                "Prune": prune,
            },
        )
    except httpx.HTTPStatusError as exc:
        detail = redact_log_secrets(exc.response.text[:1000])
        raise RuntimeError(
            f"Portainer could not redeploy stack {stack_id}. "
            f"Portainer returned {exc.response.status_code}: {detail}"
        ) from exc

    stack_after = await _portainer_get_private_json(f"/stacks/{stack_id}")
    if not isinstance(stack_after, dict):
        raise RuntimeError(
            "CRITICAL: Portainer redeployed the stack but the post-deploy "
            "metadata check could not read the stack object."
        )

    env_after = _portainer_env_fingerprint(stack_after.get("Env"))
    git_after = _portainer_git_identity(stack_after.get("GitConfig"))

    if env_after != env_before:
        raise RuntimeError(
            "CRITICAL: Portainer redeployed the stack but its environment "
            "metadata changed unexpectedly. No environment values are being "
            "returned. Inspect the stack in Portainer before another write."
        )

    if git_after != git_before:
        raise RuntimeError(
            "CRITICAL: Portainer redeployed the stack but its Git identity "
            "changed unexpectedly. Inspect the stack in Portainer before "
            "another write."
        )

    return {
        "action": "redeploy_stack",
        "stack_id": stack_id,
        "stack_name": stack_name,
        "environment_id": environment_id,
        "portainer_version": server_version,
        "pull_images": pull_images,
        "prune": prune,
        "environment_metadata_preserved": True,
        "git_metadata_preserved": True,
        "result": result,
    }


# -------------------------
# UniFi Protect sensor read-only tools
# -------------------------

@mcp.tool
async def unifi_protect_sensors(limit: int = 100) -> Any:
    """List Protect sensor environmental, contact, motion and battery status.

    No cameras, media, audio, settings, or alarm controls are exposed.
    """
    safe_limit = max(1, min(limit, 100))
    response = await unifi_protect_get("/v1/sensors")
    sensors = response if isinstance(response, list) else (
        response.get("data", []) if isinstance(response, dict) else []
    )
    if not isinstance(sensors, list):
        raise ValueError("Unexpected Protect sensor response format.")
    return {
        "sensors": [
            _unifi_protect_sensor_summary(sensor)
            for sensor in sensors[:safe_limit]
            if isinstance(sensor, dict)
        ],
        "returned": min(len(sensors), safe_limit),
        "truncated": len(sensors) > safe_limit,
    }


@mcp.tool
async def unifi_protect_sensor(sensor_id: str) -> Any:
    """Read one Protect sensor's current status and measurements by ID."""
    if not isinstance(sensor_id, str) or not re.fullmatch(
        r"[A-Za-z0-9_-]{1,64}", sensor_id
    ):
        raise ValueError("Invalid Protect sensor ID.")
    response = await unifi_protect_get(f"/v1/sensors/{sensor_id}")
    if not isinstance(response, dict):
        raise ValueError("Unexpected Protect sensor response format.")
    return _unifi_protect_sensor_summary(response)


# -------------------------
# UniFi Network read-only tools
# -------------------------

@mcp.tool
async def unifi_info() -> Any:
    """
    Return information about the local UniFi Network application.

    This is useful for confirming connectivity and discovering the installed
    Network application version before using version-specific features.
    """
    return await unifi_get("/v1/info")


@mcp.tool
async def unifi_sites(limit: int = 100) -> Any:
    """
    List local UniFi Network sites.

    The returned site ID is required for device and client queries.
    """
    safe_limit = max(1, min(limit, 200))
    return await unifi_get(
        "/v1/sites",
        params={"offset": 0, "limit": safe_limit},
    )


@mcp.tool
async def unifi_devices(site_id: str, limit: int = 200) -> Any:
    """
    List adopted UniFi devices for a site, including gateways, switches,
    and access points.
    """
    safe_limit = max(1, min(limit, 200))
    return await unifi_get(
        f"/v1/sites/{site_id}/devices",
        params={"offset": 0, "limit": safe_limit},
    )


@mcp.tool
async def unifi_device(site_id: str, device_id: str) -> Any:
    """Return detailed information for one adopted UniFi device."""
    return await unifi_get(
        f"/v1/sites/{site_id}/devices/{device_id}"
    )


@mcp.tool
async def unifi_device_statistics(site_id: str, device_id: str) -> Any:
    """
    Return the latest statistics for one adopted UniFi device.

    Depending on device type and Network version this can include uptime,
    traffic rates, CPU load, memory utilization, and other health metrics.
    """
    return await unifi_get(
        f"/v1/sites/{site_id}/devices/{device_id}/statistics/latest"
    )


@mcp.tool
async def unifi_clients(site_id: str, limit: int = 200) -> Any:
    """
    List currently connected clients for a UniFi site.

    This includes wired, wireless, and active VPN clients exposed by the
    installed Network application.
    """
    safe_limit = max(1, min(limit, 200))
    return await unifi_get(
        f"/v1/sites/{site_id}/clients",
        params={"offset": 0, "limit": safe_limit},
    )


@mcp.tool
async def unifi_client(site_id: str, client_id: str) -> Any:
    """Return detailed information for one currently connected UniFi client."""
    return await unifi_get(
        f"/v1/sites/{site_id}/clients/{client_id}"
    )


@mcp.tool
async def unifi_syslog_status() -> Any:
    """
    Return the UniFi CEF/syslog collector state and retained event count.

    Use this after configuring UniFi System Logging / SIEM to verify that
    events are reaching the HomeLab MCP.
    """
    latest_event = unifi_latest_event_metadata()
    return {
        "enabled": UNIFI_SYSLOG_ENABLED,
        "listening": _unifi_syslog_state["listening"],
        "listen_port_udp": UNIFI_SYSLOG_LISTEN_PORT,
        "error": _unifi_syslog_state["error"],
        "last_received_at": latest_event["last_received_at"],
        "last_source_ip": latest_event["last_source_ip"],
        "event_count": unifi_event_count(),
        "retention_days": UNIFI_EVENT_RETENTION_DAYS,
    }


@mcp.tool
async def unifi_recent_events(
    hours: int = 24,
    limit: int = 100,
    category: str | None = None,
    subcategory: str | None = None,
    search: str | None = None,
) -> Any:
    """
    Return retained UniFi System Log events received through CEF/syslog.

    Filter by category (for example Internet, Monitoring, Security, System),
    subcategory (for example WiFi), or a free-text search.
    """
    return query_unifi_events(
        hours=hours,
        limit=limit,
        category=category,
        subcategory=subcategory,
        search=search,
    )


@mcp.tool
async def unifi_wan_events(hours: int = 24, limit: int = 100) -> Any:
    """
    Return recent UniFi Internet-category events.

    This is intended for WAN outages, failover, high latency, packet loss,
    and related Internet health events exported by UniFi.
    """
    return query_unifi_events(
        hours=hours,
        limit=limit,
        category="Internet",
    )


@mcp.tool
async def unifi_wifi_events(hours: int = 24, limit: int = 100) -> Any:
    """
    Return recent Wi-Fi monitoring events.

    Disconnect records can include RSSI, channel, channel width, airtime
    utilization, interference, AP identity, SSID, duration, and usage when
    UniFi includes those CEF fields.
    """
    return query_unifi_events(
        hours=hours,
        limit=limit,
        category="Monitoring",
        subcategory="WiFi",
    )


@mcp.tool
async def unifi_security_events(hours: int = 24, limit: int = 100) -> Any:
    """
    Return recent UniFi Security events such as IDS/IPS, honeypot, or
    firewall detections exported through System Logging / SIEM.
    """
    return query_unifi_events(
        hours=hours,
        limit=limit,
        category="Security",
    )


@mcp.tool
async def unifi_event_summary(hours: int = 24) -> Any:
    """
    Summarize retained UniFi events by category and event name for a time window.
    """
    latest_event = unifi_latest_event_metadata()
    safe_hours = max(1, min(hours, 24 * 90))
    since = (
        datetime.now(timezone.utc) - timedelta(hours=safe_hours)
    ).isoformat()

    with _unifi_db_connect() as db:
        total_row = db.execute(
            "SELECT COUNT(*) AS count FROM unifi_events WHERE received_at >= ?",
            (since,),
        ).fetchone()
        categories = db.execute(
            """
            SELECT COALESCE(category, 'Uncategorized') AS category,
                   COUNT(*) AS count
            FROM unifi_events
            WHERE received_at >= ?
            GROUP BY category
            ORDER BY count DESC
            """,
            (since,),
        ).fetchall()
        names = db.execute(
            """
            SELECT name, COUNT(*) AS count
            FROM unifi_events
            WHERE received_at >= ?
            GROUP BY name
            ORDER BY count DESC
            LIMIT 20
            """,
            (since,),
        ).fetchall()

    return {
        "hours": safe_hours,
        "total_events": int(total_row["count"]) if total_row else 0,
        "categories": [dict(row) for row in categories],
        "top_events": [dict(row) for row in names],
        "last_received_at": latest_event["last_received_at"],
        "last_source_ip": latest_event["last_source_ip"],
    }


# Register the optional read-only TrueNAS integration.
from unifi_network_read import register as register_unifi_network
register_unifi_network(mcp, unifi_get)

from truenas_read import register as register_truenas
register_truenas(mcp)

from semaphore_bootstrap import register as register_semaphore_bootstrap
register_semaphore_bootstrap(mcp)


from authentik_read import register as register_authentik
register_authentik(mcp)

from homeassistant_read import register as register_homeassistant
register_homeassistant(mcp)
from homeassistant_read import register_diagnostics as register_homeassistant_diagnostics
register_homeassistant_diagnostics(mcp)
from romm_read import register as register_romm_catalog
register_romm_catalog(mcp)


@mcp.tool
async def homelab_application_readiness(app: str):
    """Read authenticated application functionality for Semaphore or RomM, not just container state."""
    from truenas_read import _installed_app
    from homelab_functional import readiness
    from romm_read import fetch as romm_fetch
    return await readiness(app, _installed_app, semaphore_get, romm_fetch)

from homeassistant_energy import register as register_homeassistant_energy
register_homeassistant_energy(mcp)


if __name__ == "__main__":
    start_unifi_syslog_receiver()
    mcp.run(transport="http", host="0.0.0.0", port=8000)
