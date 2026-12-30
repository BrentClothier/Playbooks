import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

import truenas_recovery_readiness as audit

STAMP = "2026-12-30T09:00:00+00:00"

def archive(profile):
    return {"state": "METADATA_VERIFIED", "archive_metadata_verified": True,
            "fresh_within_36h": True, "latest_archive_utc": STAMP,
            "observed_at": STAMP, "latest_bytes": 123, "age_hours": 1,
            "matching_archive_count": 2, "secret": "DO_NOT_RETURN"}

def restore(profile):
    record = {"state": "RESTORE_VERIFIED", "checked_at_utc": STAMP,
              "archive_utc": STAMP, "age_hours": 2}
    return {"state": "METADATA_VERIFIED", "evidence_metadata_verified": True,
            "latest_attempt": record, "last_success": record,
            "last_success_within_8d": True, "observed_at": STAMP}

def mounts(app):
    spec = next(p for p in audit.PROFILES.values() if p[0] == app)
    rows = [{"source": "/mnt/" + audit.SOURCE + "/" + app + "/" + leaf,
             "destination": target, "type": "bind"} for leaf, target in spec[1]]
    if app == "romm":
        rows.append({"source": "DO_NOT_RETURN", "destination": "/outside", "type": "bind"})
    return {"app": app, "state": "RUNNING", "containers": [{"mounts": rows}],
            "volumes": rows}

def ha():
    return {**archive("ha"), "latest_mtime_utc": STAMP, "mtime_fresh_within_36h": True,
            "automatic_archive_count": 4, "mtime_age_hours": 1}


class RecoveryReadinessTests(unittest.IsolatedAsyncioTestCase):
    async def test_complete_and_no_authorization(self):
        with patch.object(audit.tn, "_db_archive_evidence", side_effect=archive) as a, \
             patch.object(audit.tn, "_db_restore_evidence", side_effect=restore) as r, \
             patch.object(audit.tn, "_app_mounts", side_effect=mounts) as m, \
             patch.object(audit, "replication_evidence", new=AsyncMock(return_value=True)) as replica, \
             patch.object(audit.tn, "_ha_backup_evidence", side_effect=ha):
            result = await audit.collect()
        self.assertEqual(result["status"], "complete")
        self.assertEqual(len(result["items"]), 4)
        self.assertEqual(a.call_count, 4)
        self.assertEqual(r.call_count, 4)
        self.assertEqual(m.call_count, 4)
        self.assertEqual(replica.await_count, 4)
        for call in replica.await_args_list:
            self.assertEqual(call.kwargs, {"source": audit.SOURCE, "destination": audit.DESTINATION, "task_id": 3})
        self.assertEqual(replica.await_args_list[2].args[0]["datasets"][0], "authentik-catalog")
        for item in result["items"]:
            self.assertEqual(item["assessment"], "FRESH_DATABASE_AND_EXPECTED_REPLICA_EVIDENCE")
            self.assertFalse(item["maintenance_authorized"])
            self.assertFalse(item["full_application_recovery_verified"])
        self.assertEqual(result["items"][1]["mounts"]["outside_reviewed_mount_count"], 1)
        self.assertFalse(result["homeassistant_destination"]["manager_correlation_verified"])
        self.assertNotIn("DO_NOT_RETURN", json.dumps(result))

    async def test_failed_reads_do_not_hide_failure(self):
        def a(profile):
            if profile == "semaphore":
                return {"state": "NO_MATCHING_ARCHIVES"}
            raise RuntimeError("DO_NOT_RETURN")
        with patch.object(audit.tn, "_db_archive_evidence", side_effect=a), \
             patch.object(audit.tn, "_db_restore_evidence", side_effect=restore), \
             patch.object(audit.tn, "_app_mounts", side_effect=mounts), \
             patch.object(audit, "replica", new=AsyncMock(return_value=False)), \
             patch.object(audit.tn, "_ha_backup_evidence", side_effect=RuntimeError("DO_NOT_RETURN")):
            result = await audit.collect()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["items"][0]["assessment"], "PROTECTION_GAP_OR_BLOCKED")
        self.assertEqual(result["items"][1]["assessment"], "INCOMPLETE_OR_UNVERIFIED")
        self.assertNotIn("DO_NOT_RETURN", json.dumps(result))

    async def test_deadline(self):
        async def slow(*args):
            await asyncio.sleep(1)
        with patch.object(audit.tn, "_db_archive_evidence", side_effect=slow):
            result = await audit.collect(budget=0.005)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(len(result["items"]), 4)
        self.assertIsNone(result["items"][-1]["expected_parent_and_leaf_replica_verified"])

    def test_missing_runtime_and_duplicate_mounts(self):
        self.assertIsNone(audit.mount_projection("romm", None)["expected_mounts_observed"])
        raw = mounts("semaphore")
        raw["volumes"] = raw["volumes"][:1]
        self.assertFalse(audit.mount_projection("semaphore", raw)["expected_mounts_observed"])
        raw["containers"] = [{"mounts": None}]
        self.assertFalse(audit.mount_projection("semaphore", raw)["inventory_complete"])

    def test_latest_restore_failure_overrides_success(self):
        a = audit.archive_projection(archive("semaphore"))
        raw = restore("semaphore")
        raw["latest_attempt"] = {**raw["latest_attempt"], "state": "MEMORY_PREFLIGHT_BLOCKED"}
        r = audit.restore_projection(raw)
        m = audit.mount_projection("semaphore", mounts("semaphore"))
        self.assertEqual(audit.assess(a, r, m, True), "PROTECTION_GAP_OR_BLOCKED")
        self.assertEqual(audit.assess(a, audit.restore_projection(None), m, True), "INCOMPLETE_OR_UNVERIFIED")
