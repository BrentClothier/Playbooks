import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import backup_ops as ops


class BackupOpsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source"
        self.files = self.root / "backup-files"
        self.apps = self.root / "backup-apps"
        for p in (self.source, self.files, self.apps):
            p.mkdir()
        for group, dirs in ops.GROUPS.items():
            dest = self.files if group == "files" else self.apps
            for name in dirs:
                (self.source / name).mkdir()
                (dest / name).mkdir()
        self.config = {"sample_group": "files", "sample_relative_path": "Stuff/test.txt"}
        self.locations = patch.object(ops, "locations", return_value=(
            self.source, {"files": self.files, "applications": self.apps}))
        self.locations.start()
        self.addCleanup(self.locations.stop)

    def test_restore_verifies_and_preserves_source(self):
        for root in (self.source, self.files):
            (root / "Stuff/test.txt").write_bytes(b"test contents")
        result = ops.restore(self.config)
        self.assertTrue(result["passed"])
        self.assertTrue(result["current_source_matches_backup"])
        self.assertEqual((self.source / "Stuff/test.txt").read_bytes(), b"test contents")
        self.assertEqual((self.files / "Stuff/test.txt").read_bytes(), b"test contents")

    def test_restore_can_succeed_when_source_changed(self):
        (self.source / "Stuff/test.txt").write_bytes(b"new")
        (self.files / "Stuff/test.txt").write_bytes(b"old")
        result = ops.restore(self.config)
        self.assertTrue(result["restored_matches_backup"])
        self.assertFalse(result["current_source_matches_backup"])

    def test_sample_rejects_traversal_and_wrong_group(self):
        for path in ("Stuff/../test.txt", "/etc/passwd", "apps/test.txt",
                     "Stuff//test.txt", "Stuff/.hidden"):
            with self.assertRaises(ValueError):
                ops.sample_parts(dict(self.config, sample_relative_path=path))

    def test_sample_rejects_symlink_and_fifo(self):
        (self.files / "Stuff/test.txt").symlink_to("/etc/passwd")
        with self.assertRaises(OSError):
            ops.restore(self.config)
        (self.files / "Stuff/test.txt").unlink()
        os.mkfifo(self.files / "Stuff/test.txt")
        with self.assertRaises(ValueError):
            ops.restore(self.config)

    def test_sample_rejects_oversized_file(self):
        with (self.files / "Stuff/test.txt").open("wb") as f:
            f.truncate(ops.MAX_SAMPLE + 1)
        with self.assertRaises(ValueError):
            ops.restore(self.config)

    def test_verify_dry_run_and_bounded_projection(self):
        with patch.object(ops.subprocess, "run") as run:
            run.side_effect = [
                subprocess.CompletedProcess([], 0, "Number of regular files transferred: 0\n"),
                subprocess.CompletedProcess([], 0, "Number of regular files transferred: 2\n"),
            ]
            result = ops.verify(self.config)
            self.assertFalse(result["passed"])
            for call in run.call_args_list:
                cmd = call.args[0]
                self.assertIn("--dry-run", cmd)
                self.assertIn("--checksum", cmd)
                self.assertNotIn("--delete", cmd)
                self.assertNotIn("shell", call.kwargs)

    def test_verify_unknown_stats_fails_closed(self):
        with patch.object(ops.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "")):
            self.assertFalse(ops.verify(self.config)["passed"])



class RommRecoveryDiagnosticTests(unittest.TestCase):
    def test_volume_aggregates_shadowed_and_unshadowed_without_names(self):
        import romm_recovery_diagnostic as romm
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "assets").mkdir()
            (root / "assets" / "hidden-test").write_bytes(b"old")
            (root / "unclassified-test").write_bytes(b"newdata")
            (root / "private-link").symlink_to("/etc/passwd")
            result = romm.volume_inventory(root, [])
            self.assertEqual(result["shadowed"]["logical_bytes"], 3)
            self.assertEqual(result["unshadowed"]["logical_bytes"], 7)
            self.assertEqual(result["unshadowed"]["symlinks"], 1)
            self.assertNotIn("unclassified-test", str(result))
            self.assertNotIn("/etc/passwd", str(result))
            with patch.object(romm, "MAX_ENTRIES", 1):
                with self.assertRaises(ValueError):
                    romm.volume_inventory(root, [])
            with self.assertRaises(ValueError):
                romm.volume_inventory(root, [(1, root / "assets", "zfs", "other")])

    def test_rsync_projection_and_dry_run(self):
        import romm_recovery_diagnostic as romm
        clean = "\nNumber of files: 2 (reg: 1, dir: 1)\nNumber of regular files transferred: 0\n"
        drift = ">f+++++++++\n" + clean.replace("transferred: 0", "transferred: 1")
        self.assertTrue(romm.parse_rsync(clean)["metadata_comparison_clean"])
        self.assertFalse(romm.parse_rsync(drift)["metadata_comparison_clean"])
        self.assertFalse(romm.parse_rsync(clean)["content_checksum_verified"])
        for invalid in ("", clean + clean, "private-file\n" + clean):
            with self.assertRaises(ValueError):
                romm.parse_rsync(invalid)
        with patch.object(romm, "mount_rows", return_value=[]), \
             patch.object(romm, "legacy_locations", return_value=(1, 2)), \
             patch.object(romm, "capture", return_value=clean) as run:
            self.assertTrue(romm.legacy_copy()["metadata_comparison_clean"])
            args = run.call_args.args[0]
            self.assertIn("--dry-run", args)
            self.assertIn("--one-file-system", args)
            self.assertIn("--out-format=%i", args)
            self.assertNotIn("--delete", args)
            self.assertNotIn("--checksum", args)
            self.assertEqual(args[-2:], [str(romm.LIBRARY) + "/", str(romm.COPY) + "/"])

    def test_cron_exact_and_journal_latest_outcome(self):
        import json
        import romm_recovery_diagnostic as romm
        row = dict(id=1, user="root", enabled=True, command=romm.CRON,
                   schedule=dict(minute="0", hour="2", dom="*", month="*", dow="*"))
        self.assertTrue(romm.cron_matches([row]))
        self.assertFalse(romm.cron_matches([dict(row, command=romm.CRON + "; true")]))
        self.assertFalse(romm.cron_matches([dict(row, user="nobody")]))
        now = 1800000000
        record = lambda timestamp, msg: json.dumps(
            {"__REALTIME_TIMESTAMP": str(timestamp * 1000000), "MESSAGE": msg})
        success = record(now - 100, romm.SUCCESS)
        fail = record(now - 10, "Nightly backup FAILED at completion logging (exit 1)")
        self.assertTrue(romm.journal_review(success, now)["recent_success"])
        self.assertFalse(romm.journal_review(success + "\n" + fail, now)["recent_success"])
        self.assertFalse(romm.journal_review(record(now - 200000, romm.SUCCESS), now)["recent_success"])

    def test_config_equality_is_not_runtime_or_compose_recovery(self):
        import romm_recovery_diagnostic as romm
        with patch.object(romm, "mount_rows", return_value=[]), \
             patch.object(romm, "mounted_dataset", side_effect=lambda p, rows:
                          (1, 1, 1) if p == romm.APPDATA else (2, 2, 2)), \
             patch.object(romm, "env_digest", return_value=b"opaque"):
            result = romm.config_comparison()
        self.assertTrue(result["both_env_files_match"])
        self.assertFalse(result["compose_recovery_verified"])
        self.assertFalse(result["effective_runtime_env_verified"])
        with self.assertRaises(ValueError):
            romm.env_digest(Path("/etc"), "passwd", [])

    def test_unknown_evidence_remains_unavailable_and_no_execution(self):
        import romm_recovery_diagnostic as romm
        with patch.object(romm, "inspect_volume", side_effect=ValueError("private error")), \
             patch.object(romm, "cron_review", return_value=True), \
             patch.object(romm, "journal", return_value={"recent_success": True}), \
             patch.object(romm, "legacy_copy", return_value={"metadata_comparison_clean": True}), \
             patch.object(romm, "config_comparison", return_value={"both_env_files_match": True}):
            result = romm.inspect_all()
        self.assertIsNone(result["volume_inventory"])
        self.assertFalse(result["diagnostic_completed"])
        self.assertFalse(result["execution_ready"])
        self.assertNotIn("private error", str(result))


if __name__ == "__main__":
    unittest.main()
