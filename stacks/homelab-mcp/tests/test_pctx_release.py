"""Offline tests: no live NAS, registry, credentials or application updates."""
import copy
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import truenas_pctx_release as p

OLD = p.refs_for("sha256:" + "1" * 64, "sha256:" + "2" * 64)
NEW = p.refs_for("sha256:" + "3" * 64, "sha256:" + "4" * 64)
COMMIT = "5" * 40
IDS = {name: str(i + 1) * 64 for i, name in enumerate(p.NETWORKS)}
BASELINE = {"snapshot": "auto-2025-01-02_04-15", "guid": 42, "creation": 1735791300,
            "env_metadata_hash": "6" * 64}


def fixture():
    cfg = {"services": {}, "networks": {
        "execution": {"internal": True}, "ingress": {"internal": True},
        "nas_read": {"driver": "bridge"}, "tunnel_egress": {"driver": "bridge"}}}
    for name, networks in p.NETWORKS.items():
        s = {"image": p.TUNNEL if name == "tunnel" else OLD[name],
             "networks": {n: None for n in networks}, "restart": "unless-stopped",
             "env_file": [{"path": "/mnt/NVMe/appdata/homelab-pctx-pilot/native.fixture/" + name + ".env",
                           "format": "raw", "required": True}]}
        if name != "tunnel":
            s.update(read_only=True, cap_drop=["ALL"], security_opt=["no-new-privileges:true"],
                     user="10001:10001")
        cfg["services"][name] = s
    refs, paths = p.config_layout(cfg)
    return cfg, refs, paths, IDS.copy()


class LayoutTests(unittest.TestCase):
    def test_exact_two_fields_and_no_mutation(self):
        cfg, _, _, _ = fixture()
        saved = copy.deepcopy(cfg)
        after = p.candidate(cfg, NEW)
        self.assertEqual(cfg, saved)
        for name, ref in OLD.items():
            after["services"][name]["image"] = ref
        self.assertEqual(after, cfg)

    def test_truenas_empty_ipam_preserved_without_normalizing_config(self):
        cfg, _, _, _ = fixture()
        for net in cfg["networks"].values():
            net["ipam"] = {}
        saved = copy.deepcopy(cfg)
        p.config_layout(cfg)
        after = p.candidate(cfg, NEW)
        self.assertEqual(cfg, saved)
        self.assertEqual(after["networks"], saved["networks"])
        for name, ref in OLD.items():
            after["services"][name]["image"] = ref
        self.assertEqual(after, saved)
        for invalid in (None, [], {"config": []}, {"driver": "default"},
                        {"config": [{"subnet": "172.30.0.0/24"}]},
                        {"config": [{"gateway": "172.30.0.1"}]}):
            bad = copy.deepcopy(saved)
            bad["networks"]["execution"]["ipam"] = invalid
            with self.subTest(ipam=invalid), self.assertRaises(ValueError):
                p.config_layout(bad)
        for change in ({"internal": False}, {"external": True},
                       {"name": "unreviewed"}, {"driver": "host"}):
            bad = copy.deepcopy(saved)
            bad["networks"]["execution"].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                p.config_layout(bad)

    def test_reject_unsafe_layouts_and_digests(self):
        for key, value in (("privileged", True), ("ports", ["80:80"]),
                           ("volumes", ["/:/host"]), ("environment", {"SECRET": "private"}),
                           ("cap_add", ["ALL"]), ("network_mode", "host"),
                           ("env_file", [{"path": "/etc/passwd", "format": "raw"}]),
                           ("networks", ["execution", "nas_read"])):
            cfg, _, _, _ = fixture()
            cfg["services"]["pctx"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                p.config_layout(cfg)
        cfg, _, _, _ = fixture()
        cfg["networks"]["ingress"]["internal"] = False
        with self.assertRaises(ValueError):
            p.config_layout(cfg)
        cfg, _, _, _ = fixture()
        cfg["services"]["tunnel"]["image"] = "unreviewed"
        with self.assertRaises(ValueError):
            p.config_layout(cfg)
        for bad in ("latest", "https://example.invalid", "sha256:" + "g" * 64):
            with self.assertRaises(ValueError):
                p.refs_for(bad, NEW["pctx"])
        with self.assertRaises(ValueError):
            p.candidate(fixture()[0], {"diagnostics": NEW["pctx"], "pctx": NEW["diagnostics"]})
        self.assertIn("homelab-pctx", p.tn._PROTECTED_APPS)


class ReleaseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = patch.object(p, "ROOT", Path(self.tmp.name))
        self.root.start()
        self.addCleanup(self.root.stop)
        self.env = patch.dict(os.environ, {"TRUENAS_ADMIN_ENABLED": "true",
                                         "TRUENAS_PCTX_RELEASE_ENABLED": "true"}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.live = fixture()
        for name, value in (("current", self.live), ("recovery", BASELINE), ("published_pair", 123),
                            ("retained_pair", None)):
            mock = patch.object(p, name, AsyncMock(return_value=value))
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)

    async def test_preview_redacts_private_config_and_is_disabled_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            result = await p.preview(COMMIT, NEW)
        self.assertTrue(result["plan_available"])
        self.assertFalse(result["enabled"])
        self.assertFalse(result["execution_ready"])
        self.assertNotIn("native.fixture", str(result))
        self.assertNotIn("container_ids", str(result))
        self.assertEqual(list(p.ROOT.iterdir()), [])

    async def test_guarded_submit_and_uncertain_submission_fence(self):
        public, plan, after = await p.context(COMMIT, NEW)
        from contextlib import asynccontextmanager
        session = AsyncMock()
        session.call.return_value = []
        @asynccontextmanager
        async def use(_):
            yield session
        async def fail(method, args):
            self.assertEqual(method, "app.update")
            self.assertEqual(args, ["homelab-pctx", {"custom_compose_config": after}])
            rec = p.load(public["plan_id"])
            self.assertEqual(rec["phase"], "PENDING")
            self.assertIsNone(rec["job_id"])
            self.assertNotIn("native.fixture", str(rec))
            raise RuntimeError("synthetic uncertain submission")
        with patch.object(p.tn, "_write_credentials", return_value=("fake", "fake", "fake")), \
             patch.object(p.tn._ADMIN_SESSION, "use", side_effect=use), \
             patch.object(p.tn, "_admin_exchange", AsyncMock(side_effect=fail)) as write:
            with self.assertRaises(ValueError):
                await p.submit(public["confirmation"], False, True, COMMIT, NEW)
            with patch.dict(os.environ, {}, clear=True), self.assertRaises(ValueError):
                await p.submit(public["confirmation"], True, True, COMMIT, NEW)
            with self.assertRaises(RuntimeError):
                await p.submit("wrong", True, True, COMMIT, NEW)
            write.assert_not_awaited()
            with self.assertRaises(RuntimeError):
                await p.submit(public["confirmation"], True, True, COMMIT, NEW)
            with self.assertRaises(RuntimeError):
                await p.submit(public["confirmation"], True, True, COMMIT, NEW)
            write.assert_awaited_once()
        self.assertFalse((await p.preview(COMMIT, NEW))["plan_available"])

    async def test_source_drift_and_active_job_block_write(self):
        public, _, _ = await p.context(COMMIT, NEW)
        from contextlib import asynccontextmanager
        session = AsyncMock()
        @asynccontextmanager
        async def use(_):
            yield session
        session.call.return_value = [{"id": 99}]
        with patch.object(p.tn, "_write_credentials", return_value=("fake", "fake", "fake")), \
             patch.object(p.tn._ADMIN_SESSION, "use", side_effect=use), \
             patch.object(p.tn, "_admin_exchange", AsyncMock()) as write:
            with self.assertRaises(RuntimeError):
                await p.submit(public["confirmation"], True, True, COMMIT, NEW)
            session.call.return_value = []
            drift = copy.deepcopy(self.live)
            drift[0]["services"]["pctx"]["restart"] = "always"
            self.current.side_effect = [self.live, self.live, drift]
            with self.assertRaises(RuntimeError):
                await p.submit(public["confirmation"], True, True, COMMIT, NEW)
            write.assert_not_awaited()
        self.assertEqual(list(p.ROOT.iterdir()), [])

    async def test_status_finish_rollback_are_exact_and_separate(self):
        public, plan, after = await p.context(COMMIT, NEW)
        rec = {"plan_id": public["plan_id"], "plan": plan, "phase": "PENDING",
               "job_id": 42, "submitted_at": datetime.now(timezone.utc).isoformat()}
        p.save(p.receipt_path(public["plan_id"]), rec, initial=True)
        with patch.object(p, "job_state", AsyncMock(return_value="FAILED")):
            self.assertFalse((await p.preview(rollback_of=public["plan_id"]))["plan_available"])
        new_live = (after, NEW, self.live[2], {n: "a" * 64 for n in IDS})
        with patch.object(p, "job_state", AsyncMock(return_value="SUCCESS")):
            out = await p.status(public["plan_id"])
            self.assertFalse(out["runtime_references_verified"])
            self.current.return_value = new_live
            with self.assertRaises(ValueError):
                await p.finish(public["plan_id"], "finish:pctx:" + public["plan_id"], True, False)
            out = await p.finish(public["plan_id"], "finish:pctx:" + public["plan_id"], True, True)
            self.assertEqual(out["state"], "COMPLETE")
        rollback, _, original = await p.context(rollback_of=public["plan_id"])
        self.assertEqual(original, self.live[0])
        self.assertTrue(rollback["confirmation"].startswith("pctx-rollback:"))
        self.retained_pair.assert_awaited_once_with(OLD)
        drift = copy.deepcopy(new_live)
        drift[0]["services"]["pctx"]["restart"] = "always"
        self.current.return_value = drift
        self.assertFalse((await p.preview(rollback_of=public["plan_id"]))["plan_available"])

    async def test_verified_pending_release_can_be_rolled_back_without_false_finish(self):
        public, plan, after = await p.context(COMMIT, NEW)
        original_id = public["plan_id"]
        rec = {"plan_id": original_id, "plan": plan, "phase": "PENDING",
               "job_id": 42, "submitted_at": datetime.now(timezone.utc).isoformat()}
        p.save(p.receipt_path(original_id), rec, initial=True)
        self.current.return_value = (after, NEW, self.live[2], {n: "a" * 64 for n in IDS})
        with patch.object(p, "job_state", AsyncMock(return_value="SUCCESS")):
            rollback, rp, original = await p.context(rollback_of=original_id)
            self.assertEqual(original, self.live[0])
            self.assertEqual(p.load(original_id)["phase"], "PENDING")
            self.assertFalse((await p.preview(COMMIT, OLD))["plan_available"])
            rid = rollback["plan_id"]
            rr = {"plan_id": rid, "plan": rp, "phase": "PENDING",
                  "job_id": 43, "submitted_at": datetime.now(timezone.utc).isoformat()}
            p.save(p.receipt_path(rid), rr, initial=True)
            self.current.return_value = self.live
            with self.assertRaises(ValueError):
                p.prior_clear()
            await p.finish(rid, "finish:pctx:" + rid, True, True)
            p.prior_clear()
            self.assertEqual(p.load(original_id)["phase"], "PENDING")
            self.assertEqual(p.load(rid)["phase"], "COMPLETE")

    async def test_current_rejects_wrong_application_and_mounts(self):
        self.current.side_effect = None
        # Call the real function via the class module saved before mocking.
        cfg, _, _, ids = self.live
        app = {"id": p.APP, "custom_app": True, "state": "RUNNING", "config": cfg,
               "active_workloads": {"volumes": [], "container_details": [
                   {"service_name": n, "id": ident, "state": "running", "volume_mounts": [],
                    "image": p.TUNNEL if n == "tunnel" else OLD[n]} for n, ident in ids.items()]}}
        with patch.object(p.tn, "_read", AsyncMock(return_value=[app])):
            await REAL_CURRENT()
            app["id"] = "homelab-mcp"
            with self.assertRaises(ValueError):
                await REAL_CURRENT()
            app["id"] = p.APP
            app["active_workloads"]["container_details"][0]["volume_mounts"] = [{"source": "/"}]
            with self.assertRaises(ValueError):
                await REAL_CURRENT()


REAL_CURRENT = p.current


class EvidenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_registry_digest_and_fixed_host(self):
        index = {"schemaVersion": 2, "manifests": [
            {"platform": {"architecture": "amd64", "os": "linux"}, "digest": "sha256:" + "8" * 64}]}
        manifest = {"schemaVersion": 2, "config": {"digest": "sha256:" + "9" * 64}}
        expected = NEW["pctx"].split("@")[1]
        with patch.object(p, "bounded_json", AsyncMock(side_effect=[
            ({"token": "fixture"}, None, None), (index, expected, expected),
            (manifest, "sha256:" + "8" * 64, "sha256:" + "8" * 64)])) as read:
            await p.manifest(None, "pctx", COMMIT, NEW["pctx"])
            urls = [call.args[1] for call in read.await_args_list]
            self.assertEqual(urls, ["https://ghcr.io/token",
                "https://ghcr.io/v2/brentclothier/homelab-pctx/manifests/" + COMMIT,
                "https://ghcr.io/v2/brentclothier/homelab-pctx/manifests/sha256:" + "8" * 64])
        with patch.object(p, "bounded_json", AsyncMock(side_effect=[
            ({"token": "fixture"}, None, None), (index, expected, "sha256:" + "0" * 64)])):
            with self.assertRaises(ValueError):
                await p.manifest(None, "pctx", COMMIT, NEW["pctx"])

    async def test_successful_main_release_required(self):
        row = {"head_sha": COMMIT, "head_branch": "main", "event": "push",
               "status": "completed", "conclusion": "success", "id": 42}
        jobs = {"total_count": 2, "jobs": [
            {"name": name, "status": "completed", "conclusion": "success"}
            for name in ("validate", "publish")]}
        async def read(client, url, **kwargs):
            return (jobs if url.endswith("/jobs") else {"workflow_runs": [row]}, None, None)
        with patch.object(p, "bounded_json", AsyncMock(side_effect=read)), \
             patch.object(p, "manifest", AsyncMock()) as manifest:
            self.assertEqual(await p.published_pair(COMMIT, NEW), 42)
            self.assertEqual(manifest.await_count, 2)
            jobs["jobs"][1]["conclusion"] = "skipped"
            with self.assertRaises(ValueError):
                await p.published_pair(COMMIT, NEW)
            jobs["jobs"][1]["conclusion"] = "success"
            row["event"] = "pull_request"
            with self.assertRaises(ValueError):
                await p.published_pair(COMMIT, NEW)
            self.assertEqual(manifest.await_count, 2)

    async def test_exact_replica_metadata_and_fresh_guid(self):
        _, _, paths, _ = fixture()
        now = int(datetime.now(timezone.utc).timestamp())
        stamp = now - 100
        mismatched = False
        changed_file = False
        snap = "auto-2025-01-02_04-15"
        async def read(method, params):
            if method == "pool.query":
                return [{"name": name, "status": "ONLINE", "healthy": True}
                        for name in ("NVMe", "Backup")]
            if method == "replication.query":
                return [{"id": 3, "enabled": True, "recursive": True, "auto": True,
                         "direction": "PUSH", "transport": "LOCAL",
                         "source_datasets": ["NVMe/appdata"], "target_dataset": "Backup/NVMe-appdata",
                         "state": {"state": "FINISHED", "last_snapshot": "NVMe/appdata@" + snap},
                         "job": {"state": "SUCCESS"}}]
            if method == "pool.snapshot.query":
                ident = params[0][0][2]
                guid = 43 if mismatched and ident.startswith("Backup/") else 42
                return [{"id": ident, "properties": {"guid": {"rawvalue": str(guid)},
                                                    "creation": {"rawvalue": str(stamp)}}}]
            if method == "filesystem.stat":
                path = params[0]
                file = path.endswith(".env")
                return {"realpath": path, "type": "FILE" if file else "DIRECTORY",
                        "is_mountpoint": False, "uid": 0, "acl": False,
                        "mount_id": 2 if path.startswith("/mnt/Backup/") else 1,
                        "mode": 0o600 if file else 0o700, "nlink": 1, "size": 12,
                        "mtime": now if changed_file and file else stamp - 1}
            raise AssertionError(method)
        async def dataset(name):
            return {"readonly": {"rawvalue": "on" if name == p.REPLICA else "off"}}
        async def root(name):
            return {"stat": {"mount_id": 2 if name == p.REPLICA else 1}}
        with patch.object(p.tn, "_read", AsyncMock(side_effect=read)), \
             patch.object(p.tn, "_exact_dataset", AsyncMock(side_effect=dataset)), \
             patch.object(p.tn, "_dataset_root_stat", AsyncMock(side_effect=root)):
            result = await p.recovery(paths)
            self.assertEqual(result["guid"], 42)
            mismatched = True
            with self.assertRaises(ValueError):
                await p.recovery(paths)
            mismatched = False
            changed_file = True
            with self.assertRaises(ValueError):
                await p.recovery(paths)
