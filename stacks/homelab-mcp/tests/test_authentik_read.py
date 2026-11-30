import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import authentik_read as a


class MCP:
    def __init__(self):
        self.tools = {}

    def tool(self, fn):
        self.tools[fn.__name__] = fn
        return fn


class AuthentikReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_registration_and_projection(self):
        async def get(resource, page, limit):
            self.assertIn(resource, a.RESOURCES)
            self.assertEqual((page, limit), (2, 1))
            return {"pagination": {"count": 20, "next": 3},
                    "results": [{"name": "demo", "pk": 1, "client_secret": "NOPE",
                                 "attributes": {"password": "NOPE"}, "token": "NOPE",
                                 "users": ["NOPE"], "export_url": "NOPE"},
                                {"name": "second"}], "autocomplete": {"secret": "NOPE"}}
        m = MCP()
        a.register(m, get)
        self.assertEqual(set(m.tools), {"authentik_applications", "authentik_providers",
                                       "authentik_groups", "authentik_flows",
                                       "authentik_oauth2_providers", "authentik_scope_mappings",
                                       "authentik_user_verification", "authentik_events"})
        for name in ("authentik_applications", "authentik_providers", "authentik_groups", "authentik_flows"):
            fn = m.tools[name]
            result = await fn(page=2, limit=1)
            self.assertEqual(result["items"], [{"name": "demo", "pk": 1}])
            self.assertTrue(result["possibly_more"])
            self.assertNotIn("NOPE", str(result))
            with self.assertRaises(ValueError):
                await fn(page=0)
            with self.assertRaises(ValueError):
                await fn(limit=101)

    async def test_unknown_resource(self):
        with self.assertRaises(ValueError):
            await a.fetch("../core/tokens/", 1, 1)

    def test_config_fail_closed(self):
        for url in ("", "http://example.test", "https://x.test/api/v3",
                    "https://user:pass@x.test", "https://x.test?key=NOPE",
                    "https://x.test#fragment", "https://x.test:bad"):
            with patch.dict(os.environ, {"AUTHENTIK_URL": url, "AUTHENTIK_API_TOKEN": "dummy"}):
                with self.assertRaises(RuntimeError):
                    a.configuration()
        with patch.dict(os.environ, {"AUTHENTIK_URL": "https://example.test:9000/", "AUTHENTIK_API_TOKEN": "dummy"}):
            self.assertEqual(a.configuration(), ("https://example.test:9000", "dummy"))
        with patch.dict(os.environ, {"AUTHENTIK_URL": "https://example.test", "AUTHENTIK_API_TOKEN": ""}):
            with self.assertRaises(RuntimeError):
                a.configuration()

    def test_malformed_response(self):
        for raw in ([], {"results": []}, {"results": ["bad"], "pagination": {}}):
            with self.assertRaises(RuntimeError):
                a.project("providers", raw, 1, 1)

    async def test_transport(self):
        class HTTPError(Exception):
            pass
        calls = []
        class Client:
            def __init__(self, **kw):
                self.kw = kw
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            async def get(self, url, **kw):
                calls.append((url, self.kw, kw))
                return type("Response", (), {"status_code": 403})()
        from types import SimpleNamespace
        fake = SimpleNamespace(AsyncClient=Client, HTTPError=HTTPError)
        with patch.dict(sys.modules, {"httpx": fake}), patch.dict(os.environ, {
                "AUTHENTIK_URL": "https://example.test", "AUTHENTIK_API_TOKEN": "dummy"}):
            with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
                await a.fetch("providers", 1, 10)
        url, config, request = calls[0]
        self.assertEqual(url, "https://example.test/api/v3/providers/all/")
        self.assertEqual(request["params"], {"page": 1, "page_size": 10})
        self.assertTrue(config["verify"])
        self.assertFalse(config["follow_redirects"])
        self.assertFalse(config["trust_env"])
        self.assertEqual(request["headers"]["Authorization"], "Bearer dummy")

    def test_diagnostic_redaction(self):
        def project(resource, row):
            result = a.project(resource, {"pagination": {}, "results": [row]}, 1, 10)
            self.assertNotIn("NOPE", str(result))
            return result["items"][0]
        ident = "12345678-1234-1234-1234-123456789abc"
        p = project("oauth2_providers", {
            "pk": 3, "client_secret": "NOPE", "client_id": "NOPE",
            "property_mappings": [ident, "NOPE"],
            "include_claims_in_id_token": True,
            "redirect_uris": [
                {"matching_mode": "strict", "url": "https://example.test/login"},
                {"matching_mode": "strict", "url": "https://example.test/?token=NOPE"},
                {"matching_mode": "regex", "url": "NOPE"},
            ]})
        self.assertEqual(p["property_mapping_ids"], [ident])
        self.assertTrue(p["mappings_truncated_or_unrecognized"])
        self.assertEqual(p["redirect_uris"][0]["url"], "https://example.test/login")
        self.assertTrue(p["redirect_uris"][1]["url_omitted"])
        self.assertTrue(p["redirect_uris"][2]["url_omitted"])
        self.assertTrue(p["include_claims_in_id_token"])
        m = project("scope_mappings", {"scope_name": "email", "expression": a._EMAIL_MAPPING})
        self.assertTrue(m["matches_reviewed_email_expression"])
        self.assertFalse(project("scope_mappings", {"expression": "NOPE"})["matches_reviewed_email_expression"])
        for attrs, expected in [
            ({"email_verified_address": "NOPE@example.test", "other": "NOPE"}, True),
            ({"email_verified_address": "wrong@example.test"}, False),
            ({}, False),
            (None, None),
        ]:
            u = project("user_verification", {"pk": 1, "email": "NOPE@example.test", "attributes": attrs})
            self.assertIs(u["verified_address_matches"], expected)
        self.assertEqual(project("events", {"action": "login", "created": "2026-01-01", "context": {"token": "NOPE"}, "user": "NOPE", "client_ip": "NOPE"}), {"action": "login", "created": "2026-01-01"})
