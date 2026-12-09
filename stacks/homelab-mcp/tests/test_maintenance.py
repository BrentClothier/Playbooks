import asyncio
import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import truenas_read as tn



class SnapshotSummaryTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def row(ident, created, used="4096"):
        return {"id": ident, "properties": {
            "creation": {"rawvalue": created},
            "used": {"rawvalue": used}}}

    def test_age_boundaries_and_missing_properties(self):
        now = 1800000000
        rows = [
            self.row("pool/app/a@s1", str(now - 1)),
            self.row("pool/app/a@s2", str(now - 14 * 86400)),
            self.row("backup/app/b@s1", str(now - 30 * 86400)),
            self.row("backup/app/b@s2", str(now + 1), "bad"),
            {"id": "boot-pool@s1"},
        ]
        out = tn._snapshot_summary_rows(rows, now, 10)
        self.assertTrue(out["inventory_complete"])
        self.assertEqual(out["total_snapshot_count"], 5)
        self.assertEqual(out["age"], {"under_14d": 1, "14_to_30d": 1,
                                      "30d_or_more": 1, "unknown": 2})
        self.assertEqual(out["snapshot_used_bytes_sum"], 3 * 4096)
        self.assertEqual(out["used_bytes_unknown"], 2)
        self.assertEqual(out["pools"][0]["pool"], "backup")
        self.assertEqual(out["top_subtrees"][0]["subtree"], "backup/app")
        self.assertNotIn("@s1", str(out))

    def test_large_inventory_and_truncation(self):
        now = 1800000000
        rows = [self.row(f"pool/app/d{i % 32}@s{i}", str(now - 1))
                for i in range(13661)]
        out = tn._snapshot_summary_rows(rows, now, 20000)
        self.assertEqual(out["total_snapshot_count"], 13661)
        self.assertEqual(out["pools"][0]["count"], 13661)
        self.assertEqual(len(out["top_datasets"]), 15)
        self.assertEqual(out["dataset_count_observed"], 32)
        out = tn._snapshot_summary_rows(rows[:101], now, 100)
        self.assertFalse(out["inventory_complete"])
        self.assertIsNone(out["total_snapshot_count"])
        self.assertEqual(out["observed_snapshot_count"], 100)
        self.assertEqual(tn._snapshot_summary_rows([], now, 100)["total_snapshot_count"], 0)

    def test_malformed_and_duplicate_inventory(self):
        now = 1800000000
        row = self.row("pool/app@s1", str(now))
        for rows in (None, [row, row], [{"id": "bad"}], [{"id": "p//@s"}]):
            with self.assertRaises(RuntimeError):
                tn._snapshot_summary_rows(rows, now, 10)


    async def test_fixed_read_and_alert_projection(self):
        now = 1800000000
        rows = [self.row("pool/app@s1", str(now - 1))]
        alerts = [{"source": "SnapshotCount", "klass": "SnapshotTotalCount",
                   "level": "WARNING", "dismissed": True, "args": "PRIVATE"},
                  {"source": "Other", "klass": "Other"}]
        count_call = ("pool.snapshot.query", [[], {
            "count": True, "extra": {"properties": []}}])
        with patch.object(tn, "_read", new=AsyncMock(side_effect=[1, rows, 1, alerts])) as read, \
                patch.object(tn.time, "time", return_value=now):
            out = await tn._snapshot_summary()
            self.assertEqual(read.await_count, 4)
            self.assertEqual(read.await_args_list[0].args, count_call)
            self.assertEqual(read.await_args_list[1].args, ("pool.snapshot.query", [[], {
                "limit": 1, "offset": 0, "order_by": ["id"],
                "extra": {"properties": ["creation", "used"]}}]))
            self.assertEqual(read.await_args_list[2].args, count_call)
            self.assertEqual(read.await_args_list[3].args, ("alert.list",))
            self.assertEqual(out["snapshot_alerts"]["count"], 1)
            self.assertTrue(out["snapshot_alerts"]["items"][0]["dismissed"])
            self.assertNotIn("PRIVATE", str(out))
        with patch.object(tn, "_read", new=AsyncMock(
                side_effect=[1, rows, 1, RuntimeError("failure")])):
            out = await tn._snapshot_summary()
            self.assertFalse(out["snapshot_alerts"]["available"])
            self.assertIsNone(out["snapshot_alerts"]["count"])

    async def test_paginated_inventory_respects_query_schema(self):
        now = 1800000000
        for count in (0, 5000, 13661, 20000, 20001):
            with self.subTest(count=count):
                rows = [self.row(f"pool/app@s{i:05d}", str(now - 1))
                        for i in range(count)]
                offsets = []

                async def read(method, params=None):
                    if method == "alert.list":
                        return []
                    self.assertEqual(method, "pool.snapshot.query")
                    filters, opts = params
                    self.assertEqual(filters, [])
                    if opts.get("count"):
                        return count
                    self.assertGreater(opts["limit"], 0)
                    self.assertLessEqual(opts["limit"], 10000)
                    self.assertEqual(opts["order_by"], ["id"])
                    offsets.append(opts["offset"])
                    return rows[opts["offset"]:opts["offset"] + opts["limit"]]

                with patch.object(tn, "_read", side_effect=read), \
                        patch.object(tn.time, "time", return_value=now):
                    out = await tn._snapshot_summary()
                self.assertEqual(out["api_count_before_and_after"], count)
                self.assertEqual(out["inventory_complete"], count <= 20000)
                self.assertEqual(out["total_snapshot_count"], count if count <= 20000 else None)
                self.assertEqual(out["observed_snapshot_count"], min(count, 20000))
                self.assertEqual(offsets, list(range(0, min(count, 20000), 5000)))

    async def test_pagination_rejects_drift_or_invalid_pages(self):
        now = 1800000000
        a = self.row("pool/app@s1", str(now))
        b = self.row("pool/app@s2", str(now))
        for responses in ([True], [-1], [2, [a], 2],
                          [2, [b, a], 2], [2, [a, a], 2], [2, [a, b], 3]):
            with self.subTest(responses=responses), \
                    patch.object(tn, "_read", new=AsyncMock(side_effect=responses)):
                with self.assertRaises(RuntimeError):
                    await tn._snapshot_summary()
        with patch.object(tn, "_SNAPSHOT_SUMMARY_PAGE", 1), \
                patch.object(tn, "_read", new=AsyncMock(side_effect=[2, [a], [a], 2])):
            with self.assertRaises(RuntimeError):
                await tn._snapshot_summary()

    async def test_scan_timeout_fails_closed(self):
        async def slow(*args):
            await asyncio.sleep(1)
        with patch.object(tn, "_SNAPSHOT_SUMMARY_TIMEOUT", 0.001), \
                patch.object(tn, "_read", side_effect=slow):
            with self.assertRaisesRegex(RuntimeError, "time budget"):
                await tn._snapshot_summary()


class MaintenanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(os.environ, {
            "TRUENAS_URL": "https://nas.example.test",
            "TRUENAS_API_KEY": "read-test",
            "TRUENAS_ADMIN_ENABLED": "true",
            "TRUENAS_ADMIN_USERNAME": "test-admin",
            "TRUENAS_ADMIN_API_KEY": "write-test",
            "TRUENAS_MAINTENANCE_PROFILES": "romm",
            "TRUENAS_CATALOG_BIND_ADDRESS": "192.0.2.1",
        }, clear=True)
        env.start()
        self.addCleanup(env.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        state = patch.object(tn, "_MAINT_DIR", Path(temp.name))
        state.start()
        self.addCleanup(state.stop)
        lock = patch.object(tn, "_MAINT_LOCK", asyncio.Lock())
        lock.start()
        self.addCleanup(lock.stop)

    async def test_write_gates(self):
        with patch.object(tn, "_admin_exchange", new_callable=AsyncMock) as write:
            with self.assertRaises(ValueError):
                await tn._maintenance_run_backup("other", "backup:romm:5.5.2")
            with self.assertRaises(ValueError):
                await tn._maintenance_run_backup("romm", "wrong")
            with self.assertRaises(ValueError):
                await tn._maintenance_update("romm", "update:romm:5.5.1:5.5.2")
            with patch.dict(os.environ, TRUENAS_MAINTENANCE_PROFILES=""):
                with self.assertRaises(ValueError):
                    await tn._maintenance_run_backup("romm", "backup:romm:5.5.2")
            for method in ("cronjob.run", "app.update"):
                with self.assertRaises(ValueError):
                    await tn._admin_rpc(method, [])
                with self.assertRaises(ValueError):
                    await tn._read(method, [])
            write.assert_not_awaited()

    async def test_backup_helper_identity(self):
        command = "/usr/bin/python3 /mnt/USB_Storage_Space/appdata/backup-runner/romm_db_backup.py backup"
        row = {"id": 3, "enabled": True, "user": "root", "command": command}
        async def read(method, params):
            if method == "cronjob.query":
                return [row]
            path = params[0]
            return {"realpath": path, "uid": 0, "acl": False,
                    "mode": 0o100600 if path.endswith(".py") else 0o40755,
                    "type": "FILE" if path.endswith(".py") else "DIRECTORY",
                    "size": 100, "is_mountpoint": False}
        with patch.object(tn, "_read", side_effect=read):
            self.assertEqual((await tn._safe_romm_backup_job())[0], 3)
            row["command"] = command.replace("/usr/bin/python3 ", "/usr/bin/python3 -I ")
            self.assertEqual((await tn._safe_romm_backup_job())[0], 3)
            row["command"] = command
            for bad in (command + "; id", command.replace("/mnt/USB_Storage_Space/", "/tmp/"),
                        command.replace("/backup-runner/", "/../"), command.replace(" backup", " restore")):
                row["command"] = bad
                with self.assertRaises(RuntimeError):
                    await tn._safe_romm_backup_job()
            row["command"] = command
            row["user"] = "other"
            with self.assertRaisesRegex(RuntimeError, "REVIEWED_ENABLED_ROOT_CRON_NOT_FOUND"):
                await tn._safe_romm_backup_job()

    async def test_backup_submission_and_unknown_fence(self):
        with patch.object(tn, "_maintenance_backup_preflight", new=AsyncMock(
                    return_value={"preflight_passed": True, "cron_id": 3})), \
                patch.object(tn, "_safe_romm_backup_job", new=AsyncMock(return_value=(3, "PRIVATE"))), \
                patch.object(tn, "_admin_exchange", new=AsyncMock(side_effect=RuntimeError("unknown"))) as write:
            with self.assertRaises(RuntimeError):
                await tn._maintenance_run_backup("romm", "backup:romm:5.5.2")
            self.assertIsNone(tn._maint_record("backup")["job_id"])
            self.assertEqual((await tn._maintenance_job(tn._maint_record("backup")))["state"], "SUBMISSION_UNKNOWN")
            write.assert_awaited_once_with("cronjob.run", [3, True])
            self.assertNotIn("PRIVATE", tn._maint_path("backup").read_text())
        with patch.object(tn, "_safe_romm_backup_job", new=AsyncMock(return_value=(3, "PRIVATE"))), \
                patch.object(tn, "_installed_app", new=AsyncMock(return_value={"active_workloads": {
                    "container_details": [{"service_name": "romm-db", "image": tn._ROMM_DB_IMAGE, "state": "running"}]}})), \
                patch.object(tn, "_admin_exchange", new_callable=AsyncMock) as write:
            preflight = await tn._maintenance_backup_preflight("romm")
            self.assertFalse(preflight["preflight_passed"])
            with self.assertRaises(ValueError):
                await tn._maintenance_run_backup("romm", "backup:romm:5.5.2")
            write.assert_not_awaited()

    async def test_exact_compose_diff(self):
        template = (Path(__file__).resolve().parents[2] / "romm-truenas" / "docker-compose.yml").read_text()
        # The migration source is pinned independently; this test fixture is
        # the existing baseline definition (not a floating latest image).
        expected = yaml.safe_load(tn._render_romm(template, "192.168.1.10"))
        self.assertEqual(expected["services"]["romm"]["image"], tn._ROMM_ORIGINAL_IMAGE)
        expected["services"]["romm"]["image"] = tn._ROMM_OLD_IMAGE
        app = {"id": "romm", "custom_app": True, "state": "RUNNING",
               "config": copy.deepcopy(expected),
               "active_workloads": {"container_details": []}}
        for service, definition in expected["services"].items():
            app["active_workloads"]["container_details"].append({
                "service_name": service, "image": definition["image"], "state": "running",
                "volume_mounts": [{"type": "bind", "source": v["source"], "destination": v["target"]}
                                  for v in definition["volumes"]]})
        with patch.object(tn, "_read", new=AsyncMock(return_value=[app])), \
                patch.object(tn, "_pinned_compose", new=AsyncMock(return_value=template)), \
                patch.object(tn, "_catalog_bind", return_value="192.168.1.10"):
            actual = await tn._romm_update_config()
            updated = copy.deepcopy(expected)
            updated["services"]["romm"]["image"] = tn._ROMM_NEW_IMAGE
            self.assertEqual(actual, updated)
            self.assertEqual(app["config"], expected)
            app["config"]["services"]["romm"]["environment"]["PRIVATE"] = "SECRET"
            with self.assertRaisesRegex(ValueError, "differs from reviewed source") as e:
                await tn._romm_update_config()
            self.assertNotIn("SECRET", str(e.exception))
            app["config"] = copy.deepcopy(expected)
            app["active_workloads"]["container_details"][0]["image"] = "unexpected"
            with self.assertRaises(ValueError):
                await tn._romm_update_config()

    async def test_update_snapshots_and_job_receipt(self):
        config = {"services": {"romm": {"image": tn._ROMM_NEW_IMAGE},
                               "romm-db": {"image": tn._ROMM_DB_IMAGE}}}
        with patch.object(tn, "_maintenance_update_preflight", new=AsyncMock(return_value={"preflight_passed": True})), \
                patch.object(tn, "_maintenance_snapshot", new=AsyncMock(side_effect=lambda d, n: d + "@" + n)) as snapshots, \
                patch.object(tn, "_romm_update_config", new=AsyncMock(return_value=config)), \
                patch.object(tn, "_maintenance_backup_evidence", new=AsyncMock(return_value={"new_archive_within_2h": True})), \
                patch.object(tn, "_admin_exchange", new=AsyncMock(return_value=123)) as write:
            result = await tn._maintenance_update("romm", "update:romm:5.5.1:5.5.2", True)
            self.assertEqual(result["job_id"], 123)
            self.assertEqual(snapshots.await_count, 5)
            self.assertEqual(len(tn._maint_record("update")["snapshots"]), 5)
            self.assertEqual(tn._maint_record("update")["job_id"], 123)
            write.assert_awaited_once_with("app.update", ["romm", {"custom_compose_config": config}])


    async def test_prior_release_receipts_are_preserved_and_block_ambiguous(self):
        import json
        legacy = tn._MAINT_DIR / "romm-maintenance-update.json"
        record = {"profile": "romm", "operation": "update", "method": "app.update",
                  "target": "romm", "submitted_at": tn._utc_now().isoformat(),
                  "job_id": 33565, "terminal_state": "SUCCESS"}
        legacy.write_text(json.dumps(record))
        self.assertTrue(tn._prior_romm_release_clear())
        self.assertIsNone(tn._maint_record("update"))
        self.assertNotEqual(legacy, tn._maint_path("update"))
        self.assertEqual(json.loads(legacy.read_text()), record)
        for state in ("FAILED", "ABORTED", None):
            record["terminal_state"] = state
            legacy.write_text(json.dumps(record))
            self.assertFalse(tn._prior_romm_release_clear())
        legacy.write_text("bad json")
        self.assertFalse(tn._prior_romm_release_clear())
        with patch.object(tn, "_admin_exchange", new_callable=AsyncMock) as write:
            with self.assertRaises(ValueError):
                await tn._maintenance_update("romm", "update:romm:5.4.1:5.5.1", True)
            with self.assertRaises(ValueError):
                await tn._maintenance_run_backup("romm", "backup:romm")
            write.assert_not_awaited()

    async def test_archive_requires_tracked_success_and_new_timestamp(self):
        from datetime import timedelta
        now = tn._utc_now()
        record = {"submitted_at": (now - timedelta(minutes=5)).isoformat()}
        evidence = {"archive_metadata_verified": True, "latest_archive_utc": now.isoformat()}
        with patch.object(tn, "_db_archive_evidence", new=AsyncMock(return_value=evidence)):
            self.assertTrue((await tn._maintenance_backup_evidence(record, {"state": "SUCCESS"}))["new_archive_within_2h"])
            self.assertFalse((await tn._maintenance_backup_evidence(record, {"state": "RUNNING"}))["new_archive_within_2h"])
            evidence["latest_archive_utc"] = (now - timedelta(hours=3)).isoformat()
            self.assertFalse((await tn._maintenance_backup_evidence(record, {"state": "SUCCESS"}))["new_archive_within_2h"])



class ArchiveEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_fixed_profiles(self):
        from datetime import datetime, timezone, timedelta
        stamp = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y%m%dT%H%M%S%fZ")
        for app, filename in (
            ("semaphore", "semaphore-" + stamp + ".dump"),
            ("romm", "romm-" + stamp + ".sql"),
            ("authentik", "authentik-pg18-" + stamp + ".dump"),
            ("mealie", "mealie-pg18-" + stamp + ".dump"),
        ):
            base = "/mnt/Backup/system/" + app + "-db"
            async def read(method, params):
                if method == "filesystem.listdir":
                    self.assertEqual(params[0], base)
                    return [{"name": filename, "type": "FILE"},
                            {"name": ".partial-secret", "type": "FILE"}]
                self.assertEqual(method, "filesystem.stat")
                self.assertEqual(params, [base + "/" + filename])
                return {"realpath": params[0], "type": "FILE", "uid": 0,
                        "acl": False, "mode": 0o100600, "size": 123,
                        "is_mountpoint": False}
            with self.subTest(app=app), \
                    patch.object(tn, "_dataset_root_stat", new=AsyncMock()) as root, \
                    patch.object(tn, "_romm_stat", new=AsyncMock(return_value=True)) as directory, \
                    patch.object(tn, "_read", side_effect=read):
                result = await tn._db_archive_evidence(app)
                root.assert_awaited_once_with("Backup/system")
                directory.assert_awaited_once_with(base, "DIRECTORY", True)
                self.assertTrue(result["archive_metadata_verified"])
                self.assertTrue(result["fresh_within_36h"])
                self.assertEqual(result["matching_archive_count"], 1)
                self.assertEqual(result["latest_bytes"], 123)
                self.assertFalse(result["checksum_verified"])
                self.assertFalse(result["restore_tested"])
                self.assertNotIn(base, str(result))

    async def test_reject_unknown_and_unsafe_archive(self):
        from datetime import datetime, timezone, timedelta
        stamp = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y%m%dT%H%M%S%fZ")
        name = "mealie-pg18-" + stamp + ".dump"
        with patch.object(tn, "_read", new_callable=AsyncMock) as read:
            for app in ("../mealie", "MEALIE", "unknown"):
                with self.assertRaises(ValueError):
                    await tn._db_archive_evidence(app)
            read.assert_not_awaited()
        with patch.object(tn, "_dataset_root_stat", new=AsyncMock()), \
                patch.object(tn, "_romm_stat", new=AsyncMock(return_value=True)):
            with patch.object(tn, "_read", new=AsyncMock(return_value=[
                    {"name": name, "type": "SYMLINK"}])) as read:
                result = await tn._db_archive_evidence("mealie")
                self.assertEqual(result["state"], "LATEST_ARCHIVE_NOT_VERIFIED")
                self.assertEqual(read.await_count, 1)
            with patch.object(tn, "_read", new=AsyncMock(return_value=[
                    {"name": "mealie-pg17-" + stamp + ".dump", "type": "FILE"}])):
                result = await tn._db_archive_evidence("mealie")
                self.assertEqual(result["state"], "NO_MATCHING_ARCHIVES")
            with patch.object(tn, "_read", new=AsyncMock(return_value=[{}] * 501)):
                result = await tn._db_archive_evidence("mealie")
                self.assertEqual(result["state"], "INVENTORY_INCOMPLETE")



class RestoreEvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_metadata_only_and_consistency(self):
        from datetime import datetime, timezone, timedelta
        now = datetime.now(timezone.utc)
        checked = (now - timedelta(minutes=1)).strftime("%Y%m%dT%H%M%S%fZ")
        archive = (now - timedelta(hours=1)).strftime("%Y%m%dT%H%M%S%fZ")
        names = ["mealie--" + slot + "--RESTORE_VERIFIED--" + checked + "--" + archive + ".evidence"
                 for slot in ("latest", "last-success")]
        calls = []
        mismatch = False
        async def read(method, args):
            calls.append((method, args))
            if method == "filesystem.listdir":
                return [{"name": name, "type": "FILE"} for name in names]
            self.assertEqual(method, "filesystem.stat")
            path = args[0]
            directory = not path.endswith((".json", ".evidence"))
            return {"realpath": path, "type": "DIRECTORY" if directory else "FILE",
                    "is_mountpoint": path == "/mnt/Backup/system", "uid": 0,
                    "acl": False, "mount_id": 9, "mode": 0o700 if directory else 0o600,
                    "nlink": 1, "size": 2 if path.endswith(".evidence") else 100,
                    "mtime": 2.0 if mismatch and path.endswith(".json") else 1.0}
        with patch.object(tn, "_dataset_root_stat", new=AsyncMock()), \
                patch.object(tn, "_read", side_effect=read):
            result = await tn._db_restore_evidence("mealie")
            self.assertTrue(result["evidence_metadata_verified"])
            self.assertTrue(result["last_success_within_8d"])
            self.assertFalse(result["scheduled_execution_verified"])
            mismatch = True
            self.assertFalse((await tn._db_restore_evidence("mealie"))["evidence_metadata_verified"])
            mismatch = False
            names.append(names[0])
            self.assertFalse((await tn._db_restore_evidence("mealie"))["evidence_metadata_verified"])
            with self.assertRaises(ValueError):
                await tn._db_restore_evidence("../private")
        self.assertEqual({method for method, _ in calls}, {"filesystem.stat", "filesystem.listdir"})

    def test_reject_invalid_marker(self):
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        for name in ("../secret", "mealie--last-success--RESTORE_FAILED--20200101T000000000000Z--none.evidence",
                     "mealie--latest--RESTORE_VERIFIED--20200101T000000000000Z--none.evidence"):
            with self.assertRaises(ValueError):
                tn._restore_marker_parse(name, now)


if __name__ == "__main__":
    unittest.main()
