import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import romm_db_backup as b


class ContainerTests(unittest.TestCase):
    CID = "a" * 64
    GOOD = ["mariadb:13.0.2@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","mariadb:13.0","docker.io/library/mariadb:13.0.3"]

    def test_exact_container(self):
        mounts = [{"Type": "bind", "Source": str(b.SOURCE),
                   "Destination": "/var/lib/mysql", "RW": True}]
        for image in self.GOOD:
            with self.subTest(image=image), patch.object(b, "capture", side_effect=[
                    self.CID, image, json.dumps(mounts)]) as c:
                self.assertEqual(b.container_id(), self.CID)
                self.assertIn("--no-trunc", c.call_args_list[0].args[0])
                self.assertIn("label=com.docker.compose.project=ix-romm", c.call_args_list[0].args[0])
                self.assertIn("label=com.docker.compose.service=romm-db", c.call_args_list[0].args[0])

    def test_reject_multiple_or_short_ids(self):
        for value in (self.CID + "\n" + "b" * 64, "123456abcdef", ""):
            with patch.object(b, "capture", return_value=value):
                with self.assertRaises(ValueError):
                    b.container_id()

    def test_reject_wrong_image(self):
        for image in ["mariadb:latest","mariadb:13","mariadb:13.1","mariadb:12.3","other/mariadb:13.0","mariadb:13.0@sha256:bad"]:
            with self.subTest(image=image), patch.object(b, "capture", side_effect=[self.CID, image]):
                with self.assertRaises(ValueError):
                    b.container_id()

    def test_reject_wrong_mount(self):
        for mounts in ([], [{"Type": "bind", "Source": "/wrong",
                            "Destination": "/var/lib/mysql", "RW": True}]):
            with patch.object(b, "capture", side_effect=[self.CID, self.GOOD[0], json.dumps(mounts)]):
                with self.assertRaises(ValueError):
                    b.container_id()

    def test_database_versions(self):
        with patch.object(b, "capture", side_effect=["mariadb-dump from 13.0.2-MariaDB, client 10.19 for Linux","13.0.2-MariaDB-ubu2604"]) as c:
            b.verify_database(self.CID)
            self.assertEqual(c.call_count, 2)

    def test_reject_wrong_database_versions(self):
        good = ["mariadb-dump from 13.0.2-MariaDB, client 10.19 for Linux","13.0.2-MariaDB-ubu2604"]
        for index, bad in [[0,"mariadb-dump from 13.1.1-MariaDB"],[1,"13.1.1-MariaDB"],[1,"13.0.2-MySQL"],[1,""]]:
            values = good.copy()
            values[index] = bad
            with self.subTest(index=index, bad=bad), patch.object(b, "capture", side_effect=values):
                with self.assertRaises(ValueError):
                    b.verify_database(self.CID)
        with patch.object(b, "capture", side_effect=subprocess.CalledProcessError(1, ["version"])):
            with self.assertRaises(subprocess.CalledProcessError):
                b.verify_database(self.CID)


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
