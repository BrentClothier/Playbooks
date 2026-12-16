import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import romm_read


class RommInventoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_registered_entrypoint_pages_and_redacts(self):
        calls = []
        class MCP:
            def tool(self, fn):
                self.fn = fn
                return fn

        async def fake(endpoint, params=None):
            calls.append((endpoint, params))
            if endpoint == "platforms":
                return [{"fs_slug": "switch2", "id": 2}, {"fs_slug": "other", "id": 3}]
            return {"items": [{"platform_id": 2, "name": "Test game", "version": "1.2.3",
                               "title_id": "0123456789abcdef", "fs_name": "/secret/Test.nsp",
                               "fs_path": "/secret", "files": [
                                   {"category": "update", "file_name": "Update.nsp", "file_path": "/secret"},
                                   {"category": "dlc", "file_name": "Missing.nsp", "missing_from_fs": True},
                                   {"category": "manual", "file_name": "Guide.pdf"}],
                               "saves": ["secret"]}], "total": 2, "offset": 0, "limit": 1}

        mcp = MCP()
        romm_read.register(mcp, fake)
        result = await mcp.fn("switch-2", 0, 1)
        self.assertEqual(calls[1][1]["platform_ids"], [2])
        self.assertEqual(result["next_offset"], 1)
        self.assertEqual(result["items"][0]["title_id"], "0123456789abcdef")
        self.assertEqual(result["items"][0]["filename"], "Test.nsp")
        self.assertEqual(result["items"][0]["version_source"], "romm_filename_metadata")
        self.assertEqual(result["items"][0]["catalogued_add_ons"], [{"kind": "update", "filename": "Update.nsp"}])
        self.assertNotIn("secret", repr(result))

    async def test_invalid_scope_and_page_are_rejected_before_io(self):
        async def no_io(*args):
            self.fail("network should not be called")
        for args in (("../win", 0, 1), ("wii", 0, 1), ("win", -1, 1), ("win", 0, 41)):
            with self.assertRaises(ValueError):
                await romm_read.inventory(*args, get=no_io)

    async def test_windows_xbox360_and_snes_use_exact_folders_and_leave_version_unknown(self):
        for platform in ("win", "xbox360", "snes"):
            async def fake(endpoint, params=None):
                if endpoint == "platforms":
                    return [{"fs_slug": platform, "id": 7}, {"fs_slug": "xbox", "slug": platform, "id": 9}]
                self.assertEqual(params["platform_ids"], [7])
                return {"items": [{"platform_id": 7, "fs_name": "Test.zip"}], "total": 1, "offset": 0, "limit": 1}
            result = await romm_read.inventory(platform, 0, 1, fake)
            self.assertEqual(result["items"][0]["version_source"], "unknown")
            self.assertIsNone(result["items"][0]["version"])
            self.assertIsNone(result["next_offset"])

    async def test_unrelated_rows_do_not_leak_from_upstream(self):
        async def fake(endpoint, params=None):
            if endpoint == "platforms":
                return [{"fs_slug": "switch", "id": 3}]
            return {"items": [{"platform_id": 4, "name": "private"}], "total": 1, "offset": 0, "limit": 1}
        with self.assertRaisesRegex(RuntimeError, "inconsistent catalog page"):
            await romm_read.inventory("switch", 0, 1, fake)

    async def test_transport_is_get_only_and_does_not_follow_redirects(self):
        original = httpx.AsyncClient
        def handler(request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(str(request.url), "https://romm.example.test/api/platforms")
            self.assertTrue(request.headers["authorization"].startswith("Bearer rmm_"))
            return httpx.Response(302, headers={"Location": "https://other.example.test/"})
        def client(**kwargs):
            self.assertTrue(kwargs["verify"])
            self.assertFalse(kwargs["trust_env"])
            self.assertFalse(kwargs["follow_redirects"])
            return original(transport=httpx.MockTransport(handler), **kwargs)
        with patch.dict(os.environ, {"ROMM_CATALOG_URL": "https://romm.example.test",
                                     "ROMM_CATALOG_TOKEN": "rmm_" + "a" * 64}), patch.object(httpx, "AsyncClient", client):
            with self.assertRaisesRegex(RuntimeError, "HTTP 302"):
                await romm_read.fetch("platforms")
            with self.assertRaises(ValueError):
                await romm_read.fetch("roms/1/contents")
