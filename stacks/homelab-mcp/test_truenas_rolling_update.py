"""Offline unit tests for the fixed rolling-image diagnostic."""
import asyncio
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import truenas_rolling_update as rolling

D1 = "sha256:" + "1" * 64
D2 = "sha256:" + "2" * 64



def romm_recovery_fixture():
    refs = {"romm": "rommapp/romm:latest@" + D1, "romm-db": "mariadb:13.0@" + D2}
    # Independent fixture: do not derive expected paths from implementation.
    appdata = "/mnt/NVMe/appdata/romm"
    library = "/mnt/USB_Storage_Space/subvol-105-disk-1/data/apps/romm"
    mounts = {
        "romm": [("bind", appdata + "/resources", "/romm/resources"),
                 ("bind", appdata + "/redis", "/redis-data"),
                 ("bind", library, "/romm/library"),
                 ("bind", library + "/assets", "/romm/assets"),
                 ("bind", library + "/config", "/romm/config"),
                 ("volume", None, "/romm")],
        "romm-db": [("bind", appdata + "/database", "/var/lib/mysql")],
    }
    return {"id": "romm", "custom_app": True, "state": "RUNNING",
            "active_workloads": {"container_details": [
                {"service_name": service, "id": str(i + 1) * 64, "state": "running",
                 "image": ref, "volume_mounts": [
                     {"type": kind, "source": source or "/private/docker/volume",
                      "destination": dest}
                     for kind, source, dest in mounts[service]]}
                for i, (service, ref) in enumerate(refs.items())]}}


class RommRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_layout_rejects_changed_missing_duplicate_and_extra_mounts(self):
        app = romm_recovery_fixture()
        rolling.romm_layout(app)
        for change in ("source", "old_sata", "missing", "duplicate", "extra", "volume"):
            changed = copy.deepcopy(app)
            mounts = changed["active_workloads"]["container_details"][0]["volume_mounts"]
            if change == "source":
                mounts[0]["source"] = "/mnt/unreviewed"
            elif change == "old_sata":
                mounts[0]["source"] = "/mnt/USB_Storage_Space/appdata/romm/resources"
            elif change == "missing":
                mounts.pop()
            elif change == "duplicate":
                mounts[-1] = mounts[0]
            elif change == "extra":
                mounts.append({"type": "bind", "source": "/mnt/unreviewed", "destination": "/extra"})
            else:
                mounts[-1]["type"] = "bind"
            with self.assertRaises(ValueError):
                rolling.romm_layout(changed)

    async def test_all_metadata_checks_never_authorize_updates(self):
        app = romm_recovery_fixture()
        with patch.object(rolling.tn, "_installed_app", AsyncMock(return_value=app)), \
             patch.object(rolling, "romm_roots", AsyncMock(return_value=True)), \
             patch.object(rolling, "romm_replication_evidence", AsyncMock(return_value=True)) as replica, \
             patch.object(rolling, "romm_archive_metadata", AsyncMock(return_value=True)), \
             patch.object(rolling, "romm_restore_metadata", AsyncMock(return_value=True)), \
             patch.object(rolling, "romm_private_metadata", AsyncMock(return_value=True)), \
             patch.object(rolling, "romm_legacy_metadata", AsyncMock(return_value=True)), \
             patch.object(rolling, "romm_legacy_cron_metadata", AsyncMock(return_value=True)):
            result = await rolling.romm_recovery_preflight()
        self.assertTrue(all(result["checks"].values()))
        replica.assert_awaited_once_with()
        self.assertEqual(result["expected_appdata_source"], "NVMe/appdata/romm")
        self.assertEqual(result["expected_appdata_replica"], "Backup/NVMe-appdata/romm")
        self.assertEqual(result["expected_replication_task"], 3)
        self.assertEqual(result["mount_classes"]["unclassified_volume"], ["/romm"])
        self.assertFalse(result["execution_ready"])
        self.assertFalse(result["volume_contents_classified"])
        self.assertFalse(result["legacy_copy_verified"])
        self.assertFalse(result["private_config_recovery_verified"])
        self.assertFalse(result["full_application_restore_verified"])
        self.assertIn("ROMM_VOLUME_CONTENTS_UNCLASSIFIED", result["blockers"])
        self.assertNotIn("/private/docker/volume", str(result))

    async def test_unavailable_evidence_and_changed_container_fail_closed(self):
        app = romm_recovery_fixture()
        changed = copy.deepcopy(app)
        changed["active_workloads"]["container_details"][0]["id"] = "a" * 64
        with patch.object(rolling.tn, "_installed_app", AsyncMock(side_effect=[app, changed])), \
             patch.object(rolling, "romm_roots", AsyncMock(return_value=True)), \
             patch.object(rolling, "romm_replication_evidence", AsyncMock(return_value=False)), \
             patch.object(rolling, "romm_archive_metadata", AsyncMock(return_value=True)), \
             patch.object(rolling, "romm_restore_metadata", AsyncMock(return_value=True)), \
             patch.object(rolling, "romm_private_metadata", AsyncMock(side_effect=RuntimeError("private exception"))), \
             patch.object(rolling, "romm_legacy_metadata", AsyncMock(return_value=True)), \
             patch.object(rolling, "romm_legacy_cron_metadata", AsyncMock(return_value=True)):
            result = await rolling.romm_recovery_preflight()
        self.assertFalse(result["checks"]["stable_exact_runtime_mounts"])
        self.assertIsNone(result["mount_classes"])
        self.assertIsNone(result["checks"]["private_env_source_metadata"])
        self.assertIn("RECENT_MATCHING_APPDATA_REPLICA_UNVERIFIED", result["blockers"])
        self.assertNotIn("private exception", str(result))
        self.assertFalse(result["execution_ready"])

    async def test_replication_requires_current_nvme_task_and_all_four_matches(self):
        snap = "auto-2026-12-24_04-15"
        nvme = {"id": 3, "source_datasets": ["NVMe/appdata"],
                "target_dataset": "Backup/NVMe-appdata", "enabled": True,
                "recursive": True, "auto": True, "direction": "PUSH",
                "transport": "LOCAL", "state": {"state": "FINISHED",
                    "last_snapshot": "NVMe/appdata/qbittorrent@" + snap},
                "job": {"state": "SUCCESS"}}
        sata = dict(nvme, id=1, source_datasets=["USB_Storage_Space/appdata"],
                    target_dataset="Backup/appdata", state={"state": "FINISHED",
                        "last_snapshot": "USB_Storage_Space/appdata/romm@" + snap})
        leaves = ["romm", "romm/database", "romm/resources", "romm/redis"]
        expected = [("NVMe/appdata/" + leaf, "Backup/NVMe-appdata/" + leaf, snap)
                    for leaf in leaves]
        with patch.object(rolling.tn, "_read", AsyncMock(return_value=[sata, nvme])) as read, \
             patch.object(rolling, "replicated_snapshot", AsyncMock(return_value=True)) as match:
            self.assertTrue(await rolling.romm_replication_evidence())
            read.assert_awaited_once_with("replication.query", [])
            self.assertEqual([c.args for c in match.await_args_list], expected)
            for missing in range(4):
                match.reset_mock(side_effect=True)
                match.side_effect = [i != missing for i in range(4)]
                self.assertFalse(await rolling.romm_replication_evidence())
        for tasks in ([sata], [dict(nvme, id=1)], [nvme, nvme],
                      [dict(nvme, state=sata["state"])],
                      [dict(nvme, job={"state": "RUNNING"})]):
            with patch.object(rolling.tn, "_read", AsyncMock(return_value=tasks)), \
                 patch.object(rolling, "replicated_snapshot", AsyncMock(return_value=True)) as match:
                self.assertFalse(await rolling.romm_replication_evidence())
                match.assert_not_awaited()

    async def test_fixed_source_roots_include_parent(self):
        with patch.object(rolling.tn, "_dataset_root_stat", AsyncMock()) as root:
            self.assertTrue(await rolling.romm_roots())
            self.assertEqual([c.args[0] for c in root.await_args_list],
                             ["NVMe/appdata/romm" + suffix for suffix in
                              ("", "/database", "/resources", "/redis")])

    async def test_private_metadata_is_fixed_and_requires_same_mount(self):
        base = "/mnt/" + rolling.ROMM_ROOT + "/private"
        async def read(method, params):
            self.assertEqual(method, "filesystem.stat")
            path = params[0]
            self.assertIn(path, (base, base + "/romm.env", base + "/database.env"))
            directory = path == base
            return {"realpath": path, "type": "DIRECTORY" if directory else "FILE",
                    "is_mountpoint": False, "uid": 0, "acl": False,
                    "mode": 0o700 if directory else 0o600, "mount_id": 1,
                    "size": 100, "nlink": 1, "mtime": 1}
        with patch.object(rolling.tn, "_dataset_root_stat", AsyncMock(return_value={"stat": {"mount_id": 1}})), \
             patch.object(rolling.tn, "_read", AsyncMock(side_effect=read)) as rpc:
            self.assertTrue(await rolling.romm_private_metadata(rolling.ROMM_ROOT))
            self.assertEqual(rpc.await_count, 3)
            for path in ("arbitrary", "USB_Storage_Space/appdata/romm", "Backup/appdata/romm"):
                with self.assertRaises(ValueError):
                    await rolling.romm_private_metadata(path)
            base = "/mnt/Backup/NVMe-appdata/romm/private"
            self.assertTrue(await rolling.romm_private_metadata("Backup/NVMe-appdata/romm"))
            self.assertEqual(rpc.await_count, 6)
            base = "/mnt/NVMe/appdata/romm/private"
        with patch.object(rolling.tn, "_dataset_root_stat", AsyncMock(return_value={"stat": {"mount_id": 2}})), \
             patch.object(rolling.tn, "_read", AsyncMock(side_effect=read)):
            with self.assertRaises(ValueError):
                await rolling.romm_private_metadata(rolling.ROMM_ROOT)


class RollingImageTests(unittest.TestCase):
    def test_cache_matches_exact_tag_not_old_version(self):
        rows = [
            {"id": D1, "repo_tags": ["postgres:16.16-trixie"],
             "repo_digests": ["postgres@" + D1], "update_available": True},
            {"id": D2, "repo_tags": ["docker.io/library/postgres:16-trixie"],
             "repo_digests": ["docker.io/library/postgres@" + D2], "update_available": False},
        ]
        self.assertEqual(rolling.cached_image(rows, "library/postgres", "16-trixie"),
                         {"image_config_id": D2, "repo_digests": [D2], "update_flag": False})
        self.assertIsNone(rolling.cached_image(rows + [rows[1]], "library/postgres", "16-trixie"))

    def test_platform_index_rejects_ambiguous_or_wrong_platform(self):
        amd = {"platform": {"architecture": "amd64", "os": "linux"}, "digest": D1}
        arm = {"platform": {"architecture": "arm64", "os": "linux"}, "digest": D2}
        self.assertEqual(rolling.platform_descriptor({"manifests": [amd, arm]}), D1)
        for rows in ([arm], [amd, amd], []):
            with self.assertRaises(ValueError):
                rolling.platform_descriptor({"manifests": rows})

    def test_runtime_refs_require_exact_services(self):
        spec = rolling.PROFILES["semaphore"]
        app = {"custom_app": True, "state": "RUNNING", "active_workloads": {
            "container_details": [
                {"service_name": "postgres", "image": "postgres:16-trixie", "state": "running"},
                {"service_name": "semaphore", "image": "semaphoreui/semaphore:latest", "state": "running"},
            ]}}
        self.assertEqual(set(rolling.runtime_refs(app, spec)), {"postgres", "semaphore"})
        row = app["active_workloads"]["container_details"][0]
        row["image"] = "docker.io/library/postgres:16-trixie@" + D1
        self.assertEqual(rolling.runtime_refs(app, spec)["postgres"], "postgres:16-trixie@" + D1)
        for bad in ("postgres:17", "postgres:16-trixie@sha256:bad",
                    "other/postgres:16-trixie@" + D1):
            row["image"] = bad
            with self.assertRaises(ValueError):
                rolling.runtime_refs(app, spec)

    def test_reject_unapproved_registry_or_profile(self):
        with self.assertRaises(ValueError):
            asyncio.run(rolling.registry_candidate("library/postgres", "17"))
        with self.assertRaises(ValueError):
            asyncio.run(rolling.preflight("homelab-mcp"))


class PreflightTests(unittest.IsolatedAsyncioTestCase):
    async def test_preflight_never_authorizes_execution(self):
        app = pilot_fixture()[1]["app"]
        archive = {"archive_metadata_verified": True, "fresh_within_36h": True}
        restore = {"evidence_metadata_verified": True, "last_success_within_8d": True,
                   "latest_attempt": {"state": "RESTORE_VERIFIED"}}
        candidate = {"image_config_id": D2}
        with patch.object(rolling.tn, "_installed_app", AsyncMock(return_value=app)), \
             patch.object(rolling.tn, "_read", AsyncMock(return_value=[])), \
             patch.object(rolling.tn, "_db_archive_evidence", AsyncMock(return_value=archive)), \
             patch.object(rolling.tn, "_db_restore_evidence", AsyncMock(return_value=restore)), \
             patch.object(rolling, "replication_evidence", AsyncMock(return_value=True)), \
             patch.object(rolling, "registry_candidate", AsyncMock(return_value=candidate)):
            result = await rolling.preflight("semaphore")
        self.assertTrue(result["fresh_archive"])
        self.assertTrue(result["latest_restore_verified"])
        self.assertTrue(result["recent_matching_replica_snapshots"])
        self.assertFalse(result["execution_ready"])
        self.assertTrue(all(not i["running_image_id_verified"] for i in result["images"]))



D3 = "sha256:" + "3" * 64
D4 = "sha256:" + "4" * 64


def pilot_fixture():
    refs = {"semaphore": "semaphoreui/semaphore:latest@" + D1,
            "postgres": "postgres:16-trixie@" + D2,
            "prepare": "semaphoreui/semaphore:v2.20.23@" + D4}
    before = {"services": {key: {"image": ref} for key, ref in refs.items()}}
    before["services"]["semaphore"]["environment"] = {"PRIVATE": "do-not-return"}
    after = copy.deepcopy(before)
    after["services"]["semaphore"]["image"] = "semaphoreui/semaphore:latest@" + D3
    # Independent fixture: never derive expected storage paths from the implementation.
    mounts = {"semaphore": ("NVMe/appdata/semaphore/config", "/persistent"),
              "prepare": ("NVMe/appdata/semaphore/config", "/persistent"),
              "postgres": ("NVMe/appdata/semaphore/database", "/var/lib/postgresql/data")}
    ids = {"semaphore": "a" * 64, "postgres": "b" * 64}
    app = {"id": "semaphore", "custom_app": True, "state": "RUNNING", "config": before,
           "active_workloads": {"container_details": [
               {"service_name": key, "id": ids.get(key, "c" * 64), "image": ref,
                "state": "exited" if key == "prepare" else "running",
                "volume_mounts": [{"source": "/mnt/" + mounts[key][0],
                                   "destination": mounts[key][1], "type": "bind"}]}
               for key, ref in refs.items()]}}
    images = {"semaphore": {"running_identity": {"image_config_id": D1},
                            "registry_candidate": {"image_config_id": D3}},
              "postgres": {"running_identity": {"image_config_id": D2}}}
    private = {"before": before, "after": after, "images": images,
               "container_ids": ids, "app": app}
    backup = {"job_id": 42, "state": "COMPLETE", "new_archive_utc": rolling.tn._utc_now().isoformat()}
    snapshots = [[ds + "@before-rolling-semaphore-42", i + 1, 1900000000]
                 for i, ds in enumerate(("NVMe/appdata/semaphore/config",
                                         "NVMe/appdata/semaphore/database"))]
    preview = {"image_changes": [{"service": "semaphore", "before": refs["semaphore"],
                                 "after": after["services"]["semaphore"]["image"]}],
               "plan_id": "f" * 64, "blockers": []}
    return preview, private, backup, snapshots


class SemaphoreStorageTests(unittest.IsolatedAsyncioTestCase):
    async def test_replica_requires_nvme_task_and_all_three_identities(self):
        app = pilot_fixture()[1]["app"]
        snap = "auto-2026-12-25_04-15"
        nvme = {"id": 3, "source_datasets": ["NVMe/appdata"],
                "target_dataset": "Backup/NVMe-appdata", "enabled": True,
                "recursive": True, "auto": True, "direction": "PUSH",
                "transport": "LOCAL", "state": {"state": "FINISHED",
                    "last_snapshot": "NVMe/appdata/semaphore@" + snap},
                "job": {"state": "SUCCESS"}}
        sata = dict(nvme, id=1, source_datasets=["USB_Storage_Space/appdata"],
                    target_dataset="Backup/appdata", state={"state": "FINISHED",
                        "last_snapshot": "USB_Storage_Space/appdata/semaphore@" + snap})
        expected = [("NVMe/appdata/" + leaf, "Backup/NVMe-appdata/" + leaf, snap)
                    for leaf in ("semaphore", "semaphore/config", "semaphore/database")]
        with patch.object(rolling.tn, "_read", AsyncMock(return_value=[sata, nvme])) as read, \
             patch.object(rolling, "replicated_snapshot", AsyncMock(return_value=True)) as match:
            self.assertTrue(await rolling.semaphore_replication_evidence(app))
            read.assert_awaited_once_with("replication.query", [])
            self.assertEqual([c.args for c in match.await_args_list], expected)
            for missing in range(3):
                match.reset_mock(side_effect=True)
                match.side_effect = [i != missing for i in range(3)]
                self.assertFalse(await rolling.semaphore_replication_evidence(app))
        for tasks in ([sata], [dict(nvme, id=1)], [nvme, nvme],
                      [dict(nvme, state=sata["state"])],
                      [dict(nvme, job={"state": "RUNNING"})]):
            with patch.object(rolling.tn, "_read", AsyncMock(return_value=tasks)), \
                 patch.object(rolling, "replicated_snapshot", AsyncMock(return_value=True)) as match:
                self.assertFalse(await rolling.semaphore_replication_evidence(app))
                match.assert_not_awaited()

    async def test_reject_old_or_mixed_mounts_before_replica_lookup(self):
        for service_index in range(3):
            app = pilot_fixture()[1]["app"]
            mount = app["active_workloads"]["container_details"][service_index]["volume_mounts"][0]
            mount["source"] = mount["source"].replace("/mnt/NVMe/", "/mnt/USB_Storage_Space/")
            with patch.object(rolling, "replication_evidence", AsyncMock()) as replica:
                with self.assertRaises(ValueError):
                    await rolling.semaphore_replication_evidence(app)
                replica.assert_not_awaited()

    async def test_cold_points_require_nvme_and_backup_not_sata(self):
        backup = pilot_fixture()[2]
        created = int(rolling.tn._utc_now().timestamp())
        backup["new_archive_utc"] = rolling.datetime.fromtimestamp(
            created - 60, rolling.timezone.utc).isoformat()
        pools = [{"name": name, "status": "ONLINE", "healthy": True}
                 for name in ("NVMe", "Backup")]
        async def read(method, args):
            if method == "pool.query":
                return pools
            if method == "pool.dataset.query":
                return []
            if method == "pool.snapshot.query":
                ident = args[0][0][2]
                return [{"id": ident, "properties": {"guid": {"rawvalue": 123},
                                                    "creation": {"rawvalue": created}}}]
            raise AssertionError(method)
        with patch.object(rolling.tn, "_read", AsyncMock(side_effect=read)), \
             patch.object(rolling.tn, "_exact_dataset", AsyncMock(return_value={
                 "available": {"rawvalue": 3 * 1024**3}})) as dataset:
            points = await rolling.cold_points(backup)
            self.assertEqual([p[0] for p in points], [
                "NVMe/appdata/semaphore/config@before-rolling-semaphore-42",
                "NVMe/appdata/semaphore/database@before-rolling-semaphore-42"])
            self.assertEqual([c.args[0] for c in dataset.await_args_list], [
                "NVMe/appdata/semaphore/config", "Backup/NVMe-appdata/semaphore/config",
                "NVMe/appdata/semaphore/database", "Backup/NVMe-appdata/semaphore/database"])
            pools[0]["name"] = "USB_Storage_Space"
            dataset.reset_mock()
            with self.assertRaises(ValueError):
                await rolling.cold_points(backup)
            dataset.assert_not_awaited()


class ExecutionPilotTests(unittest.IsolatedAsyncioTestCase):
    def test_disabled_and_fixed_scope(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(rolling.exec_enabled("semaphore"))
            for name in ("romm", "homelab-mcp", "../semaphore", "postgres"):
                with self.assertRaises(ValueError):
                    rolling.exec_enabled(name)
        with self.assertRaises(ValueError):
            rolling.exec_path("../bad")

    def test_exact_app_image_only_and_mounts(self):
        _, private, _, _ = pilot_fixture()
        prepare = rolling.exact_pilot_config(private)
        rolling.exact_runtime_mounts(private["app"], prepare)
        changed = copy.deepcopy(private)
        changed["after"]["services"]["postgres"]["image"] = "postgres:16-trixie@" + D3
        with self.assertRaises(ValueError):
            rolling.exact_pilot_config(changed)
        changed = copy.deepcopy(private)
        changed["after"]["services"]["semaphore"]["environment"]["PRIVATE"] = "changed"
        with self.assertRaises(ValueError):
            rolling.exact_pilot_config(changed)
        changed = copy.deepcopy(private)
        changed["app"]["active_workloads"]["container_details"][0]["volume_mounts"][0]["source"] = "/mnt/Other"
        with self.assertRaises(ValueError):
            rolling.exact_runtime_mounts(changed["app"], prepare)

    async def test_missing_review_never_submits(self):
        with patch.dict("os.environ", {"TRUENAS_ADMIN_ENABLED": "true",
                        "TRUENAS_ROLLING_SEMAPHORE_ENABLED": "true"}, clear=True), \
             patch.object(rolling.tn, "_admin_exchange", AsyncMock()) as write:
            with self.assertRaises(ValueError):
                await rolling.execute("semaphore", "wrong", release_reviewed=True)
            write.assert_not_awaited()

    async def test_no_plan_and_missing_recovery_fail_closed(self):
        preview, private, backup, _ = pilot_fixture()
        with patch.object(rolling, "_private_plan", AsyncMock(return_value=(preview, None))), \
             patch.object(rolling, "tracked_backup", AsyncMock(return_value=backup)):
            result, ctx = await rolling.execution_context("semaphore")
            self.assertFalse(result["plan_available"])
            self.assertIsNone(ctx)
        with patch.object(rolling, "_private_plan", AsyncMock(return_value=(preview, private))), \
             patch.object(rolling, "tracked_backup", AsyncMock(return_value=backup)), \
             patch.object(rolling, "cold_points", AsyncMock(side_effect=ValueError)):
            result, ctx = await rolling.execution_context("semaphore")
            self.assertFalse(result["plan_available"])
            self.assertIsNone(ctx)

    async def test_submission_fenced_and_private(self):
        preview, private, backup, snapshots = pilot_fixture()
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(rolling, "EXEC_ROOT", Path(tmp)), \
             patch.dict("os.environ", {"TRUENAS_ADMIN_ENABLED": "true",
                        "TRUENAS_ROLLING_SEMAPHORE_ENABLED": "true"}, clear=True), \
             patch.object(rolling, "_private_plan", AsyncMock(return_value=(preview, private))), \
             patch.object(rolling, "tracked_backup", AsyncMock(return_value=backup)), \
             patch.object(rolling, "cold_points", AsyncMock(return_value=snapshots)), \
             patch.object(rolling.tn, "_read", AsyncMock(return_value=[private["app"]])), \
             patch.object(rolling.tn, "_write_credentials"):
            result, _ = await rolling.execution_context("semaphore")
            self.assertTrue(result["plan_available"])
            self.assertNotIn("do-not-return", str(result))
            plan_id = result["plan_id"]
            async def submit(method, params):
                row = rolling.exec_load(plan_id)
                self.assertEqual(row["state"], "PENDING")
                self.assertIsNone(row["job_id"])
                self.assertNotIn("do-not-return", str(row))
                self.assertEqual(method, "app.update")
                self.assertEqual(params, ["semaphore", {"custom_compose_config": private["after"]}])
                return 101
            with patch.object(rolling.tn, "_admin_exchange", AsyncMock(side_effect=submit)) as write:
                with self.assertRaises(ValueError):
                    await rolling.execute("semaphore", "wrong", True, True)
                write.assert_not_awaited()
                submitted = await rolling.execute("semaphore", result["confirmation"], True, True)
                self.assertEqual(submitted["job_id"], 101)
                self.assertFalse(rolling.prior_clear(42))
                with self.assertRaises(ValueError):
                    await rolling.execute("semaphore", result["confirmation"], True, True)
                write.assert_awaited_once()
            with patch.object(rolling, "exec_job", AsyncMock(return_value="SUCCESS")), \
                 patch.object(rolling, "target_verified", AsyncMock(return_value=False)):
                status = await rolling._exec_status("semaphore", plan_id)
                self.assertEqual(status["state"], "SUCCESS")
                self.assertFalse(status["runtime_verified"])
            with patch.object(rolling, "target_verified", AsyncMock(return_value=True)):
                status = await rolling._exec_status("semaphore", plan_id)
                self.assertEqual(status["state"], "VERIFIED")
                with self.assertRaises(ValueError):
                    await rolling.finish("semaphore", plan_id, "finish:semaphore:" + plan_id, True)
                post = {**backup, "job_id": 43, "submitted_at": rolling.tn._utc_now().isoformat(),
                        "new_archive_utc": rolling.tn._utc_now().isoformat()}
                with patch.object(rolling, "tracked_backup", AsyncMock(return_value=post)):
                    done = await rolling.finish("semaphore", plan_id, "finish:semaphore:" + plan_id, True)
                    self.assertEqual(done["state"], "COMPLETE")
                self.assertTrue(rolling.prior_clear(44))
                self.assertFalse(rolling.prior_clear(42))

    async def test_ambiguous_write_fences_future_attempts(self):
        preview, private, backup, snapshots = pilot_fixture()
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(rolling, "EXEC_ROOT", Path(tmp)), \
             patch.dict("os.environ", {"TRUENAS_ADMIN_ENABLED": "true",
                        "TRUENAS_ROLLING_SEMAPHORE_ENABLED": "true"}, clear=True), \
             patch.object(rolling, "_private_plan", AsyncMock(return_value=(preview, private))), \
             patch.object(rolling, "tracked_backup", AsyncMock(return_value=backup)), \
             patch.object(rolling, "cold_points", AsyncMock(return_value=snapshots)), \
             patch.object(rolling.tn, "_read", AsyncMock(return_value=[private["app"]])), \
             patch.object(rolling.tn, "_write_credentials"), \
             patch.object(rolling.tn, "_admin_exchange", AsyncMock(side_effect=RuntimeError)) as write:
            result, _ = await rolling.execution_context("semaphore")
            with self.assertRaises(RuntimeError):
                await rolling.execute("semaphore", result["confirmation"], True, True)
            self.assertFalse(rolling.prior_clear(99))
            status = await rolling._exec_status("semaphore", result["plan_id"])
            self.assertEqual(status["state"], "SUBMISSION_UNKNOWN")
            with self.assertRaises(ValueError):
                await rolling.execute("semaphore", result["confirmation"], True, True)
            write.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
