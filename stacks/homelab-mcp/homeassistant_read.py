"""Optional, fixed-purpose Home Assistant read integration."""
import asyncio
import json
import math
import os
import re
from urllib.parse import urlsplit

import httpx

MAX_RESPONSE = 2 * 1024 * 1024
ENTITY_ID = re.compile(r"(?:sensor|binary_sensor)\.[a-z0-9_]{1,160}", re.ASCII)
COMPONENT = re.compile(r"[a-z0-9_]+(?:\.[a-z0-9_]+)?", re.ASCII)
BACKUP_ENTITIES = {
    "manager_state": "sensor.backup_backup_manager_state",
    "next_automatic": "sensor.backup_next_scheduled_automatic_backup",
    "last_attempted": "sensor.backup_last_attempted_automatic_backup",
    "last_successful": "sensor.backup_last_successful_automatic_backup",
    "last_successful_size": "sensor.backup_last_successful_automatic_backup_size",
    "last_event": "event.backup_automatic_backup",
}
BACKUP_FIELDS = {
    "event_type": {"completed", "in_progress", "failed"},
    "backup_stage": {"home_assistant", "addons", "folders", "upload_to_agents", "finishing"},
    "failed_reason": {"backup_agent_error", "backup_agent_unreachable", "backup_manager_error",
                      "backup_not_found", "backup_reader_writer_error", "decrypt_not_supported",
                      "invalid_backup_filename", "multiple_errors", "incorrect_password",
                      "password_incorrect", "unknown_error", "upload_failed"},
}


def configuration():
    origin = os.getenv("HOME_ASSISTANT_URL", "").rstrip("/")
    token = os.getenv("HOME_ASSISTANT_TOKEN", "")
    if not origin or not token:
        raise RuntimeError("Home Assistant read integration is not configured.")
    try:
        p = urlsplit(origin)
        _ = p.port
        if (p.scheme != "https" or not p.hostname or p.username is not None
                or p.password is not None or p.path or p.query or p.fragment
                or any(c.isspace() or c == "\\" or ord(c) < 32 for c in origin)
                or any(ord(c) < 33 or ord(c) > 126 for c in token)):
            raise ValueError
    except ValueError:
        raise RuntimeError("Home Assistant requires a verified HTTPS origin and valid token.") from None
    return origin, token


def allowed_sensors():
    raw = os.getenv("HOME_ASSISTANT_SENSOR_IDS", "")
    ids = {x.strip() for x in raw.split(",") if x.strip()}
    if len(ids) > 100 or any(not ENTITY_ID.fullmatch(x) for x in ids):
        raise RuntimeError("Home Assistant sensor allowlist must contain at most 100 exact sensor IDs.")
    return ids


async def fetch(resource, entity_id=None):
    if resource == "config" and entity_id is None:
        path = "/api/config"
    elif resource == "state" and isinstance(entity_id, str) and (
            entity_id in BACKUP_ENTITIES.values()
            or (ENTITY_ID.fullmatch(entity_id) and entity_id in allowed_sensors())):
        path = "/api/states/" + entity_id
    else:
        raise ValueError("Unsupported Home Assistant read target.")
    origin, token = configuration()
    try:
        async with httpx.AsyncClient(verify=True, trust_env=False, follow_redirects=False,
                                     timeout=10.0) as client:
            async with client.stream("GET", origin + path,
                                     headers={"Authorization": "Bearer " + token,
                                              "Accept": "application/json"}) as response:
                if response.status_code == 404 and resource == "state":
                    return None
                if response.status_code != 200:
                    raise RuntimeError("Home Assistant API returned HTTP " + str(response.status_code) + ".")
                body = bytearray()
                async with asyncio.timeout(15):
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > MAX_RESPONSE:
                            raise RuntimeError("Home Assistant response exceeded size limit.")
                        body.extend(chunk)
                try:
                    result = json.loads(body)
                except (ValueError, UnicodeError):
                    raise RuntimeError("Unexpected Home Assistant response.") from None
                if not isinstance(result, dict):
                    raise RuntimeError("Unexpected Home Assistant response.")
                return result
    except (httpx.HTTPError, TimeoutError):
        raise RuntimeError("Home Assistant connection failed; check HTTPS, DNS and connectivity.") from None


def config_summary(raw):
    if not isinstance(raw, dict):
        raise RuntimeError("Unexpected Home Assistant configuration.")
    version = raw.get("version")
    state = raw.get("state")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9][0-9A-Za-z.+_-]{0,63}", version):
        raise RuntimeError("Unexpected Home Assistant version.")
    return {
        "api_reachable": True,
        "version": version,
        "core_state": state if isinstance(state, str) and state in
        {"NOT_RUNNING", "STARTING", "RUNNING", "STOPPING", "FINAL_WRITE", "STOPPED"} else None,
        "coverage": "Authenticated Core configuration read only; not OS, Supervisor, integration or backup health.",
    }


def components(raw, offset, limit):
    if type(offset) is not int or not 0 <= offset <= 10000 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Offset must be 0-10000 and limit 1-100.")
    if not isinstance(raw, dict) or not isinstance(raw.get("components"), list):
        raise RuntimeError("Unexpected Home Assistant component inventory.")
    items = sorted({x for x in raw["components"] if isinstance(x, str)
                    and len(x) <= 120 and COMPONENT.fullmatch(x)})
    return {"items": items[offset:offset + limit], "total": len(items),
            "possibly_more": offset + limit < len(items),
            "coverage": "Loaded component names; not per-device config-entry state or functional health."}


def _timestamp(value):
    if isinstance(value, str) and len(value) <= 48 and re.fullmatch(
            r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|[+-]\d\d:\d\d)?", value):
        return value
    return None


def sensor_summary(entity_id, raw):
    if raw is None:
        return {"entity_id": entity_id, "reported": False, "state": None}
    if not isinstance(raw, dict) or raw.get("entity_id") != entity_id:
        raise RuntimeError("Unexpected Home Assistant entity response.")
    state = raw.get("state")
    attrs = raw.get("attributes")
    attrs = attrs if isinstance(attrs, dict) else {}
    value = None
    if isinstance(state, str):
        if state in {"on", "off", "unknown", "unavailable", "idle", "creating_backup",
                     "receiving_backup", "restoring_backup", "blocked"}:
            value = state
        elif _timestamp(state):
            value = state
        elif len(state) <= 40:
            try:
                parsed = float(state)
                if math.isfinite(parsed):
                    value = parsed
            except ValueError:
                pass
    result = {"entity_id": entity_id, "reported": True, "state": value,
              "last_updated": _timestamp(raw.get("last_updated"))}
    unit = attrs.get("unit_of_measurement")
    if isinstance(unit, str) and unit in {"W", "kW", "Wh", "kWh", "MWh", "V", "A", "mA", "%",
                                          "°C", "°F", "B", "kB", "MB", "GB", "KiB", "MiB", "GiB",
                                          "s", "min", "h", "d", "Hz", "lx", "Pa", "hPa", "ppm"}:
        result["unit"] = unit
    if entity_id == BACKUP_ENTITIES["last_event"]:
        for key, allowed in BACKUP_FIELDS.items():
            val = attrs.get(key)
            result[key] = val if isinstance(val, str) and val in allowed else None
    return result


def register(mcp, get=fetch):
    @mcp.tool
    async def homeassistant_health() -> dict:
        """Read authenticated Home Assistant Core version and reported running state."""
        return config_summary(await get("config"))

    @mcp.tool
    async def homeassistant_components(offset: int = 0, limit: int = 50) -> dict:
        """List loaded Home Assistant component names; no configuration or credentials."""
        # Validate before network access.
        components({"components": []}, offset, limit)
        return components(await get("config"), offset, limit)

    @mcp.tool
    async def homeassistant_backup_status() -> dict:
        """Read standard backup telemetry sensors and event, not archive contents or restore proof."""
        # Sequential reads keep load bounded and avoid multiple concurrent API requests.
        items = {}
        for name, entity in BACKUP_ENTITIES.items():
            items[name] = sensor_summary(entity, await get("state", entity))
        return {"items": items, "coverage": "Standard backup entity IDs only; missing or renamed "
                "entities are unknown. Last event may be manual. Does not verify destination copies or restores."}

    @mcp.tool
    async def homeassistant_sensor(entity_id: str) -> dict:
        """Read an explicitly owner-allowlisted sensor or binary sensor; no actions or arbitrary attributes."""
        if not isinstance(entity_id, str) or not ENTITY_ID.fullmatch(entity_id) or entity_id not in allowed_sensors():
            raise ValueError("Sensor is not in the configured exact allowlist.")
        return sensor_summary(entity_id, await get("state", entity_id))
