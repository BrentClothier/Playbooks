"""Offline fixed-profile tests; no NAS connections."""
import copy
import unittest
from unittest.mock import AsyncMock, patch

import truenas_abs_nvme as absnv


def fixture():
    def host(path):
        return {"type": "host_path", "host_path_config": {"path": path, "acl_enable": False}}
    return {"run_as": {"user": 1000, "group": 1000}, "storage": {
        **{c: host("/mnt/" + absnv.SOURCE + "/" + c) for c in absnv.LEAVES},
        "additional_storage": [
            {**host(path), "mount_path": mount, "read_only": mount != "/podcasts"}
            for mount, path in absnv.ABS_KEEP.items()]}, "network": {"unchanged": True}}


class ProfileTests(unittest.TestCase):
    def test_exact_path_only(self):
        config = fixture()
        expected = copy.deepcopy(config)
        for child in absnv.LEAVES:
            expected["storage"][child]["host_path_config"]["path"] = "/mnt/" + absnv.TARGET + "/" + child
        self.assertEqual(absnv.revised_config(config), expected)
        self.assertEqual(config, fixture())

    def test_extra_storage_and_acl_block(self):
        for mutate in (
            lambda x: x["storage"]["additional_storage"].append({}),
            lambda x: x["storage"]["config"]["host_path_config"].update(acl_enable=True),
            lambda x: x["storage"]["additional_storage"][1].update(read_only=False),
            lambda x: x["run_as"].update(user=0),
        ):
            config = fixture()
            mutate(config)
            with self.assertRaises(ValueError):
                absnv.revised_config(config)

    def test_fixed_replication(self):
        snap = "before-nvme-abs-20261220T220000123456Z"
        for child in absnv.LEAVES:
            args = absnv.replication_args(child, snap)
            self.assertEqual(args["source_datasets"], [absnv.SOURCE + "/" + child])
            self.assertEqual(args["target_dataset"], absnv.TARGET + "/" + child)
            self.assertFalse(args["allow_from_scratch"])
            self.assertFalse(args["recursive"])
            self.assertTrue(args["only_from_scratch"])
        for child, name in (("podcasts", snap), ("config", "auto-2026-12-20_00-00")):
            with self.assertRaises(ValueError):
                absnv.replication_args(child, name)

    def test_exclusions(self):
        leaves = [absnv.TARGET + "/config", absnv.TARGET + "/metadata"]
        self.assertTrue(absnv.excludes_clear({"exclude": []}, leaves))
        self.assertFalse(absnv.excludes_clear({"exclude": [absnv.TARGET]}, leaves))
        self.assertFalse(absnv.excludes_clear({"exclude": [leaves[0]]}, leaves))
        self.assertFalse(absnv.excludes_clear({}, leaves))

    def test_default_disabled(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(absnv.enabled())
            with self.assertRaises(ValueError):
                absnv.gate("stop", "nvme:audiobookshelf:stop")


class StageTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_prior_receipt_no_switch(self):
        with patch.object(absnv, "gate"), patch.object(absnv, "load", return_value=None), \
             patch.object(absnv, "submit", AsyncMock()) as submit:
            with self.assertRaises(ValueError):
                await absnv.step("switch", "nvme:audiobookshelf:switch", True, True)
            submit.assert_not_awaited()

    async def test_switch_requires_owner_sqlite_review(self):
        cfg = fixture()
        record = {"phase": "COPY_METADATA", "source_hash": absnv.digest(cfg),
                  "target_hash": absnv.digest(absnv.revised_config(cfg))}
        with patch.object(absnv, "gate"), patch.object(absnv, "load", return_value=record), \
             patch.object(absnv, "job_state", AsyncMock(return_value="SUCCESS")), \
             patch.object(absnv, "app_config", AsyncMock(return_value=cfg)), \
             patch.object(absnv, "backup_policy", AsyncMock(return_value=True)), \
             patch.object(absnv, "healthy_pools", AsyncMock(return_value=True)), \
             patch.object(absnv, "parent_ready", AsyncMock(return_value=True)), \
             patch.object(absnv, "submit", AsyncMock()) as submit:
            with self.assertRaises(ValueError):
                await absnv.step("switch", "nvme:audiobookshelf:switch", True, False)
            submit.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
