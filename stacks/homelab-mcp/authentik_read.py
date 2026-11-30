"""Optional Authentik metadata-only integration; no mutations or generic proxy."""
import os
import uuid
from urllib.parse import urlsplit

RESOURCES = {
    "applications": ("/api/v3/core/applications/", ("pk", "name", "slug", "group", "provider", "policy_engine_mode")),
    "providers": ("/api/v3/providers/all/", ("pk", "name", "meta_model_name", "assigned_application_slug", "authentication_flow", "authorization_flow", "invalidation_flow")),
    "groups": ("/api/v3/core/groups/", ("pk", "name", "is_superuser")),
    "oauth2_providers": ("/api/v3/providers/oauth2/", ("pk", "name", "assigned_application_slug", "client_type", "sub_mode", "issuer_mode", "include_claims_in_id_token")),
    "scope_mappings": ("/api/v3/propertymappings/provider/scope/", ("pk", "name", "scope_name", "managed")),
    "user_verification": ("/api/v3/core/users/", ("pk", "username", "is_active", "type")),
    "events": ("/api/v3/events/events/", ("action", "created")),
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


# Compare only the known administrator-controlled address-specific mapping.
# Never return arbitrary Python expressions or evaluate them here.
_EMAIL_MAPPING = """email = request.user.email
verified_address = request.user.attributes.get("email_verified_address")
return {
    "email": email,
    "email_verified": bool(email and verified_address == email),
}"""


def _mapping_id(value):
    if isinstance(value, str):
        try:
            return str(uuid.UUID(value))
        except ValueError:
            pass
    return None


def _redirect(value):
    if not isinstance(value, dict):
        return None
    url = value.get("url")
    mode = value.get("matching_mode")
    if not isinstance(url, str) or len(url) > 512 or mode != "strict":
        return {"matching_mode": "regex_or_unknown", "url_omitted": True}
    try:
        p = urlsplit(url)
        if (p.scheme not in ("https", "http") or not p.hostname or p.username is not None
                or p.password is not None or p.query or p.fragment
                or any(c.isspace() or c == chr(92) for c in url)):
            return {"matching_mode": "strict", "url_omitted": True}
        return {"matching_mode": "strict", "url": url}
    except ValueError:
        return {"matching_mode": "strict", "url_omitted": True}


def _diagnostic_fields(resource, row, item):
    if resource == "oauth2_providers":
        ids = row.get("property_mappings")
        if isinstance(ids, list):
            item["property_mapping_ids"] = [v for x in ids[:100] if (v := _mapping_id(x))]
            item["mappings_truncated_or_unrecognized"] = len(item["property_mapping_ids"]) != len(ids)
        redirects = row.get("redirect_uris")
        if isinstance(redirects, list):
            item["redirect_uris"] = [v for x in redirects[:50] if (v := _redirect(x))]
            item["redirects_truncated_or_unrecognized"] = len(item["redirect_uris"]) != len(redirects)
    elif resource == "scope_mappings":
        expression = row.get("expression")
        if isinstance(expression, str):
            normalize = lambda x: "\n".join(line.strip() for line in x.splitlines() if line.strip())
            item["matches_reviewed_email_expression"] = normalize(expression) == normalize(_EMAIL_MAPPING)
    elif resource == "user_verification":
        email = row.get("email")
        attrs = row.get("attributes")
        item["email_present"] = bool(email) if isinstance(email, str) else None
        if isinstance(attrs, dict) and isinstance(email, str):
            verified = attrs.get("email_verified_address")
            item["verification_attribute_present"] = "email_verified_address" in attrs
            item["verified_address_matches"] = bool(email and isinstance(verified, str) and verified == email)
        else:
            item["verification_attribute_present"] = None
            item["verified_address_matches"] = None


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
        item = {k: (v[:256] if isinstance(v, str) else v)
                for k in fields if k in row and
                ((v := row[k]) is None or type(v) in (str, int, bool))}
        _diagnostic_fields(resource, row, item)
        items.append(item)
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

    @mcp.tool
    async def authentik_oauth2_providers(page: int = 1, limit: int = 50) -> dict:
        """Read OAuth2 provider scope references, safe strict redirect URLs and claim options; no client credentials."""
        return await read("oauth2_providers", page, limit)

    @mcp.tool
    async def authentik_scope_mappings(page: int = 1, limit: int = 50) -> dict:
        """Read scope mapping names and whether the expression matches the reviewed email mapping; no raw expressions."""
        return await read("scope_mappings", page, limit)

    @mcp.tool
    async def authentik_user_verification(page: int = 1, limit: int = 50) -> dict:
        """Read username, account state and email verification match booleans; no email addresses or raw attributes."""
        return await read("user_verification", page, limit)

    @mcp.tool
    async def authentik_events(page: int = 1, limit: int = 50) -> dict:
        """Read bounded event action and creation timestamps only; no raw event context, user details, IPs or tokens."""
        return await read("events", page, limit)
