"""Offline tests for the fixed backup profiles."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import truenas_routine_backup as routine
import truenas_snapshot_backup as snapshot


class RoutineTests(unittest.IsolatedAsyncioTestCase):
    async def test_fixed_paths_and_app_names(self):
        for profile, app in (("authentik", "authentik-catalog"), ("mealie", "mealie")):
            for path in (routine.spec(profile), routine.EXTRA_HELPERS[profile]):
                async def read(method, args):
                    if method == "cronjob.query":
                        return [{"id": 4, "enabled": True, "user": "root",
                                 "command": "/usr/bin/python3 -I " + path + " backup"}]
                    item = args[0]
                    return {"realpath": item, "uid": 0, "acl": False,
                            "mode": 0o700, "type": "FILE" if item == path else "DIRECTORY",
                            "is_mountpoint": False, "size": 100}
                with patch.object(routine.tn, "_read", side_effect=read):
                    self.assertEqual(await routine.safe_cron(profile), 4)
            now = datetime.now(timezone.utc).isoformat()
            with patch.object(routine, "load", return_value=None), \
                 patch.object(routine, "safe_cron", AsyncMock(return_value=4)), \
                 patch.object(routine.tn, "_installed_app", AsyncMock(return_value={"state": "RUNNING"})) as installed, \
                 patch.object(routine.tn, "_db_archive_evidence", AsyncMock(return_value={
                     "archive_metadata_verified": True, "latest_archive_utc": now})), \
                 patch.object(routine.tn, "_db_restore_evidence", AsyncMock(return_value={
                     "evidence_metadata_verified": True, "last_success_within_8d": True,
                     "latest_attempt": {"state": "RESTORE_VERIFIED"}})):
                self.assertTrue((await routine.preflight(profile))["preflight_passed"])
                installed.assert_awaited_once_with(app)

    async def test_installed_mealie_cron_exact_path(self):
        path = "/mnt/Backup/system/mealie-backup-runner/mealie_db_backup.py"
        row = {"id": 5, "enabled": True, "user": "root",
               "command": "/usr/bin/python3 " + path + " backup"}
        async def read(method, args):
            if method == "cronjob.query":
                return [row]
            item = args[0]
            return {"realpath": item, "uid": 0, "acl": False,
                    "mode": 0o700, "type": "FILE" if item == path else "DIRECTORY",
                    "is_mountpoint": False, "size": 100}
        with patch.object(routine.tn, "_read", side_effect=read):
            self.assertEqual(await routine.safe_cron("mealie"), 5)
            row["command"] = row["command"].replace("mealie-backup-runner", "mealie-recovery")
            with self.assertRaises(ValueError):
                await routine.safe_cron("mealie")

    async def test_arbitrary_command_rejected(self):
        with patch.object(routine.tn, "_read", AsyncMock(return_value=[
            {"id": 4, "enabled": True, "user": "root",
             "command": "/usr/bin/python3 /tmp/mealie_db_backup.py backup"}])):
            with self.assertRaises(ValueError):
                await routine.safe_cron("mealie")

    def test_default_disabled_and_fixed_names(self):
        with patch.dict("os.environ", {}, clear=True):
            for name in ("semaphore", "romm", "authentik", "mealie"):
                self.assertFalse(routine.enabled(name))
            with self.assertRaises(ValueError):
                routine.spec("../mealie")


def fixture(profile):
    sid, rid, src, dst, recursive, lifetime, unit, retention, hour, minute = snapshot.spec(profile)
    task = {"id": sid, "dataset": src, "enabled": True, "recursive": recursive,
            "exclude": [], "lifetime_value": lifetime, "lifetime_unit": unit,
            "naming_schema": "auto-%Y-%m-%d_%H-%M",
            "schedule": {"hour": hour, "minute": minute, "dom": "*", "month": "*",
                         "dow": "*", "begin": "00:00", "end": "23:59"}}
    rep = {"id": rid, "source_datasets": [src], "target_dataset": dst,
           "enabled": True, "recursive": recursive, "exclude": [],
           "direction": "PUSH", "transport": "LOCAL", "auto": True,
           "periodic_snapshot_tasks": [sid], "schedule": None, "restrict_schedule": None,
           "allow_from_scratch": False, "only_from_scratch": False,
           "retention_policy": retention, "lifetime_value": 30, "lifetime_unit": "DAY"}
    return task, rep


class SnapshotTests(unittest.IsolatedAsyncioTestCase):
    def test_policy_and_negative_checks(self):
        for profile in snapshot.PROFILES:
            task, rep = fixture(profile)
            self.assertEqual(len(snapshot.checked_policy(profile, task, rep)), 64)
            for key, value in (("allow_from_scratch", True), ("target_dataset", "wrong"),
                               ("periodic_snapshot_tasks", [99]), ("exclude", ["other"]),
                               ("schedule", {"hour": "4"}), ("retention_policy", "NONE")):
                with self.assertRaises(ValueError):
                    snapshot.checked_policy(profile, task, {**rep, key: value})
            with self.assertRaises(ValueError):
                snapshot.checked_policy(profile, {**task, "enabled": False}, rep)

    async def test_null_acceptance_fence_and_unknown_no_retry(self):
        plan = {"preflight_passed": True, "confirmation": "confirm", "plan_id": "a" * 64,
                "policy_hash": "b" * 64, "previous_snapshot": "auto-2026-12-20_04-15"}
        with tempfile.TemporaryDirectory() as tmp, patch.object(snapshot, "ROOT", Path(tmp)), \
             patch.object(snapshot, "enabled", return_value=True), \
             patch.object(snapshot.tn, "_write_credentials"), \
             patch.object(snapshot, "preflight", AsyncMock(return_value=plan)), \
             patch.object(snapshot.tn, "_admin_exchange", AsyncMock(return_value=None)) as call:
            out = await snapshot.submit("nvme-appdata", "confirm", True)
            self.assertEqual(out["state"], "ACCEPTED")
            call.assert_awaited_once_with("pool.snapshottask.run", [7])
            with self.assertRaises(ValueError):
                await snapshot.submit("nvme-appdata", "confirm", True)
            call.assert_awaited_once()
        with tempfile.TemporaryDirectory() as tmp, patch.object(snapshot, "ROOT", Path(tmp)), \
             patch.object(snapshot, "enabled", return_value=True), \
             patch.object(snapshot.tn, "_write_credentials"), \
             patch.object(snapshot, "preflight", AsyncMock(return_value=plan)), \
             patch.object(snapshot.tn, "_admin_exchange", AsyncMock(side_effect=RuntimeError("lost"))):
            with self.assertRaises(RuntimeError):
                await snapshot.submit("nvme-appdata", "confirm", True)
            self.assertEqual((await snapshot.status("nvme-appdata"))["state"], "SUBMISSION_UNKNOWN")

    async def test_evidence_requires_each_leaf(self):
        names = ["NVMe/appdata", "NVMe/appdata/audiobookshelf/config"]
        with patch.object(snapshot, "replicated_snapshot", AsyncMock(side_effect=[True, False])) as evidence:
            self.assertFalse(await snapshot.evidence("nvme-appdata", names, "auto-2026-12-21_04-15", 1))
            self.assertEqual(evidence.await_count, 2)

    async def test_disabled_or_not_reviewed_never_submits(self):
        with patch.dict("os.environ", {}, clear=True), \
             patch.object(snapshot.tn, "_admin_exchange", AsyncMock()) as call:
            with self.assertRaises(ValueError):
                await snapshot.submit("personal", "anything", True)
            call.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
