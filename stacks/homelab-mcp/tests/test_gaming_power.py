"""Gaming power safety tests; all network and power operations are mocked."""
import importlib.util
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch, MagicMock, AsyncMock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "stacks/homelab-mcp"))
import semaphore_bootstrap as bootstrap


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts/gaming" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


host = load("power_host")
client = load("semaphore_power")


class HostTests(unittest.TestCase):
    def test_packet(self):
        source, broadcast, packet = host.wake_settings({
            "interface_ipv4": "192.168.5.10/24", "mac": "02:01:02:03:04:05"})
        self.assertEqual((source, broadcast), ("192.168.5.10", "192.168.5.255"))
        self.assertEqual(packet, b"\xff" * 6 + bytes.fromhex("020102030405") * 16)

    def test_invalid_wake_targets(self):
        for address, mac in [("192.168.5.10/32", "02:01:02:03:04:05"),
                             ("8.8.8.8/24", "02:01:02:03:04:05"),
                             ("192.168.5.10/24", "ff:ff:ff:ff:ff:ff"),
                             ("192.168.5.10/24", "00:00:00:00:00:00")]:
            with self.subTest(address=address, mac=mac), self.assertRaises(ValueError):
                host.wake_settings({"interface_ipv4": address, "mac": mac})

    def test_guard_blocks_before_poweroff(self):
        with patch.object(host, "shutdown_guard", return_value="gpu_compute"), patch.object(host, "checked") as run:
            self.assertFalse(host.shutdown()["accepted"])
            run.assert_not_called()

    def test_guarded_poweroff_command(self):
        with patch.object(host, "shutdown_guard", return_value=None), patch.object(host, "checked") as run:
            self.assertTrue(host.shutdown()["accepted"])
            run.assert_called_once_with(["/usr/bin/systemctl", "--check-inhibitors=yes", "poweroff"])

    def test_no_root(self):
        with patch.object(host.os, "geteuid", return_value=1000):
            with self.assertRaises(PermissionError):
                host.shutdown_guard()

    def test_process_and_container_guards(self):
        with patch.object(host.os, "geteuid", return_value=0), patch.object(host, "gaming_processes", return_value=True):
            self.assertEqual(host.shutdown_guard(), "gaming_or_known_ai_process")
        with patch.object(host.os, "geteuid", return_value=0), patch.object(host, "gaming_processes", return_value=False), patch.object(host, "checked", return_value="123"):
            self.assertEqual(host.shutdown_guard(), "gpu_compute")
        with patch.object(host.os, "geteuid", return_value=0), patch.object(host, "gaming_processes", return_value=False), patch.object(host.shutil, "which", return_value="/usr/bin/docker"), patch.object(host, "checked", side_effect=["", "abc"]):
            self.assertEqual(host.shutdown_guard(), "running_containers")


    def test_gpu_sunshine_idle(self):
        with patch.object(host, "checked", side_effect=["123", "0"]), patch.object(host, "trusted_sunshine", return_value=True), patch.object(host, "sunshine_app_idle", return_value=True):
            self.assertIsNone(host.gpu_blocker())

    def test_gpu_unknown_process_still_blocks(self):
        with patch.object(host, "checked", return_value="123\n456"), patch.object(host, "trusted_sunshine", side_effect=[True, False]), patch.object(host, "sunshine_app_idle") as idle:
            self.assertEqual(host.gpu_blocker(), "gpu_compute")
            idle.assert_not_called()

    def test_encoder_active_and_invalid_telemetry(self):
        for counts, expected in [("0\n1", "gpu_encoder_active"), ("N/A", "gpu_stream_status_unavailable"), ("", "gpu_stream_status_unavailable")]:
            with self.subTest(counts=counts), patch.object(host, "checked", side_effect=["123", counts]), patch.object(host, "trusted_sunshine", return_value=True):
                self.assertEqual(host.gpu_blocker(), expected)

    def test_sunshine_busy_and_identity_change(self):
        with patch.object(host, "checked", side_effect=["123", "0"]), patch.object(host, "trusted_sunshine", return_value=True), patch.object(host, "sunshine_app_idle", return_value=False):
            self.assertEqual(host.gpu_blocker(), "sunshine_app_active")
        with patch.object(host, "checked", side_effect=["123", "0"]), patch.object(host, "trusted_sunshine", side_effect=[True, False]), patch.object(host, "sunshine_app_idle", return_value=True):
            self.assertEqual(host.gpu_blocker(), "gpu_compute")

    def test_untrusted_sunshine_path(self):
        with patch.object(host.os, "readlink", return_value="/tmp/sunshine"):
            self.assertFalse(host.trusted_sunshine("123"))

    def test_sunshine_status_requires_explicit_idle(self):
        for payload, expected in [
            (b'<root status_code="200"><state>SUNSHINE_SERVER_FREE</state><currentgame>0</currentgame></root>', True),
            (b'<root status_code="200"><state>SUNSHINE_SERVER_BUSY</state><currentgame>123</currentgame></root>', False),
            (b'<root status_code="200"><state>SUNSHINE_SERVER_FREE</state><currentgame>123</currentgame></root>', False),
            (b'<root status_code="200"><state>SUNSHINE_SERVER_FREE</state></root>', None),
            (b'not xml', None),
        ]:
            with self.subTest(payload=payload), patch.object(host.http.client, "HTTPConnection") as connect:
                response = connect.return_value.getresponse.return_value
                response.status = 200
                response.read.return_value = payload
                if expected is None:
                    with self.assertRaises((ValueError, RuntimeError)):
                        host.sunshine_app_idle()
                else:
                    self.assertEqual(host.sunshine_app_idle(), expected)
                connect.assert_called_once_with("127.0.0.1", 47989, timeout=3)
                connect.return_value.close.assert_called_once()


class ClientTests(unittest.TestCase):
    def test_reject_invalid_operation(self):
        with self.assertRaises(ValueError):
            client.settings({"HOMELAB_POWER_OPERATION": "shell"})

    def test_mismatched_operation_never_connects(self):
        with patch.object(client, "settings", return_value=("shutdown", "host", "public", b"private")), patch.object(client.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                client.run({}, "wake")
            run.assert_not_called()

    def test_reject_option_injection(self):
        with self.assertRaises(ValueError):
            client.settings({"HOMELAB_POWER_OPERATION": "wake", "HOMELAB_POWER_HOST": "-oProxyCommand=x"})


class TemplateTests(unittest.IsolatedAsyncioTestCase):
    async def test_creation_disabled(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(PermissionError):
                await bootstrap.gaming_templates("prepare:gaming-power-templates", create=True)

    async def test_global_scope_rejected(self):
        with patch.dict(os.environ, {"SEMAPHORE_URL": "https://example.ts.net:8443",
                "SEMAPHORE_API_TOKEN": "synthetic", "SEMAPHORE_ALLOWED_TEMPLATES": "*"}, clear=True):
            with self.assertRaises(PermissionError):
                await bootstrap.gaming_templates("inspect:gaming-power-templates")

    async def test_missing_groups_no_writes(self):
        responses = [{"id": 1, "name": bootstrap.PROJECT},
            [{"id": 1, "name": "HomeLab Playbooks", "project_id": 1, "git_url": bootstrap.REPO,
              "git_branch": "main", "monorepo": False, "ssh_key_id": 1}],
            [{"id": 1, "name": "Public Git - no credentials", "type": "none", "project_id": 1}],
            [], []]
        env = {"SEMAPHORE_URL": "https://example.ts.net:8443", "SEMAPHORE_API_TOKEN": "synthetic",
               "SEMAPHORE_ALLOWED_TEMPLATES": "1:1", "SEMAPHORE_GAMING_PREPARE_ENABLED": "true"}
        with patch.dict(os.environ, env, clear=True), patch.object(bootstrap, "_request", new=AsyncMock(side_effect=responses)) as request:
            with self.assertRaises(ValueError):
                await bootstrap.gaming_templates("prepare:gaming-power-templates", create=True)
            self.assertEqual(request.await_count, 5)
            self.assertTrue(all(call.args[1] == "GET" for call in request.await_args_list))

    def test_template_override_rejected(self):
        fields = {"project_id": 1, "repository_id": 1, "environment_ids": [4],
                  "app": "python", "playbook": "scripts/gaming/semaphore_wake.py",
                  "arguments": "[]", "git_branch": "main"}
        row = {"id": 4, **fields}
        self.assertTrue(bootstrap.gaming_template_matches(row, fields, 1))
        self.assertFalse(bootstrap.gaming_template_matches({**row, "git_branch": "other"}, fields, 1))
        with self.assertRaises(PermissionError):
            bootstrap.gaming_template_matches({**row, "allow_override_args_in_task": True}, fields, 1)


if __name__ == "__main__":
    unittest.main()
