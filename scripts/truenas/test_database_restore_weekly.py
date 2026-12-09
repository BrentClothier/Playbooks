import json
import subprocess
import unittest
from unittest.mock import Mock, patch
import database_restore_weekly as weekly


def success(app="semaphore"):
    return {"app": app, "passed": True, "restore_tested": True,
            "archive_stable_during_test": True, "archive_utc": "2020-01-01T10:00:00+00:00",
            "archive_bytes": 12, "tables_read": 1, "rows_counted": 2,
            "application_tested": False, "grants_tested": False,
            "unreviewed": "never persist"}


def completed(code, stdout=None, stderr=None):
    return subprocess.CompletedProcess([], code, json.dumps(stdout).encode() if stdout else b"",
                                       json.dumps(stderr).encode() if stderr else b"")


class WeeklyTests(unittest.TestCase):
    def test_result_allowlist(self):
        r = completed(0, success())
        out = weekly.decode_result("semaphore", r.returncode, r.stdout, r.stderr)
        self.assertTrue(out["passed"])
        self.assertNotIn("unreviewed", out)

    def test_invalid_success(self):
        for obj in ({**success(), "app": "romm"}, {**success(), "restore_tested": False},
                    {**success(), "rows_counted": True}, {**success(), "archive_utc": "invalid"}):
            r = completed(0, obj)
            self.assertFalse(weekly.decode_result("semaphore", 0, r.stdout, r.stderr)["passed"])

    def test_memory_only_retry(self):
        memory = completed(1, stderr={"passed": False, "error": weekly.MEMORY_ERROR})
        with patch.object(weekly, "scratch_clear", return_value=True), \
                patch.object(weekly.subprocess, "run", return_value=memory) as run, \
                patch.object(weekly.time, "sleep") as sleep:
            result = weekly.run_app("mealie", Mock())
        self.assertEqual(run.call_count, 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [60, 180])
        self.assertEqual(result["state"], "MEMORY_PREFLIGHT_BLOCKED")
        self.assertEqual(result["attempts"], 3)

    def test_import_failure_not_retried(self):
        error = completed(1, stderr={"app": "romm", "passed": False,
                                     "restore_tested": False, "failed_stage": "import"})
        with patch.object(weekly, "scratch_clear", return_value=True), \
                patch.object(weekly.subprocess, "run", return_value=error) as run:
            result = weekly.run_app("romm", Mock())
        self.assertEqual(run.call_count, 1)
        self.assertEqual(result["failed_stage"], "import")

    def test_orphan_blocks_new_restore(self):
        with patch.object(weekly, "scratch_clear", return_value=False), \
                patch.object(weekly.subprocess, "run") as run:
            result = weekly.run_app("mealie", Mock())
        run.assert_not_called()
        self.assertEqual(result["state"], "SCRATCH_PRESENT")

    def test_reject_arbitrary_evidence_name(self):
        with self.assertRaises(ValueError):
            weekly.write_record("../production", {}, Mock(), 1)



class MarkerTests(unittest.TestCase):
    def test_marker_scope_and_format(self):
        record = {"state": "RESTORE_VERIFIED", "checked_at_utc": "2026-12-09T22:34:33.010769+00:00",
                  "archive_utc": "2026-12-09T21:10:36.340249+00:00"}
        self.assertEqual(weekly.marker_name("mealie", "latest", record),
                         "mealie--latest--RESTORE_VERIFIED--20261209T223433010769Z--20261209T211036340249Z.evidence")
        with self.assertRaises(ValueError):
            weekly.marker_name("../production", "latest", record)
        blocked = {**record, "state": "MEMORY_PREFLIGHT_BLOCKED"}
        self.assertTrue(weekly.marker_name("mealie", "latest", blocked).endswith("--none.evidence"))
        with self.assertRaises(ValueError):
            weekly.marker_name("mealie", "last-success", blocked)

    def test_marker_publication_retires_only_old_slot(self):
        import tempfile
        from pathlib import Path
        import os
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = root / "mealie-latest.json"
            report.write_text("{}")
            report.chmod(0o600)
            record = {"state": "RESTORE_FAILED", "checked_at_utc": "2026-12-09T22:34:33+00:00"}
            # CI runs as a non-root account; stub only owner validation.
            with patch.object(weekly, "EVIDENCE", root), \
                    patch.object(weekly, "directory", side_effect=lambda p, **kw: (p.stat().st_dev, p.stat().st_ino)), \
                    patch.object(weekly, "private_file"):
                weekly.publish_marker("mealie", "latest", record, Mock(), root.stat().st_dev)
                other = root / "markers" / weekly.marker_name("romm", "latest", record)
                other.write_bytes(b"1\n")
                record["checked_at_utc"] = "2026-12-09T22:35:33+00:00"
                weekly.publish_marker("mealie", "latest", record, Mock(), root.stat().st_dev)
            marker = root / "markers" / weekly.marker_name("mealie", "latest", record)
            self.assertEqual(marker.stat().st_mtime_ns, report.stat().st_mtime_ns)
            self.assertEqual(set(p.name for p in marker.parent.iterdir()), {marker.name, other.name})


if __name__ == "__main__":
    unittest.main()
