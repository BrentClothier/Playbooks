import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import authentik_db_backup as b


class ContainerTests(unittest.TestCase):
    CID = "a" * 64
    IMAGE = "postgres:18.7-trixie@sha256:" + "a" * 64

    def test_fixed_nvme_source_rejects_old_sata_mount(self):
        self.assertEqual(b.SOURCE, Path("/mnt/NVMe/appdata/authentik-catalog/database"))
        mounts = [{"Type": "bind", "Source": "/mnt/USB_Storage_Space/appdata/authentik-catalog/database",
                   "Destination": "/var/lib/postgresql", "RW": True}]
        with patch.object(b, "capture", side_effect=[
                self.CID, self.IMAGE, json.dumps(mounts)]):
            with self.assertRaises(ValueError):
                b.container_id()

    def test_exact_container(self):
        mounts = [{"Type": "bind", "Source": str(b.SOURCE),
                   "Destination": "/var/lib/postgresql", "RW": True}]
        for image in (self.IMAGE, "postgres:18.8-trixie@sha256:" + "b" * 64,
                      "docker.io/library/postgres:18.7-trixie@sha256:" + "c" * 64):
            with self.subTest(image=image), patch.object(b, "capture", side_effect=[
                    self.CID, image, json.dumps(mounts)]) as c:
                self.assertEqual(b.container_id(), self.CID)
                self.assertIn("--no-trunc", c.call_args_list[0].args[0])
                self.assertIn("label=com.docker.compose.project=ix-authentik-catalog", c.call_args_list[0].args[0])
                self.assertIn("label=com.docker.compose.service=postgres", c.call_args_list[0].args[0])

    def test_reject_multiple(self):
        for value in (self.CID + "\n" + "b" * 64, "123456abcdef", ""):
            with patch.object(b, "capture", return_value=value):
                with self.assertRaises(ValueError):
                    b.container_id()

    def test_reject_wrong_image(self):
        digest = "@sha256:" + "a" * 64
        for image in ("postgres:latest", "postgres:18.7-trixie",
                      "postgres:19.1-trixie" + digest,
                      "postgres:18.7-alpine" + digest,
                      "example.com/library/postgres:18.7-trixie" + digest,
                      "postgres:18.7-trixie@sha256:invalid"):
            with self.subTest(image=image), patch.object(b, "capture", side_effect=[self.CID, image]):
                with self.assertRaises(ValueError):
                    b.container_id()

    def test_reject_wrong_mount(self):
        with patch.object(b, "capture", side_effect=[self.CID, self.IMAGE, "[]"]):
            with self.assertRaises(ValueError):
                b.container_id()

    def test_database_major_and_identity(self):
        with patch.object(b, "capture", side_effect=[
                "pg_dump (PostgreSQL) 18.8 (Debian 18.8-1)",
                "pg_restore (PostgreSQL) 18.8", "180008"]) as capture:
            b.verify_database(self.CID)
            args = capture.call_args_list[-1].args[0]
            self.assertIn("999:999", args)
            self.assertIn('test "$POSTGRES_USER" = authentik', args[-1])
            self.assertIn('test "$POSTGRES_DB" = authentik', args[-1])
            self.assertIn('SHOW server_version_num', args[-1])
            self.assertIn('--no-password', args[-1])
            self.assertIn('--no-psqlrc', args[-1])

    def test_reject_wrong_server_and_client_versions(self):
        good = ["pg_dump (PostgreSQL) 18.8", "pg_restore (PostgreSQL) 18.8", "180008"]
        for index, bad in ((0, "pg_dump (PostgreSQL) 19.1"),
                           (1, "pg_restore (PostgreSQL) 17.9"),
                           (2, "190001"), (2, "170009"), (2, ""),
                           (2, "180008\n190001")):
            values = good.copy()
            values[index] = bad
            with self.subTest(index=index, bad=bad), patch.object(b, "capture", side_effect=values):
                with self.assertRaises(ValueError):
                    b.verify_database(self.CID)
        with patch.object(b, "capture", side_effect=good[:2] + [
                subprocess.CalledProcessError(1, ["psql"])]):
            with self.assertRaises(subprocess.CalledProcessError):
                b.verify_database(self.CID)


class ArchiveTests(unittest.TestCase):
    def test_publish_only_after_catalog_and_mount_checks(self):
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d)
            steps = []
            def fake_run(args, **kw):
                if "pg_dump" in args[-1]:
                    self.assertIn("--no-password", args[-1])
                    self.assertIn("999:999", args)
                    self.assertIn('--port="${PGPORT:-5432}"', args[-1])
                    self.assertIn('--dbname="$POSTGRES_DB"', args[-1])
                    self.assertIn('--username="$POSTGRES_USER"', args[-1])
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
            self.assertTrue(files[0].name.startswith("authentik-pg18-"))
            self.assertEqual(files[0].read_bytes(), b"PGDMP test")
            self.assertEqual(files[0].stat().st_mode & 0o077, 0)

    def test_failed_catalog_does_not_publish(self):
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d)
            def fake_run(args, **kw):
                if "pg_dump" in args[-1]:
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
                if "pg_dump" in args[-1]:
                    kw["stdout"].write(b"PGDMP test")
            def fail():
                raise ValueError("mount changed")
            with patch.object(b, "run", side_effect=fake_run):
                with self.assertRaises(ValueError):
                    b.create_archive("123456abcdef", dest, fail)
            self.assertEqual(list(dest.iterdir()), [])



class CronNotificationTests(unittest.TestCase):
    def test_backup_result_streams_and_exit_status(self):
        import contextlib
        import importlib
        import io
        import sys

        for app in ("semaphore", "romm", "authentik", "mealie"):
            helper = importlib.import_module(app + "_db_backup")
            for failure in (False, True):
                with self.subTest(app=app, failure=failure):
                    out, err = io.StringIO(), io.StringIO()
                    result = {"operation": app + "-db-backup", "passed": True, "bytes": 100}
                    options = ({"side_effect": ValueError("PRIVATE DETAIL")}
                               if failure else {"return_value": result})
                    with patch.object(sys, "argv", ["helper", "backup"]), \
                            patch.object(helper, "backup", **options), \
                            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        status = helper.main()
                    self.assertEqual(status, 1 if failure else 0)
                    if failure:
                        self.assertEqual(out.getvalue(), "")
                        payload = json.loads(err.getvalue())
                        self.assertFalse(payload["passed"])
                        self.assertNotIn("PRIVATE DETAIL", err.getvalue())
                    else:
                        self.assertEqual(err.getvalue(), "")
                        payload = json.loads(out.getvalue())
                        self.assertEqual(payload, result)
                    self.assertEqual(payload["operation"], app + "-db-backup")

            out, err = io.StringIO(), io.StringIO()
            with self.subTest(app=app, invocation="invalid"), \
                    patch.object(sys, "argv", ["helper", "invalid"]), \
                    patch.object(helper, "backup") as backup, \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(helper.main(), 2)
                backup.assert_not_called()
                self.assertEqual(out.getvalue(), "")
                self.assertFalse(json.loads(err.getvalue())["passed"])


if __name__ == "__main__":
    unittest.main()
