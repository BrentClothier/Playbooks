import datetime as dt
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import database_retention_preview as retention


class RetentionPolicyTests(unittest.TestCase):
    now = dt.datetime(2026, 12, 9, 12, tzinfo=dt.timezone.utc)

    def records(self, count):
        return [(self.now - dt.timedelta(days=i), 100) for i in range(count)]

    def test_empty_stale_and_few_distinct_days_keep_everything(self):
        for rows, expected in (
            ([], "BLOCKED_STALE_OR_MISSING"),
            ([(self.now - dt.timedelta(days=100+i), 100) for i in range(50)], "BLOCKED_STALE_OR_MISSING"),
            ([(self.now - dt.timedelta(minutes=i), 100) for i in range(50)], "BLOCKED_INSUFFICIENT_DAILY_POINTS"),
        ):
            out = retention.preview_plan(rows, self.now)
            self.assertEqual(out["state"], expected)
            self.assertEqual(out["keep_count"], len(rows))
            self.assertEqual(out["candidate_count"], 0)

    def test_90_day_boundary_and_monthly_history(self):
        rows = self.records(400)
        out = retention.preview_plan(rows, self.now)
        self.assertEqual(out["state"], "PREVIEW_ONLY")
        # 91 inclusive daily points, one point per January-August; no points before January 2026.
        self.assertEqual(out["keep_count"], 99)
        self.assertEqual(out["candidate_count"], 301)
        self.assertEqual(out["candidate_logical_bytes"], 30100)
        self.assertFalse(out["restore_verified"])

    def test_sparse_history_keeps_30_distinct_days(self):
        rows = [(self.now - dt.timedelta(days=i*40), 100) for i in range(30)]
        self.assertEqual(retention.preview_plan(rows, self.now)["candidate_count"], 0)

    def test_invalid_records_fail_closed(self):
        for rows in ([(self.now, 0)], [(self.now + dt.timedelta(seconds=1), 1)],
                     [(self.now, 1), (self.now, 2)]):
            with self.assertRaises(ValueError):
                retention.preview_plan(rows, self.now)

    def test_read_records_matches_exact_names_without_reading_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "semaphore-20261209T100000000000Z.dump").write_bytes(b"opaque")
            (root / "unrelated.dump").write_bytes(b"keep")
            (root / ".lock").touch()
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with patch.object(retention, "check_private_regular"):
                    records, ignored = retention.read_records(fd, os.fstat(fd).st_dev,
                                                                "semaphore-", ".dump", self.now)
                    self.assertEqual(records, [(self.now.replace(hour=10), 6)])
                    self.assertEqual(ignored, 1)
                with patch.object(retention, "MAX_ENTRIES", 1):
                    with self.assertRaises(ValueError):
                        retention.read_records(fd, os.fstat(fd).st_dev, "semaphore-", ".dump", self.now)
            finally:
                os.close(fd)

    def test_private_file_guard_rejects_symlink_and_hardlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "target"
            target.write_bytes(b"x")
            target.chmod(0o600)
            link = root / "link"
            link.symlink_to(target)
            with self.assertRaises(ValueError):
                retention.check_private_regular(link.lstat(), target.stat().st_dev)
            hard = root / "hard"
            os.link(target, hard)
            with self.assertRaises(ValueError):
                retention.check_private_regular(target.stat(), target.stat().st_dev)


if __name__ == "__main__":
    unittest.main()
