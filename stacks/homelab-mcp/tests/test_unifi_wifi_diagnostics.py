import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import unifi_network_read as ui

SITE = "00000000-0000-0000-0000-000000000001"
ITEM = "00000000-0000-0000-0000-000000000002"


class DiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_wifi_reads(self):
        calls = []
        row = {"id": ITEM, "name": "example", "network": {"networkId": ITEM},
               "clientIsolationEnabled": False, "multicastToUnicastConversionEnabled": True,
               "mdnsProxyConfiguration": {"mode": "AUTO", "secret": "PRIVATE"},
               "multicastFilteringPolicy": {"action": "BLOCK", "sourceMacAddressFilter": ["PRIVATE"]},
               "securityConfiguration": {"passphrase": "PRIVATE"}, "broadcastingFrequenciesGHz": [2.4, 5]}
        async def get(path, params=None):
            calls.append((path, params))
            return row if path.endswith(ITEM) else {"data": [row], "totalCount": 1}
        result = await ui.wifi_broadcasts(get, SITE)
        self.assertEqual(result["items"][0]["network_id"], ITEM)
        self.assertFalse(result["items"][0]["clientIsolationEnabled"])
        self.assertTrue(result["items"][0]["multicastToUnicastConversionEnabled"])
        self.assertEqual(result["items"][0]["multicastFilteringPolicy"]["action"], "BLOCK")
        self.assertNotIn("PRIVATE", str(result))
        detail = await ui.wifi_broadcast(get, SITE, ITEM)
        self.assertEqual(detail["bands_ghz"], [2.4, 5])
        self.assertNotIn("PRIVATE", str(detail))
        self.assertEqual(calls[0][0], f"/v1/sites/{SITE}/wifi/broadcasts")
        self.assertEqual(calls[1][0], f"/v1/sites/{SITE}/wifi/broadcasts/{ITEM}")
        with self.assertRaises(ValueError):
            await ui.wifi_broadcast(get, SITE, "../secret")
        self.assertEqual(len(calls), 2)
        self.assertIsNone(ui._wifi({"id": ITEM})["clientIsolationEnabled"])

    async def test_network_and_acl(self):
        async def get(path, params=None):
            if path.endswith("acl-rules"):
                return {"data": [{"id": ITEM, "action": "BLOCK", "sourceFilter": {"secret": "PRIVATE"}}], "totalCount": 1}
            return {"id": ITEM, "ipv6Configuration": {"mode": "STATIC", "prefixLength": 64, "secret": "PRIVATE"},
                    "mdnsForwardingEnabled": True, "isolationEnabled": False}
        result = await ui.network(get, SITE, ITEM)
        self.assertTrue(result["ipv6"]["configured"])
        self.assertEqual(result["ipv6"]["prefix_length"], 64)
        self.assertTrue(result["mdns_forwarding_enabled"])
        self.assertFalse(result["isolation_enabled"])
        self.assertNotIn("PRIVATE", str(result))
        self.assertIsNone(ui._network({})["ipv6"]["configured"])
        acl = await ui.acl_rules(get, SITE)
        self.assertTrue(acl["items"][0]["sourceFilter_present"])
        self.assertNotIn("PRIVATE", str(acl))
