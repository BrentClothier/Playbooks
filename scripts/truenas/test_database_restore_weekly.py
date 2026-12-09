import datetime as dt
import json
import subprocess
import unittest
from unittest.mock import Mock, patch
import database_restore_weekly as weekly


def success(app="semaphore"):
    return {"app": app, "passed": True, "restore_tested": True,
            "archive_stable_during_test": True, "archive_utc": "2026-12-09T10:00:00+00:00",
            "archive_bytes": 12, "tables_read": 1, "rows_counted": 2,
            "application_tested": False, "grants_tested": False,
            "unreviewed": "never persist"}


def completed(code, stdout=None, stderr=None):
    return subprocess.CompletedProcess([], code, json.dumps(stdout).encode() if stdout else b"",
                                       json.dumps(stderr).encode() if stderr else b"")


class WeeklyTests(unittest.TestCase):
    def test_result_allowlist(self):
        with patch.object(weekly.dt, "datetime", wraps=dt.datetime) as clock:
            clock.fromisoformat.side_effect = dt.datetime.fromisoformat
            clock.now.return_value = dt.datetime(2026, 12, 9, 12, tzinfo=dt.timezone.utc)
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


if __name__ == "__main__":
    unittest.main()
