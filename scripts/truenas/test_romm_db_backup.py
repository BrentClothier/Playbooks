import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import romm_db_backup as b


class ContainerTests(unittest.TestCase):
    def test_exact_container(self):
        mounts = [{"Type": "bind", "Source": str(b.SOURCE),
                   "Destination": "/var/lib/mysql", "RW": True}]
        with patch.object(b, "capture", side_effect=["123456abcdef", b.IMAGE, json.dumps(mounts)]) as c:
            self.assertEqual(b.container_id(), "123456abcdef")
            self.assertIn("label=com.docker.compose.project=ix-romm", c.call_args_list[0].args[0])

    def test_reject_multiple(self):
        with patch.object(b, "capture", return_value="123456abcdef\nabcdef123456"):
            with self.assertRaises(ValueError):
                b.container_id()

    def test_reject_wrong_image(self):
        with patch.object(b, "capture", side_effect=["123456abcdef", "mariadb:latest"]):
            with self.assertRaises(ValueError):
                b.container_id()

    def test_reject_wrong_mount(self):
        with patch.object(b, "capture", side_effect=["123456abcdef", b.IMAGE, "[]"]):
            with self.assertRaises(ValueError):
                b.container_id()


class ArchiveTests(unittest.TestCase):
    def test_dump_publish_and_mount_check(self):
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d)
            payload = b"SQL data\n-- Dump completed on 2026-11-28\n"
            def fake_run(args, **kw):
                self.assertIn("mariadb-dump", args[-1])
                self.assertIn("--single-transaction", args[-1])
                kw["stdout"].write(payload)
            def check():
                self.assertEqual(list(dest.glob("*.sql")), [])
            with patch.object(b, "run", side_effect=fake_run):
                self.assertEqual(b.create_archive("123456abcdef", dest, check), len(payload))
            files = list(dest.glob("*.sql"))
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].read_bytes(), payload)
            self.assertEqual(files[0].stat().st_mode & 0o077, 0)

    def test_incomplete_dump_not_published(self):
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d)
            with patch.object(b, "run", side_effect=lambda args, **kw: kw["stdout"].write(b"partial")):
                with self.assertRaises(ValueError):
                    b.create_archive("123456abcdef", dest, lambda: None)
            self.assertEqual(list(dest.iterdir()), [])

    def test_mount_failure_not_published(self):
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d)
            def fail():
                raise ValueError("mount changed")
            with patch.object(b, "run", side_effect=lambda args, **kw: kw["stdout"].write(b"-- Dump completed on now\n")):
                with self.assertRaises(ValueError):
                    b.create_archive("123456abcdef", dest, fail)
            self.assertEqual(list(dest.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
