import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import truenas_read as tn


class MCP:
    def __init__(self):
        self.tools = {}

    def tool(self, fn):
        self.tools[fn.__name__] = fn
        return fn


class VMNetworkDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_vm_device_read(self):
        raw = [{"id": 1, "devices": [
            {"attributes": {"dtype": "NIC", "type": "VIRTIO", "nic_attach": "enp2s0",
                            "mac": "PRIVATE", "trust_guest_rx_filters": False}},
            {"attributes": {"dtype": "USB", "controller_type": "qemu-xhci",
                            "device": "PRIVATE", "usb": {"vendor_id": "0x1234", "product_id": "0xabcd"}}},
            {"attributes": {"dtype": "DISPLAY", "password": "PRIVATE"}},
            {"attributes": {"dtype": "DISK", "path": "PRIVATE"}}]}]
        m = MCP()
        tn.register(m)
        with patch.object(tn, "_read", new=AsyncMock(return_value=raw)) as read:
            for invalid in (True, 0, -1, "1"):
                with self.assertRaises(ValueError):
                    await m.tools["truenas_vm_devices"](invalid)
            read.assert_not_awaited()
            result = await m.tools["truenas_vm_devices"](1)
            read.assert_awaited_once_with("vm.query", [[["id", "=", 1]], {"limit": 1}])
        self.assertEqual(result["items"][0], {"type": "NIC", "model": "VIRTIO",
                         "host_interface": "enp2s0", "trust_guest_rx_filters": False})
        self.assertEqual(result["items"][1]["controller_type"], "qemu-xhci")
        self.assertEqual(result["items"][1]["vendor_id"], "0x1234")
        self.assertEqual(result["items"][2], {"type": "DISPLAY"})
        self.assertNotIn("PRIVATE", str(result))
        for invalid in ([], [{"id": 2, "devices": []}], [{"id": 1}]):
            with self.assertRaises(RuntimeError):
                tn._vm_device_projection(invalid, 1)


if __name__ == "__main__":
    unittest.main()
