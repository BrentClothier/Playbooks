import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import truenas_ha_vm as vm
import homeassistant_read as ha

SOURCE = "USB_Storage_Space/homeassistant-test"
SNAP = "ha-vm-2026-12-31_21-14"
LAST = SOURCE + "@" + SNAP


class Tests(unittest.IsolatedAsyncioTestCase):
    def fixture(self):
        row = {"id": 1, "name": "homeassistant", "uuid": "12345678-1234-1234-1234-123456789abc",
               "memory": 4096, "suspend_on_snapshot": True, "devices": [
                   {"attributes": {"dtype": "DISK", "path": "/dev/zvol/" + SOURCE}},
                   {"attributes": {"dtype": "DISPLAY", "bind": "127.0.0.1", "password": "PRIVATE"}},
                   {"attributes": {"dtype": "USB", "device": "PRIVATE"}},
                   {"attributes": {"dtype": "NIC", "mac": "PRIVATE"}}]}
        s = {"id": 8, "dataset": SOURCE, "enabled": True, "recursive": False,
             "exclude": [], "lifetime_value": 14, "lifetime_unit": "DAY",
             "naming_schema": vm.SCHEMA, "allow_empty": True,
             "schedule": {"hour": "3", "minute": "30", "dom": "*", "month": "*",
                          "dow": "*", "begin": "00:00", "end": "23:59"},
             "state": {"state": "FINISHED", "last_snapshot": LAST}}
        r = {"id": 4, "source_datasets": [SOURCE], "target_dataset": vm.TARGET,
             "enabled": True, "recursive": False, "exclude": [], "transport": "LOCAL",
             "direction": "PUSH", "auto": True, "readonly": "SET", "allow_from_scratch": False,
             "hold_pending_snapshots": True, "retention_policy": "CUSTOM",
             "lifetime_value": 30, "lifetime_unit": "DAY", "periodic_snapshot_tasks": [{"id": 8}],
             "state": {"state": "FINISHED", "last_snapshot": LAST},
             "job": {"state": "SUCCESS", "id": 42}}
        return row, s, r

    async def test_inventory_and_policy(self):
        row, s, r = self.fixture()
        async def read(method, params):
            if method == "vm.query":
                return [row]
            if method == "vm.status":
                return {"state": "RUNNING"}
            if method == "pool.dataset.query":
                name = params[0][0][2]
                return [{"id": name, "type": "VOLUME",
                         "volsize": {"rawvalue": "34359738368"},
                         "readonly": {"rawvalue": "on"}}]
            if method == "pool.snapshottask.query":
                return [s]
            if method == "replication.query":
                return [r]
            raise AssertionError(method)
        with patch.object(vm.tn, "_read", side_effect=read), \
                patch.object(vm, "replicated_snapshot", new=AsyncMock(return_value=True)) as pair:
            inv = await vm.inventory()
            self.assertEqual(inv["disk_bytes"], 34359738368)
            self.assertTrue(inv["display_loopback_only"])
            self.assertTrue(inv["suspend_on_snapshot"])
            self.assertNotIn("PRIVATE", str(inv))
            self.assertNotIn(SOURCE, str(inv))
            self.assertNotIn(row["uuid"], str(inv))
            audit = await vm.backup_audit()
            self.assertTrue(audit["recovery_baseline_verified"])
            pair.assert_awaited_once_with(SOURCE, vm.TARGET, SNAP)
            for change in ({"allow_from_scratch": True}, {"readonly": "IGNORE"},
                           {"job": {"state": "RUNNING"}}, {"periodic_snapshot_tasks": []}):
                old = r.copy()
                r.update(change)
                pair.reset_mock()
                self.assertFalse((await vm.backup_audit())["recovery_baseline_verified"])
                pair.assert_not_awaited()
                r.clear()
                r.update(old)
            pair.return_value = False
            self.assertFalse((await vm.backup_audit())["recovery_baseline_verified"])
            row["name"] = "legacy"
            with self.assertRaises(RuntimeError):
                await vm.inventory()

    async def test_wrong_disk_and_missing_metadata(self):
        row, _, _ = self.fixture()
        row["devices"][0]["attributes"]["path"] = "/dev/zvol/Backup/HAOS-VM"
        with patch.object(vm.tn, "_read", new=AsyncMock(return_value=[row])):
            with self.assertRaises(RuntimeError):
                await vm.vm()

    async def test_update_read_targets(self):
        for target, endpoint in (("os", "/os/info"), ("core_update", "/core/info"),
                                 ("supervisor_update", "/supervisor/info"), ("addons_update", "/addons")):
            self.assertEqual(ha.diagnostic_command(target),
                             ({"type": "supervisor/api", "endpoint": endpoint, "method": "get"}, True))
        os_info = ha.project_diagnostic_state("os", {"version": "18.4", "version_latest": "18.5",
                                                    "update_available": True, "data_disk": "PRIVATE"})
        self.assertTrue(os_info["update_available"])
        self.assertNotIn("PRIVATE", str(os_info))
        apps = ha.project_diagnostic_state("addons_update", {"addons": [
            {"name": "PRIVATE", "version": "1.2", "update_available": True}, {}]})
        self.assertEqual(apps["offered"], 1)
        self.assertEqual(apps["unknown"], 1)
        self.assertNotIn("PRIVATE", str(apps))
        with self.assertRaises(RuntimeError):
            ha.project_diagnostic_state("addons_update", {"addons": [None]})
        class MCP:
            def tool(self, fn):
                setattr(self, fn.__name__, fn)
                return fn
        async def state(target):
            if target == "os":
                raise RuntimeError("unavailable")
            return {"update_available": False}
        m = MCP()
        ha.register_diagnostics(m, state=state)
        result = await m.homeassistant_update_inventory()
        self.assertIsNone(result["os"])
        self.assertFalse(result["core_update"]["update_available"])
