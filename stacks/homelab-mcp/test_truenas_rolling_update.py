"""Offline unit tests for the fixed rolling-image diagnostic."""
import asyncio
import copy
import tempfile
import unittest
from pathlib import Path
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



D3 = "sha256:" + "3" * 64
D4 = "sha256:" + "4" * 64


def pilot_fixture():
    refs = {"semaphore": "semaphoreui/semaphore:latest@" + D1,
            "postgres": "postgres:16-trixie@" + D2,
            "prepare": "semaphoreui/semaphore:v2.20.23@" + D4}
    before = {"services": {key: {"image": ref} for key, ref in refs.items()}}
    before["services"]["semaphore"]["environment"] = {"PRIVATE": "do-not-return"}
    after = copy.deepcopy(before)
    after["services"]["semaphore"]["image"] = "semaphoreui/semaphore:latest@" + D3
    mounts = {"semaphore": (rolling.EXEC_LEAVES[0], "/persistent"),
              "prepare": (rolling.EXEC_LEAVES[0], "/persistent"),
              "postgres": (rolling.EXEC_LEAVES[1], "/var/lib/postgresql/data")}
    ids = {"semaphore": "a" * 64, "postgres": "b" * 64}
    app = {"id": "semaphore", "custom_app": True, "state": "RUNNING", "config": before,
           "active_workloads": {"container_details": [
               {"service_name": key, "id": ids.get(key, "c" * 64), "image": ref,
                "state": "exited" if key == "prepare" else "running",
                "volume_mounts": [{"source": "/mnt/" + mounts[key][0],
                                   "destination": mounts[key][1], "type": "bind"}]}
               for key, ref in refs.items()]}}
    images = {"semaphore": {"running_identity": {"image_config_id": D1},
                            "registry_candidate": {"image_config_id": D3}},
              "postgres": {"running_identity": {"image_config_id": D2}}}
    private = {"before": before, "after": after, "images": images,
               "container_ids": ids, "app": app}
    backup = {"job_id": 42, "state": "COMPLETE", "new_archive_utc": rolling.tn._utc_now().isoformat()}
    snapshots = [[ds + "@before-rolling-semaphore-42", i + 1, 1900000000]
                 for i, ds in enumerate(rolling.EXEC_LEAVES)]
    preview = {"image_changes": [{"service": "semaphore", "before": refs["semaphore"],
                                 "after": after["services"]["semaphore"]["image"]}],
               "plan_id": "f" * 64, "blockers": []}
    return preview, private, backup, snapshots


class ExecutionPilotTests(unittest.IsolatedAsyncioTestCase):
    def test_disabled_and_fixed_scope(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(rolling.exec_enabled("semaphore"))
            for name in ("romm", "homelab-mcp", "../semaphore", "postgres"):
                with self.assertRaises(ValueError):
                    rolling.exec_enabled(name)
        with self.assertRaises(ValueError):
            rolling.exec_path("../bad")

    def test_exact_app_image_only_and_mounts(self):
        _, private, _, _ = pilot_fixture()
        prepare = rolling.exact_pilot_config(private)
        rolling.exact_runtime_mounts(private["app"], prepare)
        changed = copy.deepcopy(private)
        changed["after"]["services"]["postgres"]["image"] = "postgres:16-trixie@" + D3
        with self.assertRaises(ValueError):
            rolling.exact_pilot_config(changed)
        changed = copy.deepcopy(private)
        changed["after"]["services"]["semaphore"]["environment"]["PRIVATE"] = "changed"
        with self.assertRaises(ValueError):
            rolling.exact_pilot_config(changed)
        changed = copy.deepcopy(private)
        changed["app"]["active_workloads"]["container_details"][0]["volume_mounts"][0]["source"] = "/mnt/Other"
        with self.assertRaises(ValueError):
            rolling.exact_runtime_mounts(changed["app"], prepare)

    async def test_missing_review_never_submits(self):
        with patch.dict("os.environ", {"TRUENAS_ADMIN_ENABLED": "true",
                        "TRUENAS_ROLLING_SEMAPHORE_ENABLED": "true"}, clear=True), \
             patch.object(rolling.tn, "_admin_exchange", AsyncMock()) as write:
            with self.assertRaises(ValueError):
                await rolling.execute("semaphore", "wrong", release_reviewed=True)
            write.assert_not_awaited()

    async def test_no_plan_and_missing_recovery_fail_closed(self):
        preview, private, backup, _ = pilot_fixture()
        with patch.object(rolling, "_private_plan", AsyncMock(return_value=(preview, None))), \
             patch.object(rolling, "tracked_backup", AsyncMock(return_value=backup)):
            result, ctx = await rolling.execution_context("semaphore")
            self.assertFalse(result["plan_available"])
            self.assertIsNone(ctx)
        with patch.object(rolling, "_private_plan", AsyncMock(return_value=(preview, private))), \
             patch.object(rolling, "tracked_backup", AsyncMock(return_value=backup)), \
             patch.object(rolling, "cold_points", AsyncMock(side_effect=ValueError)):
            result, ctx = await rolling.execution_context("semaphore")
            self.assertFalse(result["plan_available"])
            self.assertIsNone(ctx)

    async def test_submission_fenced_and_private(self):
        preview, private, backup, snapshots = pilot_fixture()
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(rolling, "EXEC_ROOT", Path(tmp)), \
             patch.dict("os.environ", {"TRUENAS_ADMIN_ENABLED": "true",
                        "TRUENAS_ROLLING_SEMAPHORE_ENABLED": "true"}, clear=True), \
             patch.object(rolling, "_private_plan", AsyncMock(return_value=(preview, private))), \
             patch.object(rolling, "tracked_backup", AsyncMock(return_value=backup)), \
             patch.object(rolling, "cold_points", AsyncMock(return_value=snapshots)), \
             patch.object(rolling.tn, "_read", AsyncMock(return_value=[private["app"]])), \
             patch.object(rolling.tn, "_write_credentials"):
            result, _ = await rolling.execution_context("semaphore")
            self.assertTrue(result["plan_available"])
            self.assertNotIn("do-not-return", str(result))
            plan_id = result["plan_id"]
            async def submit(method, params):
                row = rolling.exec_load(plan_id)
                self.assertEqual(row["state"], "PENDING")
                self.assertIsNone(row["job_id"])
                self.assertNotIn("do-not-return", str(row))
                self.assertEqual(method, "app.update")
                self.assertEqual(params, ["semaphore", {"custom_compose_config": private["after"]}])
                return 101
            with patch.object(rolling.tn, "_admin_exchange", AsyncMock(side_effect=submit)) as write:
                with self.assertRaises(ValueError):
                    await rolling.execute("semaphore", "wrong", True, True)
                write.assert_not_awaited()
                submitted = await rolling.execute("semaphore", result["confirmation"], True, True)
                self.assertEqual(submitted["job_id"], 101)
                self.assertFalse(rolling.prior_clear(42))
                with self.assertRaises(ValueError):
                    await rolling.execute("semaphore", result["confirmation"], True, True)
                write.assert_awaited_once()
            with patch.object(rolling, "exec_job", AsyncMock(return_value="SUCCESS")), \
                 patch.object(rolling, "target_verified", AsyncMock(return_value=False)):
                status = await rolling._exec_status("semaphore", plan_id)
                self.assertEqual(status["state"], "SUCCESS")
                self.assertFalse(status["runtime_verified"])
            with patch.object(rolling, "target_verified", AsyncMock(return_value=True)):
                status = await rolling._exec_status("semaphore", plan_id)
                self.assertEqual(status["state"], "VERIFIED")
                with self.assertRaises(ValueError):
                    await rolling.finish("semaphore", plan_id, "finish:semaphore:" + plan_id, True)
                post = {**backup, "job_id": 43, "submitted_at": rolling.tn._utc_now().isoformat(),
                        "new_archive_utc": rolling.tn._utc_now().isoformat()}
                with patch.object(rolling, "tracked_backup", AsyncMock(return_value=post)):
                    done = await rolling.finish("semaphore", plan_id, "finish:semaphore:" + plan_id, True)
                    self.assertEqual(done["state"], "COMPLETE")
                self.assertTrue(rolling.prior_clear(44))
                self.assertFalse(rolling.prior_clear(42))

    async def test_ambiguous_write_fences_future_attempts(self):
        preview, private, backup, snapshots = pilot_fixture()
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(rolling, "EXEC_ROOT", Path(tmp)), \
             patch.dict("os.environ", {"TRUENAS_ADMIN_ENABLED": "true",
                        "TRUENAS_ROLLING_SEMAPHORE_ENABLED": "true"}, clear=True), \
             patch.object(rolling, "_private_plan", AsyncMock(return_value=(preview, private))), \
             patch.object(rolling, "tracked_backup", AsyncMock(return_value=backup)), \
             patch.object(rolling, "cold_points", AsyncMock(return_value=snapshots)), \
             patch.object(rolling.tn, "_read", AsyncMock(return_value=[private["app"]])), \
             patch.object(rolling.tn, "_write_credentials"), \
             patch.object(rolling.tn, "_admin_exchange", AsyncMock(side_effect=RuntimeError)) as write:
            result, _ = await rolling.execution_context("semaphore")
            with self.assertRaises(RuntimeError):
                await rolling.execute("semaphore", result["confirmation"], True, True)
            self.assertFalse(rolling.prior_clear(99))
            status = await rolling._exec_status("semaphore", result["plan_id"])
            self.assertEqual(status["state"], "SUBMISSION_UNKNOWN")
            with self.assertRaises(ValueError):
                await rolling.execute("semaphore", result["confirmation"], True, True)
            write.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
