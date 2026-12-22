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
    if profile == snapshot.SATA:
        rep["schedule"] = dict(snapshot.SATA_REPLICATION_SCHEDULE)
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



    def test_sata_policy_exact_schedule_and_opt_in(self):
        profile = snapshot.SATA
        self.assertEqual(snapshot.spec(profile)[:4], (3, 1, "USB_Storage_Space/appdata", "Backup/appdata"))
        task, rep = fixture(profile)
        self.assertEqual(len(snapshot.checked_policy(profile, task, rep)), 64)
        for changed in (dict(rep, schedule=None), dict(rep, lifetime_value=14),
                        dict(rep, schedule=dict(rep["schedule"], hour="5"))):
            with self.assertRaises(ValueError):
                snapshot.checked_policy(profile, task, changed)
        with patch.dict("os.environ", {"TRUENAS_ADMIN_ENABLED": "true",
                         "TRUENAS_SNAPSHOT_BACKUP_PROFILES": "nvme-appdata,personal"}, clear=True):
            self.assertFalse(snapshot.enabled(profile))

    async def test_sata_replication_requires_exact_second_confirmation_and_fence(self):
        now = datetime.now(timezone.utc).isoformat()
        row = {"profile": snapshot.SATA, "state": "ACCEPTED", "submitted_at": now,
               "previous_snapshot": "auto-2026-12-21_18-46", "plan_id": "a"*64,
               "policy_hash": "b"*64}
        plan = {"snapshot": "auto-2026-12-21_19-00", "replication_plan_id": "c"*64,
                "replication_confirmation": "snapshot-replicate:sata-appdata:"+"c"*64,
                "_source_points": [["src", 1, 2]]}
        with tempfile.TemporaryDirectory() as tmp, patch.object(snapshot, "ROOT", Path(tmp)), \
             patch.object(snapshot, "enabled", return_value=True), \
             patch.object(snapshot, "policy", AsyncMock(return_value=({}, {}, "b"*64, []))), \
             patch.object(snapshot, "sata_replication_plan", AsyncMock(return_value=plan)), \
             patch.object(snapshot.tn, "_write_credentials"), \
             patch.object(snapshot.tn, "_admin_exchange", AsyncMock(return_value=123)) as call:
            snapshot.save(snapshot.path_for(snapshot.SATA), row, initial=True)
            for profile, confirmation, reviewed in (
                    ("personal", plan["replication_confirmation"], True),
                    (snapshot.SATA, "wrong", True),
                    (snapshot.SATA, plan["replication_confirmation"], False)):
                with self.assertRaises(ValueError):
                    await snapshot.replicate(profile, confirmation, reviewed)
            call.assert_not_awaited()
            result = await snapshot.replicate(snapshot.SATA, plan["replication_confirmation"], True)
            self.assertEqual(result["replication_job_id"], 123)
            self.assertFalse(result["replication_verified"])
            call.assert_awaited_once_with("replication.run", [1])
            with self.assertRaises(ValueError):
                await snapshot.replicate(snapshot.SATA, plan["replication_confirmation"], True)
            call.assert_awaited_once()

    async def test_sata_unknown_submission_never_replayed(self):
        now = datetime.now(timezone.utc).isoformat()
        row = {"profile": snapshot.SATA, "state": "ACCEPTED", "submitted_at": now,
               "previous_snapshot": "auto-2026-12-21_18-46", "plan_id": "a"*64,
               "policy_hash": "b"*64}
        plan = {"snapshot": "auto-2026-12-21_19-00", "replication_plan_id": "c"*64,
                "replication_confirmation": "confirm", "_source_points": [["src", 1, 2]]}
        with tempfile.TemporaryDirectory() as tmp, patch.object(snapshot, "ROOT", Path(tmp)), \
             patch.object(snapshot, "enabled", return_value=True), \
             patch.object(snapshot, "policy", AsyncMock(return_value=({}, {}, "b"*64, []))), \
             patch.object(snapshot, "sata_replication_plan", AsyncMock(return_value=plan)), \
             patch.object(snapshot.tn, "_write_credentials"), \
             patch.object(snapshot.tn, "_admin_exchange", AsyncMock(side_effect=RuntimeError)) as call:
            snapshot.save(snapshot.path_for(snapshot.SATA), row, initial=True)
            with self.assertRaises(RuntimeError):
                await snapshot.replicate(snapshot.SATA, "confirm", True)
            self.assertEqual((await snapshot.status(snapshot.SATA))["state"],
                             "REPLICATION_SUBMISSION_UNKNOWN")
            with self.assertRaises(ValueError):
                await snapshot.replicate(snapshot.SATA, "confirm", True)
            call.assert_awaited_once()

    async def test_sata_plan_requires_new_all_leaf_points_and_idle_jobs(self):
        task, rep = fixture(snapshot.SATA)
        src = snapshot.spec(snapshot.SATA)[2]
        old, new = "auto-2026-12-21_18-46", "auto-2026-12-21_19-00"
        task["state"] = {"state": "FINISHED", "last_snapshot": src + "@" + new}
        rep["state"] = {"state": "FINISHED", "last_snapshot": src + "/romm@" + old}
        row = {"state": "ACCEPTED", "previous_snapshot": old, "plan_id": "a"*64,
               "policy_hash": "b"*64, "submitted_at": datetime.now(timezone.utc).isoformat()}
        names = [src, src + "/romm"]
        with patch.object(snapshot, "evidence", AsyncMock(return_value=True)), \
             patch.object(snapshot, "visible_maintenance_clear", AsyncMock(return_value=False)), \
             patch.object(snapshot, "sata_source_points", AsyncMock()) as points:
            self.assertIsNone(await snapshot.sata_replication_plan(row, task, rep, "b"*64, names))
            points.assert_not_awaited()
        with patch.object(snapshot, "evidence", AsyncMock(return_value=True)), \
             patch.object(snapshot, "visible_maintenance_clear", AsyncMock(return_value=True)), \
             patch.object(snapshot, "sata_source_points", AsyncMock(return_value=[[x, 1, 2] for x in names])):
            plan = await snapshot.sata_replication_plan(row, task, rep, "b"*64, names)
            self.assertEqual(plan["snapshot"], new)
            self.assertIsNone(await snapshot.sata_replication_plan(row, task, rep, "d"*64, names))

    async def test_sata_completion_requires_job_and_matching_replicas(self):
        now = datetime.now(timezone.utc).isoformat()
        row = {"profile": snapshot.SATA, "state": "REPLICATION_SUBMITTED",
               "submitted_at": now, "previous_snapshot": "auto-2026-12-21_18-46",
               "plan_id": "a"*64, "policy_hash": "b"*64,
               "snapshot": "auto-2026-12-21_19-00", "replication_submitted_at": now,
               "replication_plan_id": "c"*64, "replication_job_id": 123,
               "source_points": [["src", 1, 2]]}
        with tempfile.TemporaryDirectory() as tmp, patch.object(snapshot, "ROOT", Path(tmp)), \
             patch.object(snapshot, "sata_job_state", AsyncMock(return_value="SUCCESS")), \
             patch.object(snapshot, "policy", AsyncMock(return_value=({}, {}, "b"*64, ["src"]))), \
             patch.object(snapshot, "last_snapshot", return_value=row["snapshot"]), \
             patch.object(snapshot, "sata_source_points", AsyncMock(return_value=row["source_points"])), \
             patch.object(snapshot, "evidence", AsyncMock(side_effect=[False, True])):
            snapshot.save(snapshot.path_for(snapshot.SATA), row, initial=True)
            self.assertFalse((await snapshot.status(snapshot.SATA))["replication_verified"])
            self.assertTrue((await snapshot.status(snapshot.SATA))["replication_verified"])


if __name__ == "__main__":
    unittest.main()
