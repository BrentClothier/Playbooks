"""Optional Authentik metadata-only integration; no mutations or generic proxy."""
import os
from urllib.parse import urlsplit

RESOURCES = {
    "applications": ("/api/v3/core/applications/", ("pk", "name", "slug", "group", "provider", "policy_engine_mode")),
    "providers": ("/api/v3/providers/all/", ("pk", "name", "meta_model_name", "assigned_application_slug", "authentication_flow", "authorization_flow", "invalidation_flow")),
    "groups": ("/api/v3/core/groups/", ("pk", "name", "is_superuser")),
    "flows": ("/api/v3/flows/instances/", ("pk", "name", "slug", "designation", "authentication")),
}


def configuration():
    origin = os.getenv("AUTHENTIK_URL", "").rstrip("/")
    token = os.getenv("AUTHENTIK_API_TOKEN", "")
    if not origin or not token:
        raise RuntimeError("Authentik read integration is not configured.")
    try:
        parsed = urlsplit(origin)
        port = parsed.port
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.path or parsed.query or parsed.fragment
                or any(c.isspace() or c == chr(92) for c in origin)
                or any(c.isspace() for c in token)):
            raise ValueError()
    except ValueError:
        raise RuntimeError("Authentik requires a verified HTTPS origin and valid token.") from None
    return origin, token


def validate_page(page, limit):
    if type(page) is not int or not 1 <= page <= 1000 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Page must be 1-1000 and limit 1-100.")


async def fetch(resource, page, limit):
    if resource not in RESOURCES:
        raise ValueError("Unsupported Authentik resource.")
    validate_page(page, limit)
    origin, token = configuration()
    import httpx
    try:
        async with httpx.AsyncClient(verify=True, follow_redirects=False,
                                     trust_env=False, timeout=20.0) as client:
            response = await client.get(origin + RESOURCES[resource][0],
                headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
                params={"page": page, "page_size": limit})
            if response.status_code != 200:
                raise RuntimeError("Authentik API returned HTTP " + str(response.status_code) + ".")
            try:
                return response.json()
            except ValueError:
                raise RuntimeError("Unexpected Authentik response.") from None
    except httpx.HTTPError:
        raise RuntimeError("Authentik connection failed; check HTTPS, DNS and connectivity.") from None


def project(resource, raw, page, limit):
    validate_page(page, limit)
    if resource not in RESOURCES:
        raise ValueError("Unsupported Authentik resource.")
    if not isinstance(raw, dict) or not isinstance(raw.get("results"), list) or not isinstance(raw.get("pagination"), dict):
        raise RuntimeError("Unexpected Authentik page.")
    rows = raw["results"]
    fields = RESOURCES[resource][1]
    items = []
    for row in rows[:limit]:
        if not isinstance(row, dict):
            raise RuntimeError("Unexpected Authentik object.")
        items.append({k: (v[:256] if isinstance(v, str) else v)
                      for k in fields if k in row and
                      ((v := row[k]) is None or type(v) in (str, int, bool))})
    count = raw["pagination"].get("count")
    next_page = raw["pagination"].get("next")
    return {"resource": resource, "items": items, "page": page, "returned": len(items),
            "count": count if type(count) is int and count >= 0 else None,
            "possibly_more": len(rows) > limit or (type(next_page) is int and next_page > page),
            "coverage": "Metadata visible to the dedicated account; not proof of complete inventory or working access policies."}


def register(mcp, get=fetch):
    async def read(resource, page, limit):
        validate_page(page, limit)
        return project(resource, await get(resource, page, limit), page, limit)

    @mcp.tool
    async def authentik_applications(page: int = 1, limit: int = 50) -> dict:
        """List visible Authentik applications and provider references; no credentials."""
        return await read("applications", page, limit)

    @mcp.tool
    async def authentik_providers(page: int = 1, limit: int = 50) -> dict:
        """List generic provider metadata; never returns protocol secrets or configuration."""
        return await read("providers", page, limit)

    @mcp.tool
    async def authentik_groups(page: int = 1, limit: int = 50) -> dict:
        """List visible group metadata without membership or user records."""
        return await read("groups", page, limit)

    @mcp.tool
    async def authentik_flows(page: int = 1, limit: int = 50) -> dict:
        """List flow metadata without stages, bindings, expressions or exports."""
        return await read("flows", page, limit)
