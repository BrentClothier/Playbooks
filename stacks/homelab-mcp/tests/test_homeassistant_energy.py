from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import homeassistant_energy as energy

NOW = datetime(2026, 12, 16, tzinfo=timezone.utc)
P = "sensor.envoy_fixture_lifetime_energy_production"
C = "sensor.envoy_fixture_lifetime_energy_consumption"


class EnergyTests(unittest.IsolatedAsyncioTestCase):
    async def test_tool_only_reads_allowed_pair_and_aggregates_dst_month(self):
        calls = []
        class MCP:
            def tool(self, fn):
                self.fn = fn
                return fn
        async def get(start, end, ids):
            calls.append((start, end, ids))
            hours = range(int(start.timestamp()), int(end.timestamp()), 3600)
            return {P: [{"start": h * 1000, "change": 0.5, "raw": "private"} for h in hours],
                    C: [{"start": h * 1000, "change": 1} for h in list(hours)[1:]],
                    "sensor.unrelated": [42]}
        mcp = MCP()
        energy.register(mcp, get, lambda: NOW)
        with patch.dict(os.environ, HOME_ASSISTANT_SENSOR_IDS=f"sensor.unrelated,{C},{P}"):
            result = await mcp.fn()
        self.assertEqual(calls[0][2], {"production": P, "consumption": C})
        self.assertEqual(result["month"], "2026-11")
        self.assertEqual(result["production"], {"kwh": 360.5, "hours_expected": 721, "hours_available": 721})
        self.assertEqual(result["consumption"], {"kwh": None, "hours_expected": 721, "hours_available": 720})
        self.assertNotIn("private", str(result))
        self.assertNotIn("sensor.", str(result))

    def test_duplicate_rejected_and_zero_is_not_missing(self):
        start, end = energy.month_bounds(1, NOW)
        hours = range(int(start.timestamp()), int(end.timestamp()), 3600)
        rows = [{"start": h * 1000, "change": 0} for h in hours]
        self.assertEqual(energy.totals(rows, start, end)["kwh"], 0)
        self.assertIsNone(energy.totals(rows + rows[:1], start, end)["kwh"])
        self.assertIsNone(energy.totals([], start, end)["kwh"])

    def test_invalid_period_or_ambiguous_config(self):
        for n in (0, -1, 13, True):
            with self.assertRaises(ValueError):
                energy.month_bounds(n, NOW)
        with patch.dict(os.environ, HOME_ASSISTANT_SENSOR_IDS=f"{C},{P},{P.replace('fixture','another')}"):
            with self.assertRaises(RuntimeError):
                energy.energy_ids()

    async def test_fixed_secure_websocket_command_reuses_core_token(self):
        sent = []
        class FakeConnect:
            def __init__(self, uri, **kwargs):
                self.messages = iter([{"type": "auth_required"}, {"type": "auth_ok"},
                                      {"type": "result", "id": 1, "success": True, "result": {P: []}}])
                assert uri == "wss://ha.example.test/api/websocket"
                assert kwargs["proxy"] is None
                assert kwargs["ssl"].check_hostname
            async def __aenter__(self):
                assert self.process_redirect("403") == "403"
                return self
            async def __aexit__(self, *args):
                pass
            async def recv(self):
                return json.dumps(next(self.messages))
            async def send(self, payload):
                sent.append(json.loads(payload))
        start, end = energy.month_bounds(1, NOW)
        with patch("websockets.asyncio.client.connect", FakeConnect), patch.object(
                energy, "configuration", return_value=("https://ha.example.test", "fixture-token")):
            self.assertEqual(await energy.fetch_month(start, end, {"production": P, "consumption": C}), {P: []})
        self.assertEqual(sent[0], {"type": "auth", "access_token": "fixture-token"})
        self.assertEqual(sent[1]["type"], "recorder/statistics_during_period")
        self.assertEqual(sent[1]["statistic_ids"], [P, C])
        self.assertEqual(sent[1]["units"], {"energy": "kWh"})
        self.assertEqual(sent[1]["types"], ["change"])
