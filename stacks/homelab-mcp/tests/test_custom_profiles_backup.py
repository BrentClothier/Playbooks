import ast
import os
import re
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from datetime import datetime, timezone, timedelta

NAMES = {"_custom_profile_registry", "_custom_profile", "_custom_profile_projection",
         "_custom_profiles", "_custom_preflight", "_custom_create",
         "_archive_timestamp", "_db_archive_evidence"}

class ProfileTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tree = ast.parse((Path(__file__).resolve().parents[1] / "truenas_read.py").read_text())
        nodes = [n for n in tree.body if
                 (isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in NAMES)
                 or (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name)
                     and t.id == "_DB_ARCHIVES" for t in n.targets))]
        self.env = {"os": os, "re": re, "_SEMAPHORE_REV": "a"*40,
                    "_SEMAPHORE_BLOB": "b"*40, "_ROMM_REV": "c"*40,
                    "_ROMM_BLOB": "d"*40, "_ROMM_CONFIRM": "create:romm:"+"c"*40,
                    "_semaphore_profile_preflight": AsyncMock(return_value={"preflight_passed": False}),
                    "_romm_preflight": AsyncMock(return_value={"preflight_passed": True}),
                    "_deploy_semaphore": AsyncMock(), "_deploy_romm": AsyncMock(),
                    "_AUTHENTIK_REV": "e"*40, "_AUTHENTIK_BLOB": "f"*40,
                    "_AUTHENTIK_CONFIRM": "create:authentik:"+"e"*40,
                    "_authentik_preflight": AsyncMock(return_value={"preflight_passed": True}),
                    "_deploy_authentik": AsyncMock(),
                    "_dataset_root_stat": AsyncMock(), "_romm_stat": AsyncMock(return_value=True),
                    "_read": AsyncMock()}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), "<test>", "exec"), self.env)

    async def test_unknown_profile(self):
        with self.assertRaises(ValueError):
            await self.env["_custom_create"]("../arbitrary", "anything")

    async def test_confirmation_and_enablement(self):
        create = self.env["_custom_create"]
        with patch.dict(os.environ, {"TRUENAS_ROMM_DEPLOY_ENABLED": "false"}):
            with self.assertRaises(ValueError):
                await create("romm-migration", self.env["_ROMM_CONFIRM"])
        with patch.dict(os.environ, {"TRUENAS_ROMM_DEPLOY_ENABLED": "true"}):
            with self.assertRaises(ValueError):
                await create("romm-migration", "wrong")
            await create("romm-migration", self.env["_ROMM_CONFIRM"])
        self.env["_deploy_romm"].assert_awaited_once_with(self.env["_ROMM_CONFIRM"])

    async def test_preflight_dispatch(self):
        result = await self.env["_custom_preflight"]("romm-migration")
        self.assertTrue(result["preflight_passed"])
        self.assertEqual(result["revision"], "c"*40)

    async def test_archive_metadata(self):
        stamp = (datetime.now(timezone.utc)-timedelta(hours=1)).strftime("%Y%m%dT%H%M%S%fZ")
        name = "romm-"+stamp+".sql"
        path = "/mnt/Backup/system/romm-db/"+name
        self.env["_read"].side_effect = [[{"name":name,"type":"FILE"}],
            {"realpath":path,"type":"FILE","is_mountpoint":False,
             "uid":0,"mode":0o600,"acl":False,"size":123}]
        result = await self.env["_db_archive_evidence"]("romm")
        self.assertTrue(result["fresh_within_36h"])
        self.assertFalse(result["checksum_verified"])
        self.assertFalse(result["restore_tested"])

    async def test_archive_rejects_unsafe_latest(self):
        stamp = (datetime.now(timezone.utc)-timedelta(hours=1)).strftime("%Y%m%dT%H%M%S%fZ")
        self.env["_read"].side_effect = [[{"name":"romm-"+stamp+".sql","type":"FILE"}],
                                        {"realpath":"/other","type":"FILE"}]
        result = await self.env["_db_archive_evidence"]("romm")
        self.assertFalse(result["archive_metadata_verified"])

    async def test_incomplete_listing(self):
        self.env["_read"].return_value = [{}]*501
        result = await self.env["_db_archive_evidence"]("semaphore")
        self.assertEqual(result["state"], "INVENTORY_INCOMPLETE")

    async def test_unknown_application(self):
        with self.assertRaises(ValueError):
            await self.env["_db_archive_evidence"]("../../etc")
        self.env["_read"].assert_not_called()
