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



class HomeAssistantDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(os.environ, {
            "HOME_ASSISTANT_URL": "https://ha.example.test",
            "HOME_ASSISTANT_TOKEN": "ordinary-test-token",
            "HOME_ASSISTANT_DIAGNOSTICS_TOKEN": "admin-test-token",
        })
        env.start()
        self.addCleanup(env.stop)

    def test_log_projection(self):
        raw = ("2026-12-01 00:00:00 WARNING commissioning failed CHIP Error 0x00000032 "
               "secret=NEVER_RETURN_THIS 192.0.2.44\n"
               "Thread operational dataset 00112233445566778899\n"
               "ERROR No route to host\nprivate message\n")
        result = ha.log_summary("matter", raw, 100)
        self.assertEqual(result["lines_scanned"], 4)
        self.assertIn("commissioning_failed", result["events"][0]["signals"])
        self.assertEqual(result["events"][0]["chip_error"], "0x00000032")
        self.assertTrue(any("no_route" in e["signals"] for e in result["events"]))
        for secret in ("NEVER_RETURN_THIS", "192.0.2.44", "00112233445566778899", "private message"):
            self.assertNotIn(secret, str(result))
        self.assertEqual(ha.log_summary("matter", raw, 2)["lines_scanned"], 2)

    def test_phase_and_role_signals(self):
        raw = ("Commissioning ArmFailsafe errorCode: 0, timeout: 60\n"
               "AddNOC statusCode: 0\n"
               "IpServiceStatus Resolving (no address known)\n"
               "Role detached -> router\n"
               "Role router -> detached\n"
               "MultiAilDetect: BRs on multi AIL detected - BRs are likely connected to different infra-links\n"
               "Commissioning failed: request timed out\n")
        events = ha.log_summary("matter", raw, 100)["events"]
        self.assertEqual(len(events), 7)
        self.assertIn("success_status", events[0]["signals"])
        for tag in ("error", "timeout", "commissioning_failed"):
            self.assertNotIn(tag, events[0]["signals"])
        self.assertIn("add_noc", events[1]["signals"])
        self.assertIn("operational_address_missing", events[2]["signals"])
        self.assertIn("operational_discovery", events[2]["signals"])
        self.assertEqual(events[3]["thread_role_to"], "router")
        self.assertNotIn("thread_detached", events[3]["signals"])
        self.assertEqual(events[4]["thread_role_to"], "detached")
        self.assertNotIn("thread_attached", events[4]["signals"])
        self.assertIn("multiple_infrastructure_links", events[5]["signals"])
        self.assertIn("commissioning_failed", events[6]["signals"])
        self.assertIn("timeout", events[6]["signals"])

    def test_core_and_docker_settings(self):
        for target in ("core", "docker"):
            command, privileged = ha.diagnostic_command(target)
            self.assertTrue(privileged)
            self.assertEqual(command["endpoint"], "/" + target + "/info")
            self.assertEqual(command["method"], "get")
        core = ha.project_diagnostic_state("core", {"port": 80, "ssl": False, "ip_address": "SECRET"})
        self.assertEqual(core["configured_port"], 80)
        self.assertFalse(core["ssl"])
        self.assertNotIn("SECRET", str(core))
        self.assertIsNone(ha.project_diagnostic_state("core", {"port": True})["configured_port"])
        self.assertIsNone(ha.project_diagnostic_state("docker", {"enable_ipv6": None})["enable_ipv6"])
        self.assertTrue(ha.project_diagnostic_state("docker", {"enable_ipv6": True})["enable_ipv6"])

    async def test_thread_network_and_adapter_tools(self):
        pan = "0011223344556677"
        for target, command in (("thread_datasets", "thread/list_datasets"), ("otbr_info", "otbr/info"), ("core_adapters", "network")):
            self.assertEqual(ha.diagnostic_command(target), ({"type": command}, True))
        dataset = ha.project_diagnostic_state("thread_datasets", {"datasets": [
            {"network_name": "TestMesh", "channel": 20, "preferred": True,
             "extended_pan_id": pan, "tlv": "PRIVATE", "dataset_id": "PRIVATE"},
            {"network_name": "OldMesh", "channel": 25, "preferred": False,
             "extended_pan_id": "aabbccddeeff0011"}]})
        routers = ha.project_diagnostic_state("otbr_info", {"PRIVATE": {
            "active_dataset_tlvs": "PRIVATE", "url": "PRIVATE", "extended_pan_id": pan.upper(),
            "channel": 20}})
        adapters = ha.project_diagnostic_state("core_adapters", {"adapters": [
            {"name": "eth0", "enabled": True, "default": True,
             "ipv4": [{"address": "192.0.2.123", "network_prefix": 24}],
             "ipv6": [{"address": "fd00::1234", "network_prefix": 64},
                      {"address": "fe80::1", "network_prefix": 64},
                      {"address": "fd00::2", "network_prefix": True},
                      {"address": "PRIVATE", "network_prefix": 64}]}]})
        self.assertEqual(adapters["items"][0]["ipv4_prefixes"], ["192.0.2.0/24"])
        self.assertEqual(adapters["items"][0]["ipv6_prefixes"], ["fd00::/64", "fe80::/64"])
        self.assertNotIn("PRIVATE", str(adapters))
        self.assertNotIn("1234", str(adapters))
        calls = []
        async def state(target):
            calls.append(target)
            return {"thread_datasets": dataset, "otbr_info": routers, "core_adapters": adapters}[target]
        m = MCP()
        ha.register_diagnostics(m, state)
        result = await m.tools["homeassistant_thread_networks"]()
        self.assertEqual(result["networks"][0]["matching_local_otbr_count"], 1)
        self.assertEqual(result["networks"][1]["matching_local_otbr_count"], 0)
        self.assertEqual(result["unmatched_local_otbr_count"], 0)
        self.assertNotIn("PRIVATE", str(result))
        self.assertNotIn(pan, str(result))
        self.assertEqual(await m.tools["homeassistant_core_adapters"](), adapters)
        self.assertEqual(calls, ["thread_datasets", "otbr_info", "core_adapters"])
        for target in ("thread/get_dataset_tlv", "otbr/set_network", "network/configure"):
            with self.assertRaises(ValueError):
                ha.diagnostic_command(target)

    async def test_log_transport(self):
        actual = httpx.AsyncClient
        calls = []
        status = 200
        async def handler(request):
            calls.append(request)
            return httpx.Response(status, text="ERROR No route to host",
                                  headers={"Location": "https://elsewhere.example.test"})
        def client(**kwargs):
            self.assertTrue(kwargs["verify"])
            self.assertFalse(kwargs["trust_env"])
            self.assertFalse(kwargs["follow_redirects"])
            return actual(transport=httpx.MockTransport(handler), **kwargs)
        with patch.object(ha.httpx, "AsyncClient", client):
            result = await ha.fetch_diagnostic_log("matter", 50)
            self.assertEqual(result["events"][0]["signals"], ["no_route", "error"])
            self.assertEqual(calls[-1].method, "GET")
            self.assertEqual(calls[-1].url.path, "/api/hassio/addons/core_matter_server/logs")
            self.assertEqual(calls[-1].url.params["lines"], "50")
            self.assertEqual(calls[-1].headers["Authorization"], "Bearer admin-test-token")
            status = 302
            with self.assertRaisesRegex(RuntimeError, "HTTP 302"):
                await ha.fetch_diagnostic_log("thread", 10)
            before = len(calls)
            with patch.dict(os.environ, HOME_ASSISTANT_DIAGNOSTICS_TOKEN=""):
                with self.assertRaisesRegex(RuntimeError, "not configured"):
                    await ha.fetch_diagnostic_log("core", 10)
            for source, lines in [("../config", 10), ("matter", 201), ("thread", True)]:
                with self.assertRaises(ValueError):
                    await ha.fetch_diagnostic_log(source, lines)
            self.assertEqual(len(calls), before)

    def test_state_projection(self):
        self.assertEqual(ha.diagnostic_command("matter"), (
            {"type": "supervisor/api", "endpoint": "/addons/core_matter_server/info", "method": "get"}, False))
        self.assertTrue(ha.diagnostic_command("network")[1])
        self.assertFalse(ha.diagnostic_command("repairs")[1])
        with self.assertRaises(ValueError):
            ha.diagnostic_command("/addons/core_matter_server/restart")
        raw = {"interfaces": [{"type": "ethernet", "primary": True, "connected": True,
                "mdns": "default", "mac": "SECRET", "ipv6": {"method": "auto", "ready": True,
                "address": ["fe80::1/64", "fd00::1234/64"], "gateway": "fe80::2"}}]}
        network = ha.project_diagnostic_state("network", raw)
        self.assertEqual(network["interfaces"][0]["ipv6_address_scopes"], ["link_local", "other_local"])
        self.assertNotIn("fe80", str(network))
        self.assertNotIn("SECRET", str(network))
        integrations = ha.project_diagnostic_state("integrations", [
            {"domain": "matter", "state": "loaded", "title": "SECRET", "data": {"token": "SECRET"}}])
        self.assertEqual(integrations["items"][0]["state"], "loaded")
        self.assertNotIn("SECRET", str(integrations))
        app = ha.project_diagnostic_state("matter", {"state": "started", "version": "9.3.0",
                                                   "options": {"password": "SECRET"}})
        self.assertEqual(app["state"], "started")
        self.assertNotIn("SECRET", str(app))
        issues = ha.project_diagnostic_state("repairs", {"issues": [
            {"domain": "matter", "severity": "warning", "translation_placeholders": {"key": "SECRET"}}]})
        self.assertEqual(issues["items"][0]["severity"], "warning")
        self.assertNotIn("SECRET", str(issues))

    async def test_registered_targets(self):
        calls = []
        async def state(target):
            calls.append(target)
            return {}
        async def logs(source, lines):
            calls.append((source, lines))
            return {}
        m = MCP()
        ha.register_diagnostics(m, state, logs)
        self.assertEqual(len(m.tools), 10)
        await m.tools["homeassistant_logs"]("thread", 50)
        await m.tools["homeassistant_app_health"]("matter")
        await m.tools["homeassistant_integration_health"]()
        await m.tools["homeassistant_repairs"]()
        await m.tools["homeassistant_supervisor_health"]()
        await m.tools["homeassistant_network_diagnostics"]()
        await m.tools["homeassistant_core_network_settings"]()
        await m.tools["homeassistant_docker_network_settings"]()
        self.assertEqual(calls, [("thread", 50), "matter", "integrations", "repairs", "supervisor", "network", "core", "docker"])
        with self.assertRaises(ValueError):
            await m.tools["homeassistant_app_health"]("arbitrary")
        with self.assertRaises(ValueError):
            await m.tools["homeassistant_logs"]("matter", 1000)


    async def test_websocket_transport(self):
        import types
        calls = []
        sent = []
        frames = [{"type": "auth_required"}, {"type": "auth_ok"},
                  {"type": "result", "id": 1, "success": True,
                   "result": {"state": "started", "version": "9.3.0", "options": {"secret": "PRIVATE"}}}]
        class FakeConnect:
            def __init__(self, url, **kwargs):
                calls.append((url, kwargs))
                self.redirect = RuntimeError("redirect")
                if self.process_redirect(self.redirect) is not self.redirect:
                    raise AssertionError("redirect was not refused")
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def recv(self):
                return json.dumps(frames.pop(0))
            async def send(self, message):
                sent.append(json.loads(message))
        module = types.ModuleType("websockets.asyncio.client")
        module.connect = FakeConnect
        with patch.dict(sys.modules, {"websockets.asyncio.client": module}):
            result = await ha.fetch_diagnostic_state("matter")
            self.assertEqual(result["state"], "started")
            self.assertNotIn("PRIVATE", str(result))
            self.assertEqual(calls[0][0], "wss://ha.example.test/api/websocket")
            self.assertIsNone(calls[0][1]["proxy"])
            self.assertEqual(calls[0][1]["max_size"], ha.MAX_RESPONSE)
            self.assertEqual(sent[0], {"type": "auth", "access_token": "ordinary-test-token"})
            self.assertEqual(sent[1], {"id": 1, "type": "supervisor/api",
                                      "endpoint": "/addons/core_matter_server/info", "method": "get"})
            frames.extend([{"type": "auth_required"}, {"type": "auth_ok"},
                           {"type": "result", "id": 1, "success": True,
                            "result": {"healthy": True, "supported": True, "version": "2026.11.0"}}])
            result = await ha.fetch_diagnostic_state("supervisor")
            self.assertTrue(result["healthy"])
            self.assertEqual(sent[2]["access_token"], "admin-test-token")
            self.assertEqual(sent[3]["endpoint"], "/supervisor/info")
            before = len(calls)
            with patch.dict(os.environ, HOME_ASSISTANT_DIAGNOSTICS_TOKEN=""):
                with self.assertRaisesRegex(RuntimeError, "not configured"):
                    await ha.fetch_diagnostic_state("network")
            with self.assertRaises(ValueError):
                await ha.fetch_diagnostic_state("/supervisor/restart")
            self.assertEqual(len(calls), before)


if __name__ == "__main__":
    unittest.main()
