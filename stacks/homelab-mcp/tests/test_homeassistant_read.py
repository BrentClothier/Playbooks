import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import homeassistant_read as ha


class MCP:
    def __init__(self):
        self.tools = {}

    def tool(self, fn):
        self.tools[fn.__name__] = fn
        return fn


class HomeAssistantReadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "HOME_ASSISTANT_URL": "https://ha.example.test",
            "HOME_ASSISTANT_TOKEN": "test-token",
            "HOME_ASSISTANT_SENSOR_IDS": "sensor.solar_power,binary_sensor.test",
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_configuration(self):
        self.assertEqual(ha.configuration(), ("https://ha.example.test", "test-token"))
        for url in ("", "http://ha.example.test", "https://user:pass@ha.example.test",
                    "https://ha.example.test/api", "https://ha.example.test?secret=NOPE",
                    "https://ha.example.test#fragment", "https://ha.example.test:bad"):
            with patch.dict(os.environ, HOME_ASSISTANT_URL=url):
                with self.assertRaises(RuntimeError):
                    ha.configuration()
        with patch.dict(os.environ, HOME_ASSISTANT_TOKEN=""):
            with self.assertRaises(RuntimeError):
                ha.configuration()

    async def test_registration_projection(self):
        calls = []
        async def get(resource, entity_id=None):
            calls.append((resource, entity_id))
            if resource == "config":
                return {"version": "2026.11.0", "state": "RUNNING",
                        "components": ["backup", "sensor", "sensor", "unifi"],
                        "location_name": "NOPE", "latitude": 99, "config_dir": "NOPE"}
            if entity_id == "sensor.solar_power":
                return {"entity_id": entity_id, "state": "123.5",
                        "last_updated": "2026-12-01T00:00:00+00:00",
                        "attributes": {"unit_of_measurement": "W", "secret": "NOPE",
                                       "friendly_name": "NOPE"}, "context": {"id": "NOPE"}}
            return None

        m = MCP()
        ha.register(m, get)
        self.assertEqual(set(m.tools), {"homeassistant_health", "homeassistant_components",
                                       "homeassistant_backup_status", "homeassistant_sensor"})
        health = await m.tools["homeassistant_health"]()
        self.assertEqual(health["version"], "2026.11.0")
        self.assertEqual(health["core_state"], "RUNNING")
        self.assertNotIn("NOPE", str(health))
        result = await m.tools["homeassistant_components"](limit=1)
        self.assertEqual(result["items"], ["backup"])
        self.assertEqual(result["total"], 3)
        self.assertTrue(result["possibly_more"])
        result = await m.tools["homeassistant_sensor"]("sensor.solar_power")
        self.assertEqual(result["state"], 123.5)
        self.assertEqual(result["unit"], "W")
        self.assertNotIn("NOPE", str(result))
        backup = await m.tools["homeassistant_backup_status"]()
        self.assertEqual(len(backup["items"]), len(ha.BACKUP_ENTITIES))
        self.assertFalse(backup["items"]["last_successful"]["reported"])
        self.assertIsNone(backup["items"]["last_successful"]["state"])
        before = len(calls)
        for entity in ("sensor.not_allowed", "lock.front_door", "../api/config"):
            with self.assertRaises(ValueError):
                await m.tools["homeassistant_sensor"](entity)
        with self.assertRaises(ValueError):
            await m.tools["homeassistant_components"](limit=101)
        self.assertEqual(len(calls), before)

    def test_projection_edge_cases(self):
        for state in ("NOPE", "nan", "inf", "-inf"):
            result = ha.sensor_summary("sensor.solar_power",
                                       {"entity_id": "sensor.solar_power", "state": state})
            self.assertIsNone(result["state"])
        with self.assertRaises(RuntimeError):
            ha.sensor_summary("sensor.solar_power", {"entity_id": "sensor.wrong"})
        entity = ha.BACKUP_ENTITIES["last_event"]
        result = ha.sensor_summary(entity, {"entity_id": entity,
            "state": "2026-12-01T00:00:00+00:00",
            "attributes": {"event_type": "failed", "failed_reason": "NOPE",
                           "password": "NOPE"}})
        self.assertEqual(result["event_type"], "failed")
        self.assertIsNone(result["failed_reason"])
        self.assertNotIn("NOPE", str(result))
        with patch.dict(os.environ, HOME_ASSISTANT_SENSOR_IDS="lock.door"):
            with self.assertRaises(RuntimeError):
                ha.allowed_sensors()

    async def test_transport_and_errors(self):
        actual_client = httpx.AsyncClient
        calls = []
        status = 200
        data = {"version": "2026.11.0"}

        async def handler(request):
            calls.append(request)
            return httpx.Response(status, json=data, headers={"Location": "https://other.test"})

        def client(**kwargs):
            self.assertTrue(kwargs["verify"])
            self.assertFalse(kwargs["trust_env"])
            self.assertFalse(kwargs["follow_redirects"])
            return actual_client(transport=httpx.MockTransport(handler), **kwargs)

        with patch.object(ha.httpx, "AsyncClient", client):
            self.assertEqual(await ha.fetch("config"), data)
            self.assertEqual(calls[-1].method, "GET")
            self.assertEqual(str(calls[-1].url), "https://ha.example.test/api/config")
            self.assertEqual(calls[-1].headers["Authorization"], "Bearer test-token")
            status = 302
            with self.assertRaisesRegex(RuntimeError, "HTTP 302"):
                await ha.fetch("config")
            status = 401
            with self.assertRaisesRegex(RuntimeError, "HTTP 401"):
                await ha.fetch("config")
            status = 404
            self.assertIsNone(await ha.fetch("state", "sensor.solar_power"))
            before = len(calls)
            with self.assertRaises(ValueError):
                await ha.fetch("state", "sensor.not_allowed")
            with self.assertRaises(ValueError):
                await ha.fetch("services")
            self.assertEqual(len(calls), before)
            status = 200
            data = ["unexpected"]
            with self.assertRaisesRegex(RuntimeError, "Unexpected"):
                await ha.fetch("config")
            data = {"large": "x" * 1024}
            with patch.object(ha, "MAX_RESPONSE", 128):
                with self.assertRaisesRegex(RuntimeError, "size limit"):
                    await ha.fetch("config")


if __name__ == "__main__":
    unittest.main()
