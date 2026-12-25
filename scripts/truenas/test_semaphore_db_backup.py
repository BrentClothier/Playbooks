import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import semaphore_db_backup as b


class ContainerTests(unittest.TestCase):
    CID = "a" * 64
    GOOD = ["postgres:16.16-trixie","postgres:16-trixie","docker.io/library/postgres:16.17-trixie@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"]

    def test_fixed_nvme_source_and_legacy_rejection(self):
        self.assertEqual(b.SOURCE, Path("/mnt/NVMe/appdata/semaphore/database"))
        mounts = [{"Type": "bind",
                   "Source": "/mnt/USB_Storage_Space/appdata/semaphore/database",
                   "Destination": "/var/lib/postgresql/data", "RW": True}]
        with patch.object(b, "capture", side_effect=[
                self.CID, self.GOOD[0], json.dumps(mounts)]):
            with self.assertRaises(ValueError):
                b.container_id()

    def test_exact_container(self):
        mounts = [{"Type": "bind", "Source": str(b.SOURCE),
                   "Destination": "/var/lib/postgresql/data", "RW": True}]
        for image in self.GOOD:
            with self.subTest(image=image), patch.object(b, "capture", side_effect=[
                    self.CID, image, json.dumps(mounts)]) as c:
                self.assertEqual(b.container_id(), self.CID)
                self.assertIn("--no-trunc", c.call_args_list[0].args[0])
                self.assertIn("label=com.docker.compose.project=ix-semaphore", c.call_args_list[0].args[0])
                self.assertIn("label=com.docker.compose.service=postgres", c.call_args_list[0].args[0])

    def test_reject_multiple_or_short_ids(self):
        for value in (self.CID + "\n" + "b" * 64, "123456abcdef", ""):
            with patch.object(b, "capture", return_value=value):
                with self.assertRaises(ValueError):
                    b.container_id()

    def test_reject_wrong_image(self):
        for image in ["postgres:latest","postgres:16","postgres:17-trixie","postgres:16-alpine","other/postgres:16-trixie","postgres:16-trixie@sha256:bad"]:
            with self.subTest(image=image), patch.object(b, "capture", side_effect=[self.CID, image]):
                with self.assertRaises(ValueError):
                    b.container_id()

    def test_reject_wrong_mount(self):
        for mounts in ([], [{"Type": "bind", "Source": "/wrong",
                            "Destination": "/var/lib/postgresql/data", "RW": True}]):
            with patch.object(b, "capture", side_effect=[self.CID, self.GOOD[0], json.dumps(mounts)]):
                with self.assertRaises(ValueError):
                    b.container_id()

    def test_database_versions(self):
        with patch.object(b, "capture", side_effect=["pg_dump (PostgreSQL) 16.16 (Debian 16.16-1)","pg_restore (PostgreSQL) 16.16","160016"]) as c:
            b.verify_database(self.CID)
            self.assertEqual(c.call_count, 3)

    def test_reject_wrong_database_versions(self):
        good = ["pg_dump (PostgreSQL) 16.16 (Debian 16.16-1)","pg_restore (PostgreSQL) 16.16","160016"]
        for index, bad in [[0,"pg_dump (PostgreSQL) 17.1"],[1,"pg_restore (PostgreSQL) 15.1"],[2,"170001"],[2,"160016\n170001"],[2,""]]:
            values = good.copy()
            values[index] = bad
            with self.subTest(index=index, bad=bad), patch.object(b, "capture", side_effect=values):
                with self.assertRaises(ValueError):
                    b.verify_database(self.CID)
        with patch.object(b, "capture", side_effect=subprocess.CalledProcessError(1, ["version"])):
            with self.assertRaises(subprocess.CalledProcessError):
                b.verify_database(self.CID)


class ArchiveTests(unittest.TestCase):
    def test_publish_only_after_catalog_and_mount_checks(self):
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d)
            steps = []
            def fake_run(args, **kw):
                if "pg_dump" in args:
                    self.assertIn("--no-password", args)
                    self.assertIn("--dbname=semaphore", args)
                    kw["stdout"].write(b"PGDMP test")
                    steps.append("dump")
                else:
                    self.assertIn("pg_restore", args)
                    self.assertIn("--list", args)
                    self.assertEqual(kw["stdin"].read(), b"PGDMP test")
                    self.assertEqual(list(dest.glob("*.dump")), [])
                    steps.append("catalog")
            def check():
                self.assertEqual(list(dest.glob("*.dump")), [])
                steps.append("mount")
            with patch.object(b, "run", side_effect=fake_run):
                self.assertEqual(b.create_archive("123456abcdef", dest, check), 10)
            self.assertEqual(steps, ["dump", "catalog", "mount"])
            files = list(dest.iterdir())
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].read_bytes(), b"PGDMP test")
            self.assertEqual(files[0].stat().st_mode & 0o077, 0)

    def test_failed_catalog_does_not_publish(self):
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d)
            def fake_run(args, **kw):
                if "pg_dump" in args:
                    kw["stdout"].write(b"bad dump")
                else:
                    raise subprocess.CalledProcessError(1, args)
            with patch.object(b, "run", side_effect=fake_run):
                with self.assertRaises(subprocess.CalledProcessError):
                    b.create_archive("123456abcdef", dest, lambda: None)
            self.assertEqual(list(dest.iterdir()), [])

    def test_mount_failure_does_not_publish(self):
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d)
            def fake_run(args, **kw):
                if "pg_dump" in args:
                    kw["stdout"].write(b"PGDMP test")
            def fail():
                raise ValueError("mount changed")
            with patch.object(b, "run", side_effect=fake_run):
                with self.assertRaises(ValueError):
                    b.create_archive("123456abcdef", dest, fail)
            self.assertEqual(list(dest.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
