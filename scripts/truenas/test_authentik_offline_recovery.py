import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import authentik_offline_recovery as a


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bundle = self.root / "authentik-20261128T123456123456Z"
        self.bundle.mkdir()
        self.config = {"PG_DB": "authentik", "PG_USER": "authentik",
                       "PG_PASSWORD": "private", "AUTHENTIK_SECRET_KEY": "private",
                       "AUTHENTIK_VERSION": "2025.8.3",
                       "POSTGRES_IMAGE": "postgres@sha256:" + "a"*64}
        (self.bundle / "runtime.json").write_text(json.dumps(self.config))
        self.tar("postgres.tar", "./PG_VERSION", b"16\n")
        self.tar("redis.tar", "./dump.rdb", b"example")
        self.manifest()
        # Test pure validation in a temporary directory; production permission
        # checks are separately tested against a rejected symlink.
        self.guard = patch.object(a, "private")
        self.guard.start()
        self.addCleanup(self.guard.stop)

    def tar(self, filename, name, data):
        with tarfile.open(self.bundle / filename, "w") as t:
            m = tarfile.TarInfo(name)
            m.size = len(data)
            t.addfile(m, io.BytesIO(data))

    def manifest(self):
        (self.bundle / "manifest.json").write_text(json.dumps({
            "format": 1, "files": {n: {"bytes": (self.bundle/n).stat().st_size,
                                    "sha256": a.sha(self.bundle/n)} for n in a.FILES}}))

    def test_valid_bundle_is_not_restore_proof(self):
        r = a.verify_bundle(self.bundle)
        self.assertTrue(r["checksum_verified"])
        self.assertFalse(r["restore_tested"])
        self.assertNotIn("private", str(r))

    def test_changed_archive_rejected(self):
        with (self.bundle/"postgres.tar").open("ab") as f:
            f.write(b"changed")
        with self.assertRaises(ValueError):
            a.verify_bundle(self.bundle)

    def test_wrong_major_rejected(self):
        self.tar("postgres.tar", "./PG_VERSION", b"17")
        self.manifest()
        with self.assertRaises(ValueError):
            a.verify_bundle(self.bundle)

    def test_traversal_rejected_even_with_valid_hash(self):
        self.tar("redis.tar", "../escape", b"bad")
        self.manifest()
        with self.assertRaises(ValueError):
            a.verify_bundle(self.bundle)

    def test_unpinned_image_rejected(self):
        self.config["POSTGRES_IMAGE"] = "postgres:latest"
        (self.bundle/"runtime.json").write_text(json.dumps(self.config))
        self.manifest()
        with self.assertRaises(ValueError):
            a.verify_bundle(self.bundle)

    def test_extra_file_rejected(self):
        (self.bundle/"unexpected").touch()
        with self.assertRaises(ValueError):
            a.verify_bundle(self.bundle)

    def test_tree_rejects_symlink(self):
        (self.root/"link").symlink_to(self.bundle)
        with self.assertRaises(ValueError):
            a.check_tree(self.root)

    def test_backup_requires_mount(self):
        with patch.object(a.os.path, "ismount", return_value=False):
            with self.assertRaises(ValueError):
                a.verify_backup(self.bundle.name)

    def test_bundle_name_validation(self):
        self.assertIsNone(a.STAMP.fullmatch("../escape"))

    def test_only_stopped_exact_agent_parent_allowed(self):
        root = Path("/var/lib/docker")
        c = {"Name": "/portainer_agent", "Config": {"Image": "portainer/agent:2.45.1"},
             "State": {"Status": "exited", "Running": False, "Restarting": False, "Pid": 0}}
        m = {"Type": "bind", "Source": str(root/"volumes"),
             "Destination": "/var/lib/docker/volumes"}
        self.assertTrue(a.quiesced_agent_parent(c, m, root))
        self.assertFalse(a.quiesced_agent_parent(c, dict(m, Source=str(root/"volumes"/"authentik_authentik_postgres")), root))
        self.assertFalse(a.quiesced_agent_parent(dict(c, Name="/other"), m, root))
        self.assertFalse(a.quiesced_agent_parent(dict(c, State={"Status": "running", "Running": True}), m, root))
        self.assertFalse(a.quiesced_agent_parent(dict(c, Config={"Image": "other"}), m, root))
