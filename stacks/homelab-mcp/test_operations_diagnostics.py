import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import homelab_functional as functional
import truenas_operations_diagnostics as ops
import truenas_rolling_update as rolling
import truenas_routine_backup as backup


class OperationsTests(unittest.TestCase):
    def test_mask_preserves_other_effective_permissions(self):
        entries = {("USER_OBJ", -1): 7, ("GROUP_OBJ", -1): 7,
                   ("OTHER", -1): 5, ("USER", 1001): 7,
                   ("GROUP", 1002): 6, ("MASK", -1): 4}
        planned = ops.grant_directory(entries, 1003, 0)
        self.assertEqual(ops.direct_access(planned, 1003, 0), 7)
        for key in entries:
            if key[0] != "MASK":
                self.assertEqual(ops.acl_effective(entries, key), ops.acl_effective(planned, key))
        self.assertEqual(entries[("MASK", -1)], 4)

    def test_owner_and_default_grants(self):
        entries = {("USER_OBJ", -1): 5, ("GROUP_OBJ", -1): 4, ("OTHER", -1): 0}
        owner = ops.grant_directory(entries, 1000, 1000)
        self.assertEqual(owner[("USER_OBJ", -1)], 7)
        self.assertNotIn(("USER", 1000), owner)
        default = ops.grant_directory(entries, 1000)
        self.assertEqual(ops.acl_effective(default, ("GROUP_OBJ", -1)), 4)
        self.assertEqual(ops.acl_effective(default, ("USER", 1000)), 7)

    def test_memory_null_stale_and_duplicate(self):
        row = {"legend": ["time", "available"],
               "data": [[10, None], [20, ops.GUARD - 1], [30, ops.GUARD], [30, ops.GUARD]]}
        summary = ops.sample_summary(row, "available", 0, 200, ops.GUARD)
        self.assertEqual(summary["valid_samples"], 2)
        self.assertEqual(summary["returned_samples"], 4)
        self.assertEqual(summary["samples_below_guard"], 1)
        self.assertIsNone(summary["latest_meets_guard"])
        self.assertIsNone(ops.sample_summary({"data": [[10, None]]}, "available", 0, 20))
        row["data"].append([30, 100])
        with self.assertRaises(ValueError):
            ops.sample_summary(row, "available", 0, 200)


    def test_memory_windows_no_arc_credit_or_missing_data_inference(self):
        samples = {t: ops.GUARD + 1 for t in range(0, 7200, 60)}
        samples[3660] = ops.GUARD - 1
        windows = ops.memory_windows(samples, 0, 7200)
        self.assertEqual(len(windows["full_utc_hours"]), 2)
        self.assertEqual(windows["observed_candidate_hours"], 1)
        first, second = windows["full_utc_hours"]
        self.assertTrue(first["all_reported_samples_meet_guard"])
        self.assertFalse(second["all_reported_samples_meet_guard"])
        self.assertEqual(second["samples_below_guard"], 1)
        self.assertEqual(second["min_reported_bytes"], ops.GUARD - 1)
        self.assertTrue(windows["recent_15_minutes"]["all_reported_samples_meet_guard"])
        for t in (180, 240, 300):
            del samples[t]
        first = ops.memory_windows(samples, 0, 7200)["full_utc_hours"][0]
        self.assertFalse(first["observation_coverage_ok"])
        self.assertIsNone(first["all_reported_samples_meet_guard"])
        self.assertEqual(first["largest_observation_gap_seconds"], 240)

    def test_memory_windows_empty_partial_and_boundary(self):
        self.assertIsNone(ops.memory_windows(None, 0, 7200))
        empty = ops.memory_windows({}, 0, 7200)
        self.assertEqual(empty["observed_candidate_hours"], 0)
        self.assertIsNone(empty["full_utc_hours"][0]["all_reported_samples_meet_guard"])
        self.assertIsNone(empty["recent_15_minutes"]["min_reported_bytes"])
        samples = {t: ops.GUARD for t in range(60, 7260, 60)}
        partial = ops.memory_windows(samples, 60, 7260)
        self.assertEqual(len(partial["full_utc_hours"]), 1)
        self.assertEqual(partial["observed_candidate_hours"], 1)
        self.assertEqual(ops.memory_windows(samples, 60, 600)["observed_candidate_hours"], 0)

    def test_task_order_and_unknown_status(self):
        rows = [{"id": 20, "status": "running"}, {"id": 1, "status": "success"}]
        summary = functional.task_summary(rows)
        self.assertEqual(summary["latest_task_id"], 20)
        self.assertEqual(summary["nonterminal_or_unknown_count"], 1)
        self.assertFalse(summary["complete_idle_verified"])

    def test_runtime_marker_must_match_container_digest_and_age(self):
        cid, config, manifest = "1" * 64, "2" * 64, "3" * 64
        stamp = 1797830000
        spec = rolling.PROFILES["semaphore"]
        name = f"postgres--{cid}--{config}--{manifest}--{stamp}.marker"
        rows = [{"id": "sha256:" + config, "repo_digests": ["postgres@sha256:" + manifest]}]
        _, evidence = rolling.marker_identity(name, {"postgres": cid}, spec, rows, stamp + 10)
        self.assertEqual(evidence["image_config_id"], "sha256:" + config)
        for ids, images, now in [({"postgres": "4" * 64}, rows, stamp),
                                 ({"postgres": cid}, [], stamp),
                                 ({"postgres": cid}, rows, stamp + 901)]:
            with self.assertRaises(ValueError):
                rolling.marker_identity(name, ids, spec, images, now)


class GuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_backup_disabled_and_wrong_confirmation(self):
        with patch.dict(os.environ, {"TRUENAS_ADMIN_ENABLED": "false"}), \
             patch.object(backup.tn, "_admin_exchange", AsyncMock()) as call:
            with self.assertRaises(ValueError):
                await backup.submit("semaphore", "bad", True)
            call.assert_not_awaited()
        with patch.dict(os.environ, {"TRUENAS_ADMIN_ENABLED": "true",
                       "TRUENAS_ROUTINE_BACKUP_PROFILES": "semaphore"}), \
             patch.object(backup.tn, "_write_credentials"), \
             patch.object(backup, "preflight", AsyncMock(return_value={
                 "preflight_passed": True, "confirmation": "expected"})), \
             patch.object(backup.tn, "_admin_exchange", AsyncMock()) as call:
            with self.assertRaises(ValueError):
                await backup.submit("semaphore", "bad", True)
            call.assert_not_awaited()

    async def test_uncertain_backup_keeps_fence(self):
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        plan = {"preflight_passed": True, "confirmation": "expected", "plan_id": "a" * 64,
                "cron_id": 2, "previous_archive_utc": now}
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(backup, "ROOT", Path(tmp)), \
             patch.dict(os.environ, {"TRUENAS_ADMIN_ENABLED": "true",
                       "TRUENAS_ROUTINE_BACKUP_PROFILES": "semaphore"}), \
             patch.object(backup.tn, "_write_credentials"), \
             patch.object(backup, "preflight", AsyncMock(return_value=plan)), \
             patch.object(backup, "safe_cron", AsyncMock(return_value=2)), \
             patch.object(backup.tn, "_admin_exchange", AsyncMock(side_effect=RuntimeError("unknown"))) as call:
            with self.assertRaises(RuntimeError):
                await backup.submit("semaphore", "expected", True)
            row = backup.load("semaphore")
            self.assertEqual(row["state"], "PENDING")
            self.assertIsNone(row["job_id"])
            with self.assertRaises(ValueError):
                await backup.submit("semaphore", "expected", True)
            call.assert_awaited_once()


    async def test_readiness_does_not_add_arc_or_authorize_restore(self):
        now = 7200
        data = [{"name": "memory", "legend": ["time", "available"],
                 "data": [[t, ops.GUARD - 1] for t in range(3600, now, 60)]},
                {"name": "arcsize", "legend": ["time", "size"],
                 "data": [[t, 20 * 1024**3] for t in range(3600, now, 60)]}]
        with patch.object(ops.time, "time", return_value=now), \
             patch.object(ops.tn, "_read", AsyncMock(return_value=data)), \
             patch.object(ops.tn, "_admin_exchange", AsyncMock()) as write:
            result = await ops.memory_readiness(1)
            self.assertEqual(result["restore_guard_bytes"], ops.GUARD)
            self.assertEqual(result["available_memory"]["returned_samples"], 60)
            self.assertEqual(result["arc"]["returned_samples"], 60)
            self.assertFalse(result["available_memory"]["latest_meets_guard"])
            self.assertEqual(result["available_memory_windows"]["observed_candidate_hours"], 0)
            self.assertFalse(result["restore_execution_authorized"])
            write.assert_not_awaited()

    async def test_unknown_migration_and_acl_scope(self):
        with self.assertRaises(ValueError):
            await ops.migration_preview("homelab-mcp")
        with self.assertRaises(ValueError):
            await ops.media_acl_preview("other", 1000)


if __name__ == "__main__":
    unittest.main()
