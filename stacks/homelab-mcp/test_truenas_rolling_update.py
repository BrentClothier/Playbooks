"""Offline unit tests for the fixed rolling-image diagnostic."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import truenas_rolling_update as rolling

D1 = "sha256:" + "1" * 64
D2 = "sha256:" + "2" * 64


class RollingImageTests(unittest.TestCase):
    def test_cache_matches_exact_tag_not_old_version(self):
        rows = [
            {"id": D1, "repo_tags": ["postgres:16.16-trixie"],
             "repo_digests": ["postgres@" + D1], "update_available": True},
            {"id": D2, "repo_tags": ["docker.io/library/postgres:16-trixie"],
             "repo_digests": ["docker.io/library/postgres@" + D2], "update_available": False},
        ]
        self.assertEqual(rolling.cached_image(rows, "library/postgres", "16-trixie"),
                         {"image_config_id": D2, "repo_digests": [D2], "update_flag": False})
        self.assertIsNone(rolling.cached_image(rows + [rows[1]], "library/postgres", "16-trixie"))

    def test_platform_index_rejects_ambiguous_or_wrong_platform(self):
        amd = {"platform": {"architecture": "amd64", "os": "linux"}, "digest": D1}
        arm = {"platform": {"architecture": "arm64", "os": "linux"}, "digest": D2}
        self.assertEqual(rolling.platform_descriptor({"manifests": [amd, arm]}), D1)
        for rows in ([arm], [amd, amd], []):
            with self.assertRaises(ValueError):
                rolling.platform_descriptor({"manifests": rows})

    def test_runtime_refs_require_exact_services(self):
        spec = rolling.PROFILES["semaphore"]
        app = {"custom_app": True, "state": "RUNNING", "active_workloads": {
            "container_details": [
                {"service_name": "postgres", "image": "postgres:16-trixie", "state": "running"},
                {"service_name": "semaphore", "image": "semaphoreui/semaphore:latest", "state": "running"},
            ]}}
        self.assertEqual(set(rolling.runtime_refs(app, spec)), {"postgres", "semaphore"})
        row = app["active_workloads"]["container_details"][0]
        row["image"] = "docker.io/library/postgres:16-trixie@" + D1
        self.assertEqual(rolling.runtime_refs(app, spec)["postgres"], "postgres:16-trixie@" + D1)
        for bad in ("postgres:17", "postgres:16-trixie@sha256:bad",
                    "other/postgres:16-trixie@" + D1):
            row["image"] = bad
            with self.assertRaises(ValueError):
                rolling.runtime_refs(app, spec)

    def test_reject_unapproved_registry_or_profile(self):
        with self.assertRaises(ValueError):
            asyncio.run(rolling.registry_candidate("library/postgres", "17"))
        with self.assertRaises(ValueError):
            asyncio.run(rolling.preflight("homelab-mcp"))


class PreflightTests(unittest.IsolatedAsyncioTestCase):
    async def test_preflight_never_authorizes_execution(self):
        app = {"custom_app": True, "state": "RUNNING", "active_workloads": {
            "container_details": [
                {"service_name": "postgres", "image": "postgres:16-trixie", "state": "running"},
                {"service_name": "semaphore", "image": "semaphoreui/semaphore:latest", "state": "running"},
            ]}}
        archive = {"archive_metadata_verified": True, "fresh_within_36h": True}
        restore = {"evidence_metadata_verified": True, "last_success_within_8d": True,
                   "latest_attempt": {"state": "RESTORE_VERIFIED"}}
        candidate = {"image_config_id": D2}
        with patch.object(rolling.tn, "_installed_app", AsyncMock(return_value=app)), \
             patch.object(rolling.tn, "_read", AsyncMock(return_value=[])), \
             patch.object(rolling.tn, "_db_archive_evidence", AsyncMock(return_value=archive)), \
             patch.object(rolling.tn, "_db_restore_evidence", AsyncMock(return_value=restore)), \
             patch.object(rolling, "replication_evidence", AsyncMock(return_value=True)), \
             patch.object(rolling, "registry_candidate", AsyncMock(return_value=candidate)):
            result = await rolling.preflight("semaphore")
        self.assertTrue(result["fresh_archive"])
        self.assertTrue(result["latest_restore_verified"])
        self.assertTrue(result["recent_matching_replica_snapshots"])
        self.assertFalse(result["execution_ready"])
        self.assertTrue(all(not i["running_image_id_verified"] for i in result["images"]))


if __name__ == "__main__":
    unittest.main()
