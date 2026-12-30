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
