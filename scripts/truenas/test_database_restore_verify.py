import datetime as dt
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import database_restore_verify as restore


class RestoreTests(unittest.TestCase):
    def test_latest_exact_name_and_freshness(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("semaphore-20261209T100000000000Z.dump",
                         "semaphore-20261208T100000000000Z.dump",
                         "unrelated.dump"):
                (root / name).touch()
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                now = dt.datetime(2026, 12, 9, 12, tzinfo=dt.timezone.utc)
                stamp, name = restore.latest_name(fd, "semaphore-", ".dump", now)
                self.assertEqual(name, "semaphore-20261209T100000000000Z.dump")
                with self.assertRaises(ValueError):
                    restore.latest_name(fd, "semaphore-", ".dump", now + dt.timedelta(days=3))
                with self.assertRaises(ValueError):
                    restore.latest_name(fd, "semaphore-", ".dump", now - dt.timedelta(days=1))
            finally:
                os.close(fd)

    def test_reviewed_database_build_identity(self):
        cases = {
            "semaphore": ("postgres", "sha256:ed7ec702e8139f8857382358c4cdd18602c4f57bfc30e03d7f53ddc1ca3fe4e5",
                          "/var/lib/postgresql/data"),
            "romm": ("mariadb", "sha256:9606a92b7a4a4fb20c177fbb90fd08d7b60b8aa7a25c22107c6fafcc7d430c2f",
                     "/var/lib/mysql"),
        }
        for app, (repo, ident, data) in cases.items():
            ref = restore.PROFILES[app][2]
            digest_ref = repo + "@" + ref.split("@")[1]
            image = {"Id": ident, "RepoDigests": [digest_ref], "Config": {"Volumes": {data: {}}}}
            with patch.object(restore, "docker", return_value=json.dumps([image])) as call:
                self.assertEqual(restore.local_image(app), (ident, data))
                call.assert_called_once_with(["image", "inspect", digest_ref], capture=True)
            for changed in ({**image, "Id": "sha256:" + "f"*64},
                            {**image, "RepoDigests": [repo + "@sha256:" + "f"*64]},
                            {**image, "Config": {"Volumes": {"/unexpected": {}}}}):
                with patch.object(restore, "docker", return_value=json.dumps([changed])):
                    with self.assertRaises(ValueError):
                        restore.local_image(app)

    def test_pg18_catalog_rebuild_digest(self):
        digest = "sha256:5bf055c7e002b432aea71501b03b09c53097f68e4456a87529efb48637fae579"
        ident = "sha256:" + "a" * 64
        for app in ("authentik", "mealie"):
            self.assertEqual(restore.PROFILES[app][2], "postgres:18.7-trixie@" + digest)
            image = {"Id": ident, "RepoDigests": ["postgres@" + digest],
                     "Config": {"Volumes": {"/var/lib/postgresql": {}}}}
            with patch.object(restore, "docker", return_value=json.dumps([image])) as call:
                self.assertEqual(restore.local_image(app), (ident, "/var/lib/postgresql"))
                call.assert_called_once_with(["image", "inspect", "postgres@" + digest], capture=True)
            with patch.object(restore, "docker", return_value=json.dumps([
                    {**image, "RepoDigests": ["postgres@sha256:" + "b" * 64]}])):
                with self.assertRaises(ValueError):
                    restore.local_image(app)

    def test_command_scope(self):
        for app in restore.PROFILES:
            args = restore.create_args(app, "sha256:" + "a"*64, "/test-data", "token")
            for flag in ("--network=none", "--pull=never", "--read-only",
                         "--security-opt=no-new-privileges", "--log-driver=none"):
                self.assertIn(flag, args)
            for forbidden in ("--privileged", "--volume", "-v", "--mount", "-p", "--publish", "--env-file"):
                self.assertNotIn(forbidden, args)
            self.assertIn("/test-data:rw,nosuid,nodev,size=2g", args)
            if app != "romm":
                r = restore.restore_args("cid", app)
                self.assertIn("--exit-on-error", r)
                self.assertIn("--single-transaction", r)
                self.assertIn("--no-owner", r)
                self.assertIn("--no-acl", r)
            else:
                self.assertIn("--binary-mode", restore.restore_args("cid", app))

    def test_isolation_rejects_host_access(self):
        good = {"Image": "image", "HostConfig": {"NetworkMode": "none",
                "ReadonlyRootfs": True, "Tmpfs": {"/data": "rw"}},
                "Mounts": [{"Type": "tmpfs"}]}
        restore.verify_isolation(good, "image", "/data")
        for key, value in (("NetworkMode", "host"), ("Privileged", True),
                           ("Binds", ["/mnt:/mnt"]), ("PortBindings", {"80/tcp": []}),
                           ("Devices", ["device"]), ("ReadonlyRootfs", False),
                           ("Tmpfs", {})):
            changed = {**good, "HostConfig": {**good["HostConfig"], key: value}}
            with self.assertRaises(ValueError):
                restore.verify_isolation(changed, "image", "/data")
        with self.assertRaises(ValueError):
            restore.verify_isolation({**good, "Mounts": [{"Type": "volume"}]}, "image", "/data")

    def test_archive_digest_rewinds(self):
        buf = io.BytesIO(b"opaque")
        first = restore.digest(buf)
        self.assertEqual(buf.tell(), 0)
        self.assertEqual(restore.digest(buf), first)

    def test_inventory_counts_and_rejects_unsafe_names(self):
        with patch.object(restore, "query", side_effect=["users\nrecipes", "2", "5"]):
            self.assertEqual(restore.inventory("cid", "mealie"), (2, 7))
        with patch.object(restore, "query", return_value="users;drop"):
            with self.assertRaises(ValueError):
                restore.inventory("cid", "mealie")
        with patch.object(restore, "query", return_value=""):
            with self.assertRaises(ValueError):
                restore.inventory("cid", "romm")

    def test_failed_import_not_a_success(self):
        import contextlib
        @contextlib.contextmanager
        def archive(app):
            yield io.BytesIO(b"opaque"), dt.datetime.now(dt.timezone.utc), 6
        @contextlib.contextmanager
        def scratch(app):
            yield "cid"
        with patch.object(restore, "archive", archive), patch.object(restore, "scratch", scratch), \
                patch.object(restore, "ready"), patch.object(restore, "docker", side_effect=subprocess.CalledProcessError(1, "test")):
            out = restore.verify("semaphore")
            self.assertFalse(out["passed"])
            self.assertFalse(out["restore_tested"])
            self.assertEqual(out["failed_stage"], "import")


if __name__ == "__main__":
    unittest.main()
