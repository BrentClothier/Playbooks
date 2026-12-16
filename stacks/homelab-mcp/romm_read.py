"""Fixed-scope RomM catalog inventory; never reads game binaries or assets."""
import asyncio
import json
import os
import re
from typing import Literal
from urllib.parse import urlsplit

import httpx

Platform = Literal["switch", "switch-2", "xbox360", "win", "snes"]
PLATFORMS = {"switch": {"switch"}, "switch-2": {"switch-2", "switch2"},
             "xbox360": {"xbox360"}, "win": {"win"}, "snes": {"snes"}}
MAX_RESPONSE = 4 * 1024 * 1024
MAX_ATTACHMENTS = 12


def configuration():
    origin = os.getenv("ROMM_CATALOG_URL", "").rstrip("/")
    token = os.getenv("ROMM_CATALOG_TOKEN", "")
    if not origin or not token:
        raise RuntimeError("RomM catalog access is not configured.")
    try:
        parsed = urlsplit(origin)
        _ = parsed.port
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.path or parsed.query or parsed.fragment
                or any(c.isspace() or c == "\\" or ord(c) < 32 for c in origin)
                or not re.fullmatch(r"rmm_[a-f0-9]{64}", token)):
            raise ValueError
    except ValueError:
        raise RuntimeError("RomM needs a verified HTTPS origin and a RomM client token.") from None
    return origin, token


async def fetch(endpoint, params=None):
    if endpoint not in {"platforms", "roms"}:
        raise ValueError("Unsupported RomM catalog endpoint.")
    origin, token = configuration()
    try:
        async with asyncio.timeout(15):
            async with httpx.AsyncClient(verify=True, trust_env=False, follow_redirects=False,
                                         timeout=8.0) as client:
                async with client.stream("GET", f"{origin}/api/{endpoint}", params=params,
                                         headers={"Authorization": "Bearer " + token,
                                                  "Accept": "application/json"}) as response:
                    if response.status_code in (401, 403):
                        raise RuntimeError("RomM rejected the catalog token or its read permissions.")
                    if response.status_code != 200:
                        raise RuntimeError(f"RomM catalog returned HTTP {response.status_code}.")
                    buf = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(buf) + len(chunk) > MAX_RESPONSE:
                            raise RuntimeError("RomM catalog response exceeded its size limit; use a smaller page.")
                        buf.extend(chunk)
                    try:
                        return json.loads(buf)
                    except (ValueError, UnicodeError):
                        raise RuntimeError("Unexpected RomM catalog response.") from None
    except (httpx.HTTPError, TimeoutError):
        raise RuntimeError("RomM catalog connection failed; check HTTPS and local connectivity.") from None


def metadata(value, max_length=240, *, basename=False):
    if not isinstance(value, str):
        return None
    if basename:
        value = value.replace("\\", "/").rsplit("/", 1)[-1]
    value = "".join(c for c in value if c.isprintable()).strip()
    return value[:max_length] or None


def summarize(row):
    files = row.get("files")
    files = files if isinstance(files, list) else []
    updates = []
    for item in files:
        if not isinstance(item, dict) or item.get("missing_from_fs") is True:
            continue
        if item.get("category") not in ("update", "dlc", "patch"):
            continue
        filename = metadata(item.get("file_name"), basename=True)
        if filename:
            updates.append({"kind": item["category"], "filename": filename})
    version, revision = metadata(row.get("version"), 64), metadata(row.get("revision"), 64)
    filename = metadata(row.get("fs_name"), basename=True)
    title_id = row.get("title_id")
    if not isinstance(title_id, str) or not re.fullmatch(r"(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{16})", title_id):
        title_id = None
    return {"title": metadata(row.get("name")) or filename, "filename": filename,
            "title_id": title_id, "missing_from_library": row.get("missing_from_fs") is True,
            "version": version, "revision": revision,
            "version_source": "romm_filename_metadata" if version or revision else "unknown",
            "catalogued_add_ons": updates[:MAX_ATTACHMENTS],
            "add_ons_truncated": len(updates) > MAX_ATTACHMENTS}


async def inventory(platform, offset, limit, get=fetch):
    if not isinstance(platform, str) or platform not in PLATFORMS:
        raise ValueError("Choose switch, switch-2, xbox360, win, or snes.")
    if type(offset) is not int or not 0 <= offset <= 10000 or type(limit) is not int or not 1 <= limit <= 40:
        raise ValueError("Offset must be 0-10000 and limit 1-40.")
    catalog = await get("platforms")
    if not isinstance(catalog, list):
        raise RuntimeError("Unexpected RomM platform response.")
    # Match the actual directory, not a provider's metadata or an arbitrary user path.
    ids = sorted({p["id"] for p in catalog if isinstance(p, dict)
                  and isinstance(p.get("fs_slug"), str) and p["fs_slug"] in PLATFORMS[platform]
                  and type(p.get("id")) is int and p["id"] > 0})
    basis = {"platform": platform, "offset": offset, "limit": limit,
             "coverage": "RomM catalog metadata only; not binary verification or installed Thor versions."}
    if not ids:
        return {**basis, "platform_found": False, "total": 0, "next_offset": None, "items": []}
    result = await get("roms", {"platform_ids": ids, "limit": limit, "offset": offset,
                               "with_files": "true", "with_provider_metadata": "false",
                               "with_rom_id_index": "false", "with_char_index": "false",
                               "with_total": "true", "order_by": "name", "order_dir": "asc"})
    if not isinstance(result, dict) or not isinstance(result.get("items"), list):
        raise RuntimeError("Unexpected RomM game catalog response.")
    rows, total = result["items"], result.get("total")
    if (len(rows) > limit or type(total) is not int or total < 0
            or result.get("offset") != offset or result.get("limit") != limit
            or any(not isinstance(row, dict) or type(row.get("platform_id")) is not int
                   or row["platform_id"] not in ids for row in rows)
            or (rows and offset + len(rows) > total) or (not rows and offset < total)):
        raise RuntimeError("RomM returned an inconsistent catalog page.")
    end = offset + len(rows)
    return {**basis, "platform_found": True, "total": total, "items": [summarize(row) for row in rows],
            "next_offset": end if rows and end < total and end <= 10000 else None,
            "offset_limit_reached": end < total and end > 10000}


def register(mcp, get=fetch):
    @mcp.tool
    async def romm_catalog_inventory(platform: Platform, offset: int = 0, limit: int = 20) -> dict:
        """List Switch, Switch 2, Xbox 360, Windows or SNES RomM titles and filename version metadata.

        Read-only. No paths, saves, binaries, downloads, or library scans. An unknown version is
        not a compatibility match. Supply the returned next_offset to page through the catalog.
        """
        return await inventory(platform, offset, limit, get)
