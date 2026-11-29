import ast
import re
import unittest
from pathlib import Path
from typing import Any

class DummyMCP:
    tool = staticmethod(lambda fn: fn)

class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        source = Path(__file__).resolve().parents[1] / "server.py"
        tree = ast.parse(source.read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
                  and n.name == "portainer_authentik_recovery_inventory")
        self.env = {"mcp": DummyMCP(), "Any": Any, "re": re}
        exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), "exec"), self.env)
        self.stack = {"Name": "authentik", "Type": 2, "EndpointId": 15,
                      "GitConfig": {"URL": "https://github.com/BrentClothier/Playbooks"},
                      "EntryPoint": "stacks/auth/authentik/docker-compose.yml",
                      "Env": [{"name": "AUTHENTIK_VERSION", "value": "2025.8.3"},
                              {"name": "PG_PASSWORD", "value": "DO_NOT_SHARE"}]}
        self.endpoint = {"Id": 15, "Name": "admin-vm01", "Status": 1}
        self.vol = {"Name": "authentik_authentik_postgres", "Driver": "local",
                    "Options": None, "Mountpoint": "/private/DO_NOT_SHARE",
                    "Labels": {"com.docker.compose.project": "authentik",
                               "com.docker.compose.volume": "authentik_postgres"}}
        self.containers = []
        self.images = [{"RepoTags": ["postgres:16"], "Id": "sha256:" + "a"*64,
                        "RepoDigests": ["postgres@sha256:" + "b"*64]}]
        async def get(path, params=None):
            return {"/stacks": [self.stack], "/endpoints": [self.endpoint],
                    "/endpoints/15/docker/volumes": {"Volumes": [self.vol]},
                    "/endpoints/15/docker/containers/json": self.containers,
                    "/endpoints/15/docker/images/json": self.images}[path]
        self.env["_portainer_get_private_json"] = get
        self.run_inventory = self.env[fn.name]

    async def test_safe_projection(self):
        result = await self.run_inventory()
        self.assertEqual(result["configured_release"], "2025.8.3")
        self.assertTrue(result["volumes"][0]["ownership_verified"])
        self.assertFalse(result["volumes"][1]["present"])
        self.assertEqual(len(result["cached_image_candidates"]), 1)
        self.assertNotIn("DO_NOT_SHARE", str(result))

    async def test_active_consumer_and_untrusted_volume(self):
        self.vol["Options"] = {"device": "DO_NOT_SHARE"}
        self.containers = [{"State": "running", "Mounts": [{"Name": self.vol["Name"]}]}]
        result = await self.run_inventory()
        self.assertFalse(result["volumes"][0]["ownership_verified"])
        self.assertEqual(result["volumes"][0]["running_or_unknown_references"], 1)
        self.assertNotIn("DO_NOT_SHARE", str(result))

    async def test_reject_wrong_endpoint(self):
        self.endpoint["Name"] = "other"
        with self.assertRaisesRegex(RuntimeError, "could not be verified"):
            await self.run_inventory()

    async def test_invalid_version_is_not_exposed(self):
        self.stack["Env"][0]["value"] = "DO_NOT_SHARE"
        result = await self.run_inventory()
        self.assertIsNone(result["configured_release"])
        self.assertNotIn("DO_NOT_SHARE", str(result))

    async def test_malformed_mount_inventory_fails_closed(self):
        self.containers = [{"State": "running"}]
        with self.assertRaises(RuntimeError):
            await self.run_inventory()
