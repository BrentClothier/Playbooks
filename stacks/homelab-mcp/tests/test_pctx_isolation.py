"""Offline checks for host verifier and private marker reader; no live commands."""
import copy
from datetime import datetime, timezone, timedelta
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import truenas_pctx_release as p

spec = importlib.util.spec_from_file_location("host_isolation",
    Path(__file__).resolve().parents[3] / "scripts/truenas/pctx_isolation_verify.py")
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
BINDING = "a" * 64


def marker(state="PASS", stamp=NOW-timedelta(seconds=30), binding=BINDING):
    return "isolation-v1--" + state + "--" + stamp.strftime("%Y%m%dT%H%M%S%fZ") + "--" + binding + ".evidence"


def docker_fixture():
    cs = {}
    nets = {}
    for idx, key in enumerate(host.PROJECTS, 1):
        cs[key] = {"Id": str(idx)*64, "Image": "fixture", "State": {"StartedAt": "now", "Pid": idx},
                   "HostConfig": {"PortBindings": {}, "Privileged": False, "ReadonlyRootfs": True,
                     "CapDrop": ["ALL"], "SecurityOpt": ["no-new-privileges:true"], "PidMode": ""},
                   "Config": {"User": "10001:10001"}, "Mounts": [],
                   "NetworkSettings": {"Networks": {}}}
    for idx, (name, (internal, members)) in enumerate(host.NETWORKS.items(), 1):
        full = host.PREFIX + name
        nets[name] = {"Name": full, "Id": str(idx+4)*64, "Driver": "bridge", "Internal": internal,
                      "EnableIPv6": False, "Containers": {cs[k]["Id"]: {} for k in members}}
        for j, k in enumerate(sorted(members), 2):
            cs[k]["NetworkSettings"]["Networks"][full] = {
                "NetworkID": nets[name]["Id"], "IPAddress": f"172.30.{idx}.{j}"}
    cs["admin"]["NetworkSettings"]["Networks"]["admin"] = {"IPAddress": "172.31.0.2"}
    cs["diagnostics"]["Config"]["Env"] = ["DIAGNOSTICS_TRUENAS_URL=https://fixture.invalid",
                                           "DIAGNOSTICS_TRUENAS_API_KEY=PRIVATE"]
    return cs, nets


class HostTests(unittest.TestCase):
    def test_boundary_checks_and_binding(self):
        cs, nets = docker_fixture()
        self.assertTrue(all(host.boundary_checks(cs, nets).values()))
        ids = {k: c["Id"] for k, c in cs.items()}
        self.assertEqual(host.digest(ids), p.fingerprint(ids))
        for mutator in (
            lambda c,n: n["execution"].update(Internal=False),
            lambda c,n: n["ingress"]["Containers"].update({"unexpected": {}}),
            lambda c,n: c["pctx"]["NetworkSettings"]["Networks"].update({"unexpected": {}}),
            lambda c,n: c["pctx"]["HostConfig"].update(CapAdd=["NET_ADMIN"]),
            lambda c,n: c["diagnostics"]["HostConfig"].update(Privileged=True),
            lambda c,n: c["tunnel"]["HostConfig"].update(PortBindings={"1/tcp": [{}]}),
            lambda c,n: n["execution"].update(EnableIPv6=True),
        ):
            c,n = copy.deepcopy(cs),copy.deepcopy(nets)
            mutator(c,n)
            self.assertFalse(all(host.boundary_checks(c,n).values()))

    def test_positive_baselines_required(self):
        cs, _ = docker_fixture()
        with patch.object(host, "resolved_ipv4", return_value=["192.0.2.1"]), \
             patch.object(host, "host_reachable", return_value=False), \
             patch.object(host, "probe", return_value=False):
            result = host.connectivity_checks(cs, "192.0.2.2")
        self.assertFalse(result["admin_blocked"])
        self.assertFalse(result["nas_api_blocked"])
        self.assertFalse(result["external_blocked"])

    def test_runtime_drift_is_unverified(self):
        cs, nets = docker_fixture()
        changed = copy.deepcopy(cs)
        changed["pctx"]["State"]["Pid"] = 999
        with patch.object(host, "inspect", side_effect=[cs, changed]), \
             patch.object(host, "network_inventory", return_value=nets), \
             patch.object(host, "connectivity_checks", return_value={"fixed": True}):
            state, _, checks = host.verify("192.0.2.2")
        self.assertEqual((state, checks), ("UNVERIFIED", {}))

    def test_no_probe_if_boundary_fails(self):
        cs, nets = docker_fixture()
        nets["execution"]["Internal"] = False
        with patch.object(host, "inspect", return_value=cs), \
             patch.object(host, "network_inventory", return_value=nets), \
             patch.object(host, "connectivity_checks") as probe:
            state, _, checks = host.verify("192.0.2.2")
        self.assertEqual(state, "FAIL")
        self.assertFalse(checks["network_execution"])
        probe.assert_not_called()


class MarkerTests(unittest.TestCase):
    def test_valid_and_negative(self):
        submitted = NOW - timedelta(minutes=2)
        row = {"mtime": (NOW-timedelta(seconds=1)).timestamp()}
        valid = p.isolation_marker(marker(), row, NOW, submitted, BINDING)
        self.assertTrue(valid["isolation_verified"])
        self.assertEqual(valid["age_seconds"], 30)
        for state in ("FAIL", "UNVERIFIED"):
            self.assertFalse(p.isolation_marker(marker(state), row, NOW, submitted, BINDING)["isolation_verified"])
        for invalid in (marker(stamp=NOW+timedelta(seconds=1)),
                        marker(stamp=NOW-timedelta(minutes=16)),
                        marker(stamp=NOW-timedelta(minutes=3)),
                        marker(binding="b"*64), "../anything"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                p.isolation_marker(invalid, row, NOW, submitted, BINDING)
        with self.assertRaises(ValueError):
            p.isolation_marker(marker(), {"mtime": NOW.timestamp()+1}, NOW, submitted, BINDING)


class ReaderTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_metadata_and_inventory(self):
        rec = {"submitted_at": (NOW-timedelta(minutes=1)).isoformat()}
        name = marker()
        directory = p.ISOLATION_ROOT + "/markers"
        def stat_row(path):
            return {"realpath": path, "type": "DIRECTORY" if path != directory+"/"+name else "FILE",
                    "uid": 0, "acl": False, "mode": 0o700 if path != directory+"/"+name else 0o600,
                    "is_mountpoint": path == "/mnt/Backup/system", "mount_id": 7,
                    "nlink": 1, "size": 2, "mtime": (NOW-timedelta(seconds=1)).timestamp()}
        async def run(duplicate=False, insecure=False, changed=False):
            async def read(method, args):
                if method == "filesystem.listdir":
                    return [{"name": name, "type": "FILE"}] * (2 if duplicate else 1)
                if method == "filesystem.stat":
                    r = stat_row(args[0])
                    if insecure and args[0] == directory+"/"+name:
                        r["uid"] = 1000
                    return r
                raise AssertionError("Unexpected RPC")
            with patch.object(p, "load", return_value=rec), \
                 patch.object(p, "job_state", AsyncMock(return_value="SUCCESS")), \
                 patch.object(p, "isolation_binding", AsyncMock(side_effect=[BINDING, "b"*64 if changed else BINDING])), \
                 patch.object(p.tn, "_dataset_root_stat", AsyncMock()), \
                 patch.object(p.tn, "_read", AsyncMock(side_effect=read)), \
                 patch.object(p.tn, "_utc_now", return_value=NOW):
                return await p.read_isolation("1"*64)
        self.assertTrue((await run())["isolation_verified"])
        self.assertFalse((await run(duplicate=True))["isolation_verified"])
        self.assertFalse((await run(insecure=True))["isolation_verified"])
        self.assertFalse((await run(changed=True))["isolation_verified"])

    async def test_finish_host_mode_requires_current_pass(self):
        ident = "a" * 64
        rec = {"phase": "PENDING"}
        with patch.object(p, "enabled", return_value=True), \
             patch.object(p, "load", return_value=rec), \
             patch.object(p, "status", AsyncMock(return_value={
                "state": "SUCCESS", "runtime_references_verified": True})), \
             patch.object(p, "read_isolation", AsyncMock(return_value={"isolation_verified": False})) as reader, \
             patch.object(p, "save") as save:
            with self.assertRaises(ValueError):
                await p.finish(ident, "finish:pctx:"+ident, True, True, True)
            self.assertEqual(rec["phase"], "PENDING")
            save.assert_not_called()
            reader.return_value = {"isolation_verified": True, "checked_at": NOW.isoformat()}
            result = await p.finish(ident, "finish:pctx:"+ident, True, True, True)
            self.assertEqual(result["state"], "COMPLETE")
            self.assertEqual(rec["isolation_evidence"]["source"], "host-marker-v1")
            save.assert_called_once()
