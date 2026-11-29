import unittest
from pathlib import Path
from unittest.mock import patch
import authentik_restore_test as a

class RestoreTests(unittest.TestCase):
    def test_container_is_isolated(self):
        args = a.container_args("postgres@sha256:"+"a"*64, Path("/scratch/data"),
                                Path("/scratch/hba"), "test", a.server_args())
        for flag in ("--network=none", "--read-only", "--cap-drop=ALL", "--pull=never"):
            self.assertIn(flag, args)
        self.assertNotIn("-p", args)
        self.assertNotIn("--privileged", args)
        self.assertNotIn("/var/run/docker.sock", str(args))
        self.assertIn("listen_addresses=", args)

    def test_unpinned_image_rejected(self):
        with self.assertRaises(ValueError):
            a.checked_image("postgres:latest")

    def test_inventory_counts(self):
        with patch.object(a, "psql", side_effect=["alpha\nbeta", "2", "3"]):
            self.assertEqual(a.inventory("id", "user", "db"), {"alpha":2,"beta":3})

    def test_bad_identifier_rejected(self):
        with patch.object(a, "psql", return_value="bad; drop"):
            with self.assertRaises(ValueError):
                a.inventory("id","user","db")

    def test_no_tables_rejected(self):
        with patch.object(a, "psql", return_value=""):
            with self.assertRaises(ValueError):
                a.inventory("id","user","db")

    def test_restore_requires_verified_bundle(self):
        with patch.object(a.recovery, "verify_backup", side_effect=ValueError("bad")):
            with patch.object(a, "docker") as docker:
                with self.assertRaises(ValueError):
                    a.restore("bad")
                docker.assert_not_called()
