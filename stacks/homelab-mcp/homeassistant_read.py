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


# Fixed diagnostics: no generic URLs, RPCs, raw configuration or log text.
DIAG_LOGS = {
    "core": "/api/hassio/core/logs",
    "matter": "/api/hassio/addons/core_matter_server/logs",
    "thread": "/api/hassio/addons/core_openthread_border_router/logs",
    "supervisor": "/api/hassio/supervisor/logs",
}
DIAG_APPS = {
    "matter": "/addons/core_matter_server/info",
    "thread": "/addons/core_openthread_border_router/info",
}
DIAG_SIGNATURES = {
    "commissioning": r"commission(?:ing|er|ed)",
    "commissioning_failed": r"\bcommissioning (?:has )?failed\b|failed to commission|commissioning (?:timed out|aborted)\b",
    "no_route": r"no route to host|network is unreachable|network unreachable|host unreachable",
    "timeout": r"\btimed?\s+out\b|\bdeadline exceeded\b|\b(?:discovery|connection|request|response|session|retransmission|commissioning) timeout (?:expired|occurred|reached)\b",
    "mdns": r"\bmdns\b|dns.sd|_matter(?:c|d)?\._(?:tcp|udp)|_meshcop\._udp|service discovery",
    "multiple_infrastructure_links": r"\bMultiAilDetect\b.*(?:multi AIL detected|different infra-links)",
    "operational_discovery": r"\bIpServiceStatus\b.*Resolving|operational discovery|FindOperational",
    "operational_address_missing": r"\bno address known\b",
    "pase_established": r"\bPASE\b.{0,80}(?:successfully (?:established|paired)|establishment succeeded|paired successfully)",
    "network_commissioning_skipped": r"skipp(?:ed|ing) network commissioning",
    "add_noc": r"\bAddNOC\b",
    "reconnect": r"\bReconnect\b",
    "thread_security_warning": r"Failed to process Link Accept - Security",
    "ipv6": r"\bipv6\b|ip6\b",
    "thread": r"\bthread\b|otbr|openthread",
    "thread_detached": r"\brole\s+(?:disabled|detached|child|router|leader)\s*->\s*(?:disabled|detached)\b|attach failed|failed to attach",
    "thread_attached": r"\brole\s+(?:disabled|detached|child|router|leader)\s*->\s*(?:leader|router|child)\b|attached to thread",
    "ble": r"\bble\b|bluetooth",
    "pase": r"\bpase\b|password authenticated session",
    "case": r"\bcase session\b|case establishment",
    "fabric": r"\bfabric\b",
    "secure_session": r"secure session|session establishment",
    "authentication": r"unauthori[sz]ed|authentication failed|invalid credentials",
    "radio": r"\brcp\b|spinel|radio.*(?:error|reset)|serial port",
    "border_routing": r"border rout|route advertisement|router advertisement|on.link prefix",
    "network_data": r"network data|prefix registration",
    "address_resolution": r"address resolution|resolve.*address|dns resolution",
    "connection": r"connection refused|connection lost|connection reset|disconnected|failed to connect",
    "error": r"\berror\b|\bfatal\b|\bcritical\b|\bexception\b",
    "warning": r"\bwarn(?:ing)?\b",
}
DIAG_MAX_LOG = 512 * 1024


def diagnostic_token():
    token = os.getenv("HOME_ASSISTANT_DIAGNOSTICS_TOKEN", "")
    if not token:
        raise RuntimeError("Privileged Home Assistant diagnostics are not configured.")
    if any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise RuntimeError("Invalid Home Assistant diagnostics token.")
    return token


def log_summary(source, raw, lines):
    # Never return free-form log text: Thread datasets, setup codes, addresses,
    # tokens and user-defined text may occur in arbitrary formats.
    scanned = raw.splitlines()[-lines:]
    events = []
    for i, line in enumerate(scanned):
        tags = [key for key, pattern in DIAG_SIGNATURES.items()
                if re.search(pattern, line, re.IGNORECASE)]
        # Status zero is success, not an error. Do not let broad keywords
        # turn routine commissioning responses into failure events.
        success = re.search(r"\b(?:errorCode|statusCode)\s*[:=]\s*(?:0x0+|0)\b", line, re.IGNORECASE)
        if success:
            tags = [tag for tag in tags if tag not in {"error", "commissioning_failed"}]
            tags.append("success_status")
        role = re.search(r"\bRole\s+(disabled|detached|child|router|leader)\s*->\s*(disabled|detached|child|router|leader)\b", line, re.IGNORECASE)
        if not tags and not role:
            continue
        event = {"line": i + 1, "signals": tags}
        if role:
            event["thread_role_from"] = role.group(1).lower()
            event["thread_role_to"] = role.group(2).lower()
        stamp = re.match(r"^\s*\[?(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d{1,6})?)", line)
        if stamp:
            event["timestamp"] = stamp.group(1)
        code = re.search(r"\bCHIP Error (0x[0-9A-Fa-f]{1,8})\b", line, re.IGNORECASE)
        if code:
            event["chip_error"] = code.group(1)
        events.append(event)
    return {"source": source, "lines_scanned": len(scanned), "events": events,
            "coverage": "Classified recent log signals, not raw logs. Unmatched text omitted; "
                        "absence of a signal does not prove health."}


async def fetch_diagnostic_log(source, lines):
    if source not in DIAG_LOGS or type(lines) is not int or not 2 <= lines <= 200:
        raise ValueError("Choose core, matter, thread or supervisor; lines must be 2-200.")
    origin, _ = configuration()
    token = diagnostic_token()
    try:
        async with httpx.AsyncClient(verify=True, trust_env=False, follow_redirects=False,
                                     timeout=10.0) as client:
            async with client.stream("GET", origin + DIAG_LOGS[source],
                                     params={"lines": lines, "no_colors": ""},
                                     headers={"Authorization": "Bearer " + token,
                                              "Accept": "text/plain"}) as response:
                if response.status_code != 200:
                    raise RuntimeError("Home Assistant diagnostics HTTP " + str(response.status_code) + ".")
                body = bytearray()
                async with asyncio.timeout(15):
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > DIAG_MAX_LOG:
                            raise RuntimeError("Diagnostic log exceeded size limit; request fewer lines.")
                        body.extend(chunk)
                return log_summary(source, body.decode("utf-8", errors="replace"), lines)
    except (httpx.HTTPError, TimeoutError):
        raise RuntimeError("Home Assistant diagnostics connection failed.") from None


def _enum(value, choices):
    return value if isinstance(value, str) and value in choices else None


def _bool(value):
    return value if type(value) is bool else None


def _version(value):
    return value if isinstance(value, str) and re.fullmatch(r"[0-9][0-9A-Za-z.+_-]{0,63}", value) else None


def _domain(value):
    return value if isinstance(value, str) and len(value) <= 80 and re.fullmatch(r"[a-z0-9_]+", value) else None


def diagnostic_command(target):
    if target in {"thread_datasets", "otbr_info", "core_adapters"}:
        return {"type": {"thread_datasets": "thread/list_datasets",
                         "otbr_info": "otbr/info", "core_adapters": "network"}[target]}, True
    if target == "integrations":
        return {"type": "config_entries/get"}, False
    if target == "repairs":
        return {"type": "repairs/list_issues"}, False
    if target in DIAG_APPS:
        return {"type": "supervisor/api", "endpoint": DIAG_APPS[target], "method": "get"}, False
    if target in {"os", "core_update", "supervisor_update", "addons_update"}:
        path = {"os": "/os/info", "core_update": "/core/info",
                "supervisor_update": "/supervisor/info", "addons_update": "/addons"}[target]
        return {"type": "supervisor/api", "endpoint": path, "method": "get"}, True
    if target in {"supervisor", "network", "core", "docker"}:
        return {"type": "supervisor/api", "endpoint": "/" + target + "/info", "method": "get"}, True
    raise ValueError("Unsupported diagnostics target.")


async def fetch_diagnostic_state(target):
    command, privileged = diagnostic_command(target)
    origin, token = configuration()
    if privileged:
        token = diagnostic_token()
    # Import lazily; ordinary REST monitoring does not depend on WS diagnostics.
    from websockets.asyncio.client import connect
    class NoRedirectConnect(connect):
        def process_redirect(self, exc):
            return exc
    async def read(ws):
        raw = await ws.recv()
        if not isinstance(raw, str):
            raise RuntimeError("Unexpected Home Assistant WebSocket response.")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise RuntimeError("Unexpected Home Assistant WebSocket response.")
        return result
    try:
        async with asyncio.timeout(20):
            async with NoRedirectConnect("wss://" + origin[len("https://"):] + "/api/websocket",
                                         proxy=None, open_timeout=8, close_timeout=2,
                                         max_size=MAX_RESPONSE) as ws:
                if (await read(ws)).get("type") != "auth_required":
                    raise RuntimeError("Unexpected Home Assistant authentication handshake.")
                await ws.send(json.dumps({"type": "auth", "access_token": token}))
                if (await read(ws)).get("type") != "auth_ok":
                    raise RuntimeError("Home Assistant diagnostics authentication failed.")
                await ws.send(json.dumps({"id": 1, **command}))
                result = await read(ws)
                if result.get("type") != "result" or result.get("id") != 1 or result.get("success") is not True:
                    raise RuntimeError("Home Assistant diagnostic read rejected or unavailable.")
                return project_diagnostic_state(target, result.get("result"))
    except Exception:
        # Never propagate upstream URLs, authorization headers, error messages or raw JSON.
        raise RuntimeError("Home Assistant diagnostic read failed; check access and connectivity.") from None



def _thread_pan(value):
    return value.lower() if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{16}", value) else None


def _thread_channel(value):
    return value if type(value) is int and 11 <= value <= 26 else None


def _thread_name(value):
    if isinstance(value, str) and value.isprintable() and 1 <= len(value.encode("utf-8")) <= 16:
        return value
    return None


def _adapter_projection(raw):
    import ipaddress
    adapters = raw.get("adapters")
    if not isinstance(adapters, list):
        raise RuntimeError("Unexpected Core adapter inventory.")
    items = []
    for adapter in adapters[:32]:
        if not isinstance(adapter, dict):
            continue
        name = adapter.get("name")
        name = name if isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,32}", name) else None
        item = {"name": name, "enabled": _bool(adapter.get("enabled")),
                "default": _bool(adapter.get("default")), "auto": _bool(adapter.get("auto"))}
        for version in (4, 6):
            prefixes = set()
            addresses = adapter.get("ipv" + str(version))
            if isinstance(addresses, list):
                for address in addresses[:64]:
                    if not isinstance(address, dict) or type(address.get("network_prefix")) is not int:
                        continue
                    try:
                        ip = ipaddress.ip_address(address.get("address"))
                        if ip.version != version:
                            continue
                        prefix = ipaddress.ip_network((ip, address["network_prefix"]), strict=False)
                        prefixes.add(str(prefix))
                    except (ValueError, TypeError):
                        continue
            item["ipv" + str(version) + "_prefixes"] = sorted(prefixes)
            item["ipv" + str(version) + "_reported"] = isinstance(addresses, list)
        items.append(item)
    return {"items": items, "truncated": len(adapters) > 32,
            "coverage": "Core-selected adapters and address prefixes; not kernel route tables, RA capture or multicast delivery."}


def _thread_network_summary(datasets, routers):
    # PAN IDs are used for correlation only; neither IDs nor credential TLVs
    # cross the tool boundary. A match is not proof of identical credentials.
    rows = []
    for dataset in datasets["items"]:
        pan = dataset["pan"]
        matches = [r for r in routers["items"] if pan is not None and r["pan"] == pan]
        rows.append({"network_name": dataset["network_name"], "channel": dataset["channel"],
                     "preferred": dataset["preferred"],
                     "matching_local_otbr_count": len(matches),
                     "matching_local_otbr_channels": sorted({r["channel"] for r in matches if r["channel"] is not None})})
    return {"networks": rows, "local_otbr_count": len(routers["items"]),
            "unmatched_local_otbr_count": sum(1 for r in routers["items"]
                if r["pan"] is None or not any(d["pan"] == r["pan"] for d in datasets["items"])),
            "truncated": datasets["truncated"] or routers["truncated"],
            "coverage": "HA-stored dataset metadata and loaded local OTBR active PAN correlation only; not phone credentials, mesh neighbors, exact dataset equality or network reachability."}


def project_diagnostic_state(target, raw):
    if target == "integrations":
        if not isinstance(raw, list):
            raise RuntimeError("Unexpected integration inventory.")
        items = []
        for entry in raw:
            if not isinstance(entry, dict) or not _domain(entry.get("domain")):
                continue
            items.append({"domain": _domain(entry.get("domain")),
                          "state": _enum(entry.get("state"), {"loaded", "not_loaded", "setup_error",
                                         "setup_retry", "migration_error", "failed_unload",
                                         "setup_in_progress", "unload_in_progress"}),
                          "disabled": entry.get("disabled_by") is not None})
        return {"items": items[:200], "total": len(items), "truncated": len(items) > 200,
                "coverage": "Config-entry reported states; not per-device functional tests."}
    if not isinstance(raw, dict):
        raise RuntimeError("Unexpected diagnostics response.")
    if target in {"os", "core_update", "supervisor_update"}:
        return {"version": _version(raw.get("version")),
                "version_latest": _version(raw.get("version_latest")),
                "update_available": _bool(raw.get("update_available")),
                **({"version_pending": _version(raw.get("version_pending"))} if target == "os" else {})}
    if target == "addons_update":
        rows = raw.get("addons")
        if not isinstance(rows, list) or len(rows) > 100 or any(not isinstance(r, dict) for r in rows):
            raise RuntimeError("Unexpected app update inventory.")
        items = [{"version": _version(r.get("version")),
                  "version_latest": _version(r.get("version_latest")),
                  "update_available": _bool(r.get("update_available"))}
                 for r in rows]
        return {"total": len(items), "offered": sum(r["update_available"] is True for r in items),
                "unknown": sum(r["update_available"] is None for r in items),
                "items": items}
    if target == "core_adapters":
        return _adapter_projection(raw)
    if target == "thread_datasets":
        datasets = raw.get("datasets")
        if not isinstance(datasets, list):
            raise RuntimeError("Unexpected Thread dataset inventory.")
        return {"items": [{"network_name": _thread_name(d.get("network_name")),
                           "channel": _thread_channel(d.get("channel")),
                           "preferred": _bool(d.get("preferred")),
                           "pan": _thread_pan(d.get("extended_pan_id"))}
                          for d in datasets[:64] if isinstance(d, dict)],
                "truncated": len(datasets) > 64}
    if target == "otbr_info":
        return {"items": [{"pan": _thread_pan(r.get("extended_pan_id")),
                           "channel": _thread_channel(r.get("channel"))}
                          for r in list(raw.values())[:32] if isinstance(r, dict)],
                "truncated": len(raw) > 32}
    if target in DIAG_APPS:
        return {"app": target, "state": _enum(raw.get("state"), {"started", "stopped", "error", "unknown"}),
                "version": _version(raw.get("version")), "update_available": _bool(raw.get("update_available")),
                "coverage": "Reported app state, not commissioning or radio connectivity proof."}
    if target == "core":
        port = raw.get("port")
        return {"configured_port": port if type(port) is int and 1 <= port <= 65535 else None,
                "ssl": _bool(raw.get("ssl")),
                "coverage": "Supervisor-reported Core configuration; not actual socket binding or LAN reachability."}
    if target == "docker":
        return {"enable_ipv6": _bool(raw.get("enable_ipv6")),
                "coverage": "Configured Docker IPv6 option; null means unspecified, not necessarily disabled."}
    if target == "supervisor":
        return {"version": _version(raw.get("version")), "healthy": _bool(raw.get("healthy")),
                "supported": _bool(raw.get("supported")), "update_available": _bool(raw.get("update_available")),
                "coverage": "Supervisor-reported status, not full system health."}
    if target == "repairs":
        issues = raw.get("issues")
        if not isinstance(issues, list):
            raise RuntimeError("Unexpected repairs inventory.")
        items = [{"domain": _domain(x.get("domain")), "severity": _enum(x.get("severity"), {"warning", "error", "critical"}),
                  "ignored": _bool(x.get("ignored")), "fixable": _bool(x.get("is_fixable"))}
                 for x in issues if isinstance(x, dict)]
        return {"items": items[:100], "total": len(items), "truncated": len(items) > 100,
                "coverage": "Issue metadata only; descriptions, identifiers and placeholders withheld."}
    if target == "network":
        import ipaddress
        interfaces = raw.get("interfaces")
        if not isinstance(interfaces, list):
            raise RuntimeError("Unexpected network inventory.")
        items = []
        for item in interfaces[:32]:
            if not isinstance(item, dict):
                continue
            v6 = item.get("ipv6")
            v6 = v6 if isinstance(v6, dict) else {}
            addresses = v6.get("address")
            scopes = set()
            if isinstance(addresses, list):
                for address in addresses[:64]:
                    try:
                        ip = ipaddress.ip_interface(address).ip
                        if ip.version == 6:
                            scopes.add("link_local" if ip.is_link_local else
                                       "global" if ip.is_global else "other_local")
                    except (ValueError, TypeError):
                        pass
            items.append({"type": _enum(item.get("type"), {"ethernet", "wireless", "vlan"}),
                          "primary": _bool(item.get("primary")), "connected": _bool(item.get("connected")),
                          "enabled": _bool(item.get("enabled")),
                          "ipv6_method": _enum(v6.get("method"), {"auto", "static", "disabled"}),
                          "ipv6_ready": _bool(v6.get("ready")), "ipv6_address_scopes": sorted(scopes),
                          "ipv6_gateway_present": bool(v6.get("gateway")),
                          "mdns": _enum(item.get("mdns"), {"default", "off", "resolve", "announce"})})
        return {"interfaces": items, "host_internet": _bool(raw.get("host_internet")),
                "supervisor_internet": _bool(raw.get("supervisor_internet")),
                "coverage": "Interface metadata only; no IPs, MACs, DNS values or proof of multicast/Thread reachability."}
    raise ValueError("Unsupported diagnostics target.")


def register_diagnostics(mcp, state=fetch_diagnostic_state, logs=fetch_diagnostic_log):
    @mcp.tool
    async def homeassistant_logs(source: str, lines: int = 100) -> dict:
        """Read classified recent Core, Matter, Thread or Supervisor log signals (no raw secrets)."""
        if source not in DIAG_LOGS or type(lines) is not int or not 2 <= lines <= 200:
            raise ValueError("Choose core, matter, thread or supervisor; lines must be 2-200.")
        return await logs(source, lines)

    @mcp.tool
    async def homeassistant_app_health(app: str) -> dict:
        """Read reported Matter Server or OpenThread Border Router app state."""
        if app not in DIAG_APPS:
            raise ValueError("Choose matter or thread.")
        return await state(app)

    @mcp.tool
    async def homeassistant_integration_health() -> dict:
        """Read integration config-entry reported states; no credentials or names."""
        return await state("integrations")

    @mcp.tool
    async def homeassistant_repairs() -> dict:
        """Read bounded repair issue metadata, not issue text or secrets."""
        return await state("repairs")

    @mcp.tool
    async def homeassistant_supervisor_health() -> dict:
        """Read Supervisor version and reported healthy/supported flags; requires diagnostic credential."""
        return await state("supervisor")

    @mcp.tool
    async def homeassistant_update_inventory() -> dict:
        """Read installed and offered Core, Supervisor, OS and app versions; no update checks or installs."""
        result = {}
        for target in ("core_update", "supervisor_update", "os", "addons_update"):
            try:
                result[target] = await state(target)
            except (RuntimeError, ValueError, OSError):
                result[target] = None
        result["coverage"] = "Supervisor reported version metadata; null is unavailable, not no updates. App names withheld. No reload, installation or restart."
        return result

    @mcp.tool
    async def homeassistant_core_network_settings() -> dict:
        """Read configured Core HTTP port and SSL; requires diagnostic credential."""
        return await state("core")

    @mcp.tool
    async def homeassistant_docker_network_settings() -> dict:
        """Read configured HAOS Docker IPv6 option; requires diagnostic credential."""
        return await state("docker")

    @mcp.tool
    async def homeassistant_network_diagnostics() -> dict:
        """Read IPv6 and mDNS interface summaries; requires diagnostic credential."""
        return await state("network")

    @mcp.tool
    async def homeassistant_core_adapters() -> dict:
        """Read Core discovery adapter selections and IP prefixes, not host routes or packet captures."""
        return await state("core_adapters")

    @mcp.tool
    async def homeassistant_thread_networks() -> dict:
        """Read preferred Thread network and correlate loaded local OTBRs by PAN; no credentials or raw IDs."""
        datasets = await state("thread_datasets")
        routers = await state("otbr_info")
        return _thread_network_summary(datasets, routers)
