import unittest
from unittest.mock import patch

from humboldt_etl import native_job
from humboldt_etl.legistar import _validate_detail


class JobTests(unittest.TestCase):
    def test_fixed_role_and_lock(self):
        with patch.object(native_job, "connect") as connect, patch.object(native_job, "sync_legistar") as sync:
            cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = ("humboldt_admin", "humboldt", True)
            self.assertEqual(native_job.run(), {"outcome": "blocked"})
            sync.assert_not_called()
            cursor.fetchone.return_value = ("humboldt_ingest", "humboldt", False)
            self.assertEqual(native_job.run(), {"outcome": "blocked"})
            sync.assert_not_called()
            cursor.fetchone.return_value = ("humboldt_ingest", "humboldt", True)
            sync.return_value = {"meetings_seen": 3, "meetings_written": 3}
            self.assertEqual(native_job.run(), {"outcome": "completed", "meetings_seen": 3, "meetings_written": 3})
            sync.assert_called_once_with(days_back=730)
            sync.return_value = {"meetings_seen": 0, "meetings_written": 0}
            self.assertEqual(native_job.run()["outcome"], "unverified")


class DetailTests(unittest.TestCase):
    def test_explicit_empty_agenda(self):
        self.assertEqual(_validate_detail({"EventId": 1, "EventItems": []}, 1), [])

    def test_missing_or_malformed_items_rejected(self):
        for detail in ({"EventId": 1}, {"EventId": 1, "EventItems": None},
                       {"EventId": 1, "EventItems": [{}]},
                       {"EventId": 2, "EventItems": []},
                       {"EventId": 1, "EventItems": [{"EventItemId": 7}, {"EventItemId": 7}]},
                       {"EventId": 1, "EventItems": [{"EventItemId": 7, "EventItemMatterAttachments": [1]}]}):
            with self.subTest(detail=detail):
                with self.assertRaises(ValueError):
                    _validate_detail(detail, 1)


if __name__ == "__main__":
    unittest.main()
