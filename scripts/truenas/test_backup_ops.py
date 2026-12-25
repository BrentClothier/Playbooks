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
    def test_fixed_nvme_and_legacy_split(self):
        import romm_recovery_diagnostic as romm
        self.assertEqual(romm.APPDATA, Path("/mnt/NVMe/appdata/romm"))
        self.assertEqual(romm.REPLICA, Path("/mnt/Backup/NVMe-appdata/romm"))
        self.assertEqual(romm.MOUNTS, {
            ("bind", "/mnt/NVMe/appdata/romm/resources", "/romm/resources"),
            ("bind", "/mnt/NVMe/appdata/romm/redis", "/redis-data"),
            ("bind", "/mnt/USB_Storage_Space/subvol-105-disk-1/data/apps/romm", "/romm/library"),
            ("bind", "/mnt/USB_Storage_Space/subvol-105-disk-1/data/apps/romm/assets", "/romm/assets"),
            ("bind", "/mnt/USB_Storage_Space/subvol-105-disk-1/data/apps/romm/config", "/romm/config"),
        })
        self.assertEqual(romm.COPY, Path("/mnt/Backup/applications/apps/romm"))
        for old in (Path("/mnt/USB_Storage_Space/appdata/romm"),
                    Path("/mnt/Backup/appdata/romm")):
            with patch.object(romm, "mounted_dataset") as mounted:
                with self.assertRaises(ValueError):
                    romm.env_bytes(old, "romm.env", [])
                mounted.assert_not_called()

    def test_old_sata_env_definition_rejected_for_both_services(self):
        import romm_recovery_diagnostic as romm
        for service, name in romm.SERVICE_FILES.items():
            data = b"".join(key.encode() + b"=fixture\n"
                            for key in sorted(romm.REQUIRED_KEYS[service]))
            entry = {"path": str(romm.APPDATA / "private" / name), "format": "raw"}
            self.assertTrue(romm.expected_env(service, {"env_file": [entry]}, data))
            entry["path"] = "/mnt/USB_Storage_Space/appdata/romm/private/" + name
            with self.assertRaises(ValueError):
                romm.expected_env(service, {"env_file": [entry]}, data)

    def test_smoke_helper_pins_match_reviewed_repository_bytes(self):
        import romm_app_restore_smoke as smoke
        directory = Path(__file__).resolve().parent
        for name, pin in smoke.HELPERS.items():
            self.assertEqual(smoke.blob((directory / (name + ".py")).read_bytes()), pin)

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



class RommPrivateConfigTests(unittest.TestCase):
    def test_raw_env_and_explicit_override(self):
        import romm_recovery_diagnostic as romm
        data = b"DB_NAME=romm\nDB_USER=user\nDB_PASSWD=a=$literal\nROMM_AUTH_SECRET_KEY='raw'\n"
        entry = {"path": str(romm.APPDATA / "private/romm.env"), "format": "raw"}
        config = {"env_file": [entry], "environment": {"DB_HOST": "romm-db"}}
        values = romm.expected_env("romm", config, data)
        self.assertEqual(values["DB_PASSWD"], "a=$literal")
        self.assertEqual(values["ROMM_AUTH_SECRET_KEY"], "'raw'")
        self.assertEqual(values["DB_HOST"], "romm-db")
        for bad in (data + b"DB_NAME=duplicate\n", data + b"unset OTHER\n", b"X=a\r\n"):
            with self.assertRaises(ValueError):
                romm.raw_env(bad)
        for changed in (dict(entry, path="/etc/passwd"), dict(entry, format="dotenv"),
                        dict(entry, required=False)):
            with self.assertRaises(ValueError):
                romm.expected_env("romm", {"env_file": [changed]}, data)
        with self.assertRaises(ValueError):
            romm.expected_env("romm", dict(config, environment={"DB_HOST": "$UNKNOWN"}), data)
        with self.assertRaises(ValueError):
            romm.runtime_env(["A=1", "A=2"])

    def test_pin_requires_actual_matching_image_and_retained_digest(self):
        import romm_recovery_diagnostic as romm
        image = "sha256:" + "a" * 64
        digest = "sha256:" + "b" * 64
        info = {"id": image, "os": "linux", "architecture": "amd64",
                "digests": ["docker.io/rommapp/romm@" + digest]}
        self.assertEqual(romm.retained_image_pin("romm", "rommapp/romm:latest", image, info),
                         "rommapp/romm:latest@" + digest)
        for bad in (dict(info, id=digest), dict(info, architecture="arm64"),
                    dict(info, digests=[]),
                    dict(info, digests=info["digests"] + ["rommapp/romm@" + image])):
            with self.assertRaises(ValueError):
                romm.retained_image_pin("romm", "rommapp/romm:latest", image, bad)
        with self.assertRaises(ValueError):
            romm.retained_image_pin("romm", "rommapp/romm:latest@" + image, image, info)

    def test_bundle_preserves_original_and_changes_only_images(self):
        import json
        import copy
        import romm_recovery_diagnostic as romm
        config = {"services": {"romm": {"image": romm.SERVICE_REFS["romm"],
                                        "environment": {"SECRET": "never-output"}},
                               "romm-db": {"image": romm.SERVICE_REFS["romm-db"]}}}
        files = {"romm.env": b"private", "database.env": b"private-db"}
        identities = {s: {"retained_pin": ref + "@sha256:" + "a" * 64}
                      for s, ref in romm.SERVICE_REFS.items()}
        original = copy.deepcopy(config)
        payload = romm.bundle_payload(config, files, identities)
        self.assertEqual(json.loads(payload["compose-original.json"]), original)
        pinned = copy.deepcopy(original)
        for s in identities:
            pinned["services"][s]["image"] = identities[s]["retained_pin"]
        self.assertEqual(json.loads(payload["compose-pinned.json"]), pinned)
        self.assertEqual(config, original)
        self.assertEqual(payload["romm.env"], files["romm.env"])
        with patch.object(romm, "collect_config", return_value=(config, files, identities)), \
             patch.object(romm, "publish_bundle", return_value="private-bundle") as publish:
            result = romm.capture_configuration()
        publish.assert_called_once_with(payload)
        self.assertTrue(result["private_bundle_readback_verified"])
        self.assertFalse(result["execution_ready"])
        self.assertFalse(result["full_application_restore_verified"])
        self.assertNotIn("never-output", str(result))
        self.assertNotIn("private-db", str(result))

    def test_changed_replica_or_runtime_blocks_capture_before_publication(self):
        import romm_recovery_diagnostic as romm
        config = {"services": {"romm": {}, "romm-db": {}}}
        mounts = lambda p, rows: (1, 1, 1) if p == romm.APPDATA else (2, 2, 2)
        with patch.object(romm, "runtime", return_value=("a", "b", "c")), \
             patch.object(romm, "mount_rows", return_value=[]), \
             patch.object(romm, "mounted_dataset", side_effect=mounts), \
             patch.object(romm, "read_private_compose", return_value=config), \
             patch.object(romm, "env_bytes", side_effect=lambda p, n, rows:
                          b"source" if p == romm.APPDATA else b"replica"), \
             patch.object(romm, "collect_service") as service:
            with self.assertRaises(ValueError):
                romm.collect_config()
            service.assert_not_called()
        with patch.object(romm, "collect_config", side_effect=ValueError("secret")), \
             patch.object(romm, "publish_bundle") as publish:
            with self.assertRaises(ValueError):
                romm.capture_configuration()
            publish.assert_not_called()

    def test_default_diagnostic_does_not_publish(self):
        import romm_recovery_diagnostic as romm
        with patch.object(romm.os, "geteuid", return_value=0), \
             patch.object(romm.os, "umask"), \
             patch.object(romm.sys, "argv", ["diagnostic"]), \
             patch.object(romm, "inspect_all", return_value={"diagnostic_completed": True}), \
             patch.object(romm, "capture_configuration") as capture, \
             patch("builtins.print"):
            self.assertEqual(romm.main(), 0)
        capture.assert_not_called()



class RommAppRestoreSmokeTests(unittest.TestCase):
    def test_scratch_args_no_external_network_or_host_mounts(self):
        import romm_app_restore_smoke as smoke
        image = "sha256:" + "a" * 64
        db = "b" * 64
        for service, declared, owner in (
                ("romm-db", {"/var/lib/mysql"}, None),
                ("romm", {"/romm", "/romm/assets", "/redis-data"}, db)):
            args, command, paths = smoke.container_args(service, "token", image, declared, owner)
            self.assertIn("--pull=never", args)
            self.assertIn("--memory=1536m", args)
            self.assertIn("--memory-swap=1536m", args)
            self.assertIn("--log-driver=none", args)
            self.assertIn("--network=none" if owner is None else "--network=container:" + db, args)
            self.assertTrue(declared <= paths)
            self.assertNotIn("--privileged", args)
            self.assertNotIn("--publish", args)
            self.assertNotIn("--mount", args)
            self.assertNotIn("-v", args)
        with self.assertRaises(ValueError):
            smoke.container_args("romm", "token", image, set(), "host")

    def test_isolation_rejects_unexpected_mounts_and_network(self):
        import copy
        import romm_app_restore_smoke as smoke
        image = "sha256:" + "a" * 64
        host = {"NetworkMode": "none", "IpcMode": "private", "Memory": smoke.MEMORY_BYTES,
                "MemorySwap": smoke.MEMORY_BYTES, "RestartPolicy": {"Name": "no"},
                "LogConfig": {"Type": "none"}, "Tmpfs": {"/tmp": "rw"},
                "ReadonlyRootfs": True, "SecurityOpt": ["no-new-privileges:true"],
                "PidsLimit": 256, "NanoCpus": 1000000000}
        info = {"Image": image, "HostConfig": host, "Mounts": []}
        smoke.isolated(info, image, "none", {"/tmp"})
        for key, value in (("NetworkMode", "host"), ("Privileged", True),
                           ("Binds", ["/etc:/etc"]), ("PortBindings", {"8080/tcp": [{}]}),
                           ("Memory", 0), ("MemorySwap", 0), ("CapAdd", ["NET_ADMIN"])):
            bad = copy.deepcopy(info)
            bad["HostConfig"][key] = value
            with self.assertRaises(ValueError):
                smoke.isolated(bad, image, "none", {"/tmp"})
        with self.assertRaises(ValueError):
            smoke.isolated(dict(info, Mounts=[{"Type": "volume", "Destination": "/tmp"}]),
                           image, "none", {"/tmp"})

    def test_memory_gate_blocks_before_archive_or_container(self):
        import contextlib
        import romm_app_restore_smoke as smoke
        from unittest.mock import Mock
        verifier = Mock()
        with patch.object(smoke, "load_bundle", return_value=({}, {})), \
             patch.object(smoke, "cached_image", return_value=("image", set())), \
             patch.object(smoke, "restore_lock", return_value=contextlib.nullcontext()), \
             patch.object(smoke, "memory_gate", side_effect=ValueError("blocked")), \
             patch.object(smoke, "scratch") as scratch:
            result = smoke.run("bundle", None, verifier)
        self.assertFalse(result["passed"])
        self.assertEqual(result["failed_stage"], "memory_preflight")
        self.assertFalse(result["execution_ready"])
        verifier.archive.assert_not_called()
        scratch.assert_not_called()

    def test_success_is_still_only_a_smoke_test(self):
        import contextlib
        import datetime
        import io
        import romm_app_restore_smoke as smoke
        from unittest.mock import Mock
        stamp = datetime.datetime.now(datetime.timezone.utc)
        verifier = Mock()
        verifier.archive.return_value = contextlib.nullcontext((io.BytesIO(b"sql"), stamp, 3))
        verifier.digest.return_value = b"digest"
        with patch.object(smoke, "load_bundle", return_value=({}, {})), \
             patch.object(smoke, "cached_image", return_value=("image", set())), \
             patch.object(smoke, "restore_lock", return_value=contextlib.nullcontext()), \
             patch.object(smoke, "memory_gate"), \
             patch.object(smoke, "scratch", side_effect=[contextlib.nullcontext("db"),
                                                        contextlib.nullcontext("app")]), \
             patch.object(smoke, "wait_db"), patch.object(smoke, "wait_app"), \
             patch.object(smoke, "inventory", return_value=(43, 100)), \
             patch.object(smoke, "sql", return_value="1"), \
             patch.object(smoke, "docker", return_value=""):
            result = smoke.run("bundle", None, verifier)
        self.assertTrue(result["passed"])
        self.assertTrue(result["application_heartbeat_verified"])
        self.assertTrue(result["cleanup_verified"])
        for key in ("full_application_restore_verified", "saved_compose_deployed",
                    "library_assets_config_recovered", "oidc_tested", "execution_ready"):
            self.assertFalse(result[key])


if __name__ == "__main__":
    unittest.main()
