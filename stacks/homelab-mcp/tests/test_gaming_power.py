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
sys.modules["semaphore_power"] = client
status_host = load("status_host")
readiness = load("semaphore_readiness")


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
            run.assert_called_once_with(host.LOGIN1 + ["PowerOffWithFlags", "t", "1"])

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


    def test_flatpak_sunshine_requires_host_inode_match(self):
        base = host.SYSTEM_SUNSHINE / "x86_64" / "stable"
        deployment = base / ("a" * 64)
        live = MagicMock()
        with patch.object(Path, "resolve", return_value=deployment), patch.object(host, "protected_executable_matches", return_value=True) as match:
            self.assertTrue(host.system_flatpak_sunshine_matches(live))
            match.assert_called_once_with(deployment / "files/bin/sunshine", live)
        with patch.object(Path, "resolve", return_value=deployment), patch.object(host, "protected_executable_matches", return_value=False):
            self.assertFalse(host.system_flatpak_sunshine_matches(live))

    def test_flatpak_rejects_user_path_and_wrong_package(self):
        for deployment in (Path("/home/test/.local/share/flatpak/app/dev.lizardbyte.app.Sunshine/x86_64/stable") / ("a" * 64),
                           Path("/var/lib/flatpak/app/example.other/x86_64/stable") / ("b" * 64),
                           host.SYSTEM_SUNSHINE / "x86_64/stable/not-a-commit"):
            with self.subTest(deployment=deployment), patch.object(Path, "resolve", return_value=deployment), patch.object(host, "protected_executable_matches") as match:
                self.assertFalse(host.system_flatpak_sunshine_matches(MagicMock()))
                match.assert_not_called()

    def test_flatpak_sandbox_path_not_sufficient(self):
        with patch.object(host.os, "readlink", return_value="/app/bin/sunshine"), patch.object(Path, "stat") as st, patch.object(host, "system_flatpak_sunshine_matches", return_value=False) as match:
            self.assertFalse(host.trusted_sunshine("123"))
            match.assert_called_once_with(st.return_value)
        with patch.object(host.os, "readlink", return_value="/app/bin/sunshine"), patch.object(Path, "stat"), patch.object(host, "system_flatpak_sunshine_matches", return_value=True):
            self.assertTrue(host.trusted_sunshine("123"))

    def test_protected_executable_rejects_writable_or_wrong_inode(self):
        import stat
        from types import SimpleNamespace
        target = Path("/usr/bin/sunshine")
        directory = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)
        binary = SimpleNamespace(st_mode=stat.S_IFREG | 0o755, st_uid=0, st_dev=1, st_ino=2)
        def lstat(path):
            return binary if path == target else directory
        with patch.object(Path, "lstat", autospec=True, side_effect=lstat):
            self.assertTrue(host.protected_executable_matches(target, binary))
            self.assertFalse(host.protected_executable_matches(target, SimpleNamespace(st_dev=1, st_ino=3)))
            binary.st_mode = stat.S_IFREG | 0o777
            self.assertFalse(host.protected_executable_matches(target, binary))
            binary.st_mode = stat.S_IFREG | 0o755
            directory.st_mode = stat.S_IFDIR | 0o775
            self.assertFalse(host.protected_executable_matches(target, binary))


    def test_session_policy_only_allows_expected_desktop_and_runner(self):
        from types import SimpleNamespace
        desktop = ["2", "1000", "owner", "seat0", "/session/2"]
        runner = ["c3", "998", "homelab-shutdown", "", "/session/c3"]
        desktop_props = {"Type": "x11", "Class": "user", "Remote": "no", "Service": "lightdm"}
        runner_props = {"Type": "tty", "Class": "user", "Remote": "yes", "Service": "sshd"}
        with patch.object(host, "load_config", return_value={"desktop_uid": 1000}), patch.object(host.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=998, pw_name="homelab-shutdown")), patch.object(host, "login1_rows") as rows, patch.object(host, "session_properties", side_effect=lambda s: desktop_props if s == "2" else runner_props):
            rows.return_value = [desktop, runner]
            self.assertIsNone(host.login_session_blocker())
            rows.return_value = [desktop, runner, ["4", "1001", "other", "seat1", "/session/4"]]
            self.assertEqual(host.login_session_blocker(), "unexpected_login_session")
            rows.return_value = [desktop, runner, runner]
            self.assertEqual(host.login_session_blocker(), "unexpected_login_session")
            rows.return_value = [desktop, ["5", "1000", "owner", "", "/session/5"]]
            self.assertEqual(host.login_session_blocker(), "unexpected_login_session")
            rows.return_value = [desktop, runner]
            desktop_props["Remote"] = "yes"
            self.assertEqual(host.login_session_blocker(), "unexpected_login_session")

    def test_shutdown_policy_invalid_fails_closed(self):
        for policy in ({}, {"desktop_uid": 0}, {"desktop_uid": True}, {"desktop_uid": "1000"}):
            with patch.object(host, "load_config", return_value=policy), self.assertRaises(ValueError):
                host.login_session_blocker()

    def test_busctl_rows_and_malformed_response(self):
        with patch.object(host, "checked", return_value='a(susso) 2 "2" 1000 "owner" "seat0" "/s/2" "c3" 998 "homelab-shutdown" "" "/s/c3"'):
            self.assertEqual(host.login1_rows("ListSessions", "a(susso)", 5)[1][3], "")
        for bad in ("", "a(susso) 1", "a(susso) 0 extra", "wrong 0"):
            with patch.object(host, "checked", return_value=bad), self.assertRaises(ValueError):
                host.login1_rows("ListSessions", "a(susso)", 5)

    def test_shutdown_inhibitors(self):
        with patch.object(host, "login1_rows") as rows:
            rows.return_value = [["sleep", "who", "why", "block", "1000", "23"],
                                 ["shutdown:sleep", "who", "why", "delay", "1000", "24"]]
            self.assertIsNone(host.shutdown_inhibitor_blocker())
            for mode in ("block", "block-weak", "unknown"):
                rows.return_value = [["shutdown:sleep", "who", "why", mode, "1000", "23"]]
                self.assertEqual(host.shutdown_inhibitor_blocker(), "shutdown_inhibited")

    def test_logind_rejection_has_no_fallback(self):
        with patch.object(host, "shutdown_guard", return_value=None), patch.object(host, "checked", side_effect=RuntimeError("rejected")) as run:
            self.assertEqual(host.shutdown()["blocker"], "logind_poweroff_rejected_or_unknown")
            run.assert_called_once_with(host.LOGIN1 + ["PowerOffWithFlags", "t", "1"])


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


    def test_new_blocker_codes_forwarded_without_raw_errors(self):
        import json
        from types import SimpleNamespace
        for blocker in ("gpu_stream_status_unavailable", "gpu_encoder_active", "sunshine_app_active", "unexpected_login_session", "shutdown_inhibited", "logind_poweroff_rejected_or_unknown", "untrusted arbitrary detail"):
            stdout = json.dumps({"operation": "shutdown", "accepted": False, "blocker": blocker}).encode()
            with patch.object(client, "settings", return_value=("shutdown", "host", "public", b"private")), patch.object(client.subprocess, "run", return_value=SimpleNamespace(stdout=stdout, returncode=1)):
                result = client.run({}, "shutdown")
                self.assertFalse(result["accepted"])
                self.assertEqual(result.get("blocker"), blocker if blocker in client.BLOCKERS else None)


    def test_power_outcome_classification(self):
        import json
        from types import SimpleNamespace
        cases = [
            (True, 0, None, "request_accepted"),
            (True, 255, None, "host_acknowledged_transport_error"),
            (True, 1, None, "host_acknowledged_transport_error"),
            (False, 1, "gpu_encoder_active", "blocked"),
            (False, 1, "logind_poweroff_rejected_or_unknown", "outcome_unknown"),
            (False, 1, "host_preflight_or_execution_failed", "outcome_unknown"),
            (False, 1, None, "outcome_unknown"),
            (False, 255, "gpu_encoder_active", "outcome_unknown"),
        ]
        for ack, rc, blocker, outcome in cases:
            with self.subTest(ack=ack, rc=rc, blocker=blocker):
                stdout = json.dumps({"operation": "shutdown", "accepted": ack, "blocker": blocker}).encode()
                with patch.object(client, "settings", return_value=("shutdown", "host", "public", b"private")), patch.object(client.subprocess, "run", return_value=SimpleNamespace(stdout=stdout, returncode=rc)):
                    result = client.run({}, "shutdown")
                self.assertEqual(result["outcome"], outcome)
                self.assertIs(result["host_acknowledged"], ack)
                self.assertIs(result["accepted"], ack and rc == 0)
                self.assertFalse(result["state_verified"])
                self.assertEqual("next_step" in result, outcome in ("host_acknowledged_transport_error", "outcome_unknown"))

    def test_missing_response_is_unknown_not_verified_failure(self):
        import json
        from io import StringIO
        from types import SimpleNamespace
        for stdout in (b"", b"{", b'{"operation":"wake","accepted":true}'):
            output = StringIO()
            with patch.object(client, "settings", return_value=("shutdown", "host", "public", b"private")), patch.object(client.subprocess, "run", return_value=SimpleNamespace(stdout=stdout, returncode=255)), patch("sys.stdout", output):
                self.assertEqual(client.main("shutdown"), 1)
            result = json.loads(output.getvalue())
            self.assertEqual(result["outcome"], "outcome_unknown")
            self.assertIsNone(result["host_acknowledged"])
            self.assertFalse(result["state_verified"])



class ReadinessTests(unittest.TestCase):
    def sample(self, state="running", active=True, boot="1"):
        return {"schema": 1, "operation": "status",
                "boot_id": boot * 8 + "-1111-1111-1111-" + boot * 12,
                "system_state": state, "multi_user_active": active}

    def test_status_host_unprivileged_fixed_queries(self):
        with patch.object(status_host.os, "geteuid", return_value=1000), \
             patch.object(status_host.Path, "read_text", return_value=self.sample()["boot_id"]), \
             patch.object(status_host, "systemctl", side_effect=[(0, "running"), (0, "active")]) as query:
            self.assertEqual(status_host.observe(), self.sample())
            self.assertEqual([c.args for c in query.call_args_list],
                             [("is-system-running",), ("is-active", "multi-user.target")])
        with patch.object(status_host.os, "geteuid", return_value=0):
            with self.assertRaises(ValueError):
                status_host.observe()
        with self.assertRaises(ValueError):
            status_host.systemctl("poweroff")

    def test_degraded_is_not_ready_and_invalid_response_rejected(self):
        with patch.object(status_host.os, "geteuid", return_value=1000), \
             patch.object(status_host.Path, "read_text", return_value=self.sample()["boot_id"]), \
             patch.object(status_host, "systemctl", side_effect=[(1, "degraded"), (0, "active")]):
            self.assertFalse(readiness.ready(status_host.observe()))
        with patch.object(status_host.os, "geteuid", return_value=1000), \
             patch.object(status_host.Path, "read_text", return_value=self.sample()["boot_id"]), \
             patch.object(status_host, "systemctl", return_value=(1, "running")):
            with self.assertRaises(ValueError):
                status_host.observe()

    def test_probe_strict_schema_transport_and_redaction(self):
        import json
        from types import SimpleNamespace
        sample = self.sample()
        for obj, rc, valid in [(sample, 0, True), (sample, 255, False),
            ({**sample, "system_state": "private error"}, 0, False),
            ({**sample, "multi_user_active": 1}, 0, False),
            ({**sample, "extra": "secret"}, 0, False),
            ({**sample, "boot_id": "bad"}, 0, False),
            ({**sample, "schema": True}, 0, False)]:
            with patch.object(readiness, "ssh_request", return_value=SimpleNamespace(
                    stdout=json.dumps(obj).encode(), returncode=rc)) as req:
                result = readiness.probe(("host", "public", b"private"))
                self.assertEqual(result is not None, valid)
                req.assert_called_once_with("host", "public", b"private", "homelab-status", "status", 15)
        self.assertEqual(readiness.public(None)["power_state"], "UNKNOWN")
        self.assertNotIn("boot_id", readiness.public(sample, confirmed=True))
        self.assertIsNone(readiness.public(sample, confirmed=True)["compute_ready"])

    def test_two_samples_same_boot_required(self):
        a, b = self.sample(), self.sample(boot="2")
        with patch.object(readiness.time, "monotonic", side_effect=range(100)), \
             patch.object(readiness.time, "sleep"), \
             patch.object(readiness, "probe", side_effect=[b, b]) as probe:
            result = readiness.wait_ready(("host", "public", b"private"), initial=a)
            self.assertTrue(result["host_ready"])
            self.assertEqual(probe.call_count, 2)
        with patch.object(readiness, "WAIT_SECONDS", 8), \
             patch.object(readiness.time, "monotonic", side_effect=range(100)), \
             patch.object(readiness.time, "sleep"), \
             patch.object(readiness, "probe", return_value=None):
            self.assertFalse(readiness.wait_ready(("host", "public", b"private"), initial=a)["host_ready"])

    def test_wake_once_only_and_independent_readiness(self):
        for first, sent in [(None, True), (self.sample("starting", False), False),
                            (self.sample(), False)]:
            with patch.object(readiness, "settings", return_value=("wake", "nas", "public", b"key")), \
                 patch.object(readiness, "connection_settings", return_value=("mint", "public", b"key")), \
                 patch.object(readiness, "probe", return_value=first), \
                 patch.object(readiness, "run", return_value={"accepted": False,
                     "host_acknowledged": None, "outcome": "outcome_unknown"}) as send, \
                 patch.object(readiness, "wait_ready", return_value=readiness.public(self.sample(), True)):
                result = readiness.wake({})
                self.assertEqual(send.call_count, int(sent))
                self.assertEqual(result["wake_requested"], sent)
                self.assertTrue(result["host_ready"])
                self.assertIsNone(result["compute_ready"])
                self.assertEqual(result["request_accepted"], False if sent else None)

    def test_invalid_status_config_never_wakes(self):
        with patch.object(readiness, "settings", return_value=("wake", "nas", "public", b"key")), \
             patch.object(readiness, "connection_settings", side_effect=ValueError("private")), \
             patch.object(readiness, "run") as send:
            with self.assertRaises(ValueError):
                readiness.wake({})
            send.assert_not_called()

    def test_opt_in_exit_requires_readiness_not_ack(self):
        from io import StringIO
        import json
        with patch.dict(os.environ, {"HOMELAB_WAKE_VERIFY_READY": "true"}, clear=True), \
             patch.object(readiness, "wake", return_value={**readiness.public(None),
                                                          "request_accepted": True}), \
             patch("sys.stdout", new_callable=StringIO) as output:
            self.assertEqual(readiness.wake_main(), 1)
            self.assertFalse(json.loads(output.getvalue())["host_ready"])
        with patch.dict(os.environ, {}, clear=True), patch.object(readiness, "main", return_value=0) as legacy:
            self.assertEqual(readiness.wake_main(), 0)
            legacy.assert_called_once_with("wake")



class ShutdownObservationTests(unittest.TestCase):
    connection = ("192.168.5.20", "public", b"status-key")
    power = ("shutdown", "192.168.5.20", "public", b"shutdown-key")
    sample = {"schema": 1, "operation": "status",
              "boot_id": "11111111-1111-1111-1111-111111111111",
              "system_state": "running", "multi_user_active": True}

    def test_preflight_mismatch_or_missing_status_never_shuts_down(self):
        for conn in [("192.168.5.21", "public", b"status-key"),
                     ("192.168.5.20", "different-pin", b"status-key"),
                     ("192.168.5.20", "public", b"shutdown-key")]:
            with patch.object(readiness, "settings", return_value=self.power), \
                 patch.object(readiness, "connection_settings", return_value=conn), \
                 patch.object(readiness, "run") as request:
                with self.assertRaises(ValueError):
                    readiness.shutdown({})
                request.assert_not_called()
        for sample in [None, {**self.sample, "system_state": "stopping"}]:
            with patch.object(readiness, "settings", return_value=self.power), \
                 patch.object(readiness, "connection_settings", return_value=self.connection), \
                 patch.object(readiness, "probe", return_value=sample), \
                 patch.object(readiness, "run") as request:
                result = readiness.shutdown({})
                self.assertFalse(result["shutdown_requested"])
                request.assert_not_called()

    def test_acknowledged_transport_error_and_observed_disappearance(self):
        for accepted in (False, True):
            with patch.object(readiness, "settings", return_value=self.power), \
                 patch.object(readiness, "connection_settings", return_value=self.connection), \
                 patch.object(readiness, "probe", return_value=self.sample), \
                 patch.object(readiness, "run", return_value={
                     "accepted": accepted, "host_acknowledged": True,
                     "outcome": "request_accepted" if accepted else "host_acknowledged_transport_error"}) as request, \
                 patch.object(readiness, "wait_shutdown", return_value=(
                     True, None, "shutdown_acknowledged_ssh_unreachable")) as wait:
                result = readiness.shutdown({})
                request.assert_called_once_with({}, "shutdown")
                wait.assert_called_once_with(self.connection, self.sample["boot_id"])
                self.assertTrue(result["shutdown_observed"])
                self.assertTrue(result["ssh_unreachable"])
                self.assertEqual(result["power_state"], "UNKNOWN")
                self.assertFalse(result["state_verified"])
                self.assertFalse(result["physical_off_verified"])
                self.assertIs(result["accepted"], accepted)
                self.assertNotIn("boot_id", result)

    def test_blocked_unknown_and_exception_never_pass_or_retry(self):
        cases = [
            {"accepted": False, "host_acknowledged": False,
             "outcome": "blocked", "blocker": "gpu_encoder_active"},
            {"accepted": False, "host_acknowledged": None, "outcome": "outcome_unknown"},
            ValueError("private error"),
        ]
        for response in cases:
            with patch.object(readiness, "settings", return_value=self.power), \
                 patch.object(readiness, "connection_settings", return_value=self.connection), \
                 patch.object(readiness, "probe", return_value=self.sample), \
                 patch.object(readiness, "run", side_effect=[response]) as request, \
                 patch.object(readiness, "wait_shutdown") as wait:
                result = readiness.shutdown({})
                self.assertTrue(result["shutdown_requested"])
                self.assertFalse(result["shutdown_observed"])
                if isinstance(response, dict) and "blocker" in response:
                    self.assertEqual(result["blocker"], response["blocker"])
                request.assert_called_once()
                wait.assert_not_called()

    def test_three_consecutive_tcp_failures_required(self):
        with patch.object(readiness.time, "monotonic", side_effect=range(100)), \
             patch.object(readiness.time, "sleep"), \
             patch.object(readiness, "ssh_endpoint_unreachable",
                          side_effect=[True, True, False, True, None, True, True, True]) as check, \
             patch.object(readiness, "probe", return_value=None):
            result = readiness.wait_shutdown(self.connection, self.sample["boot_id"])
            self.assertTrue(result[0])
            self.assertEqual(check.call_count, 8)

    def test_reachable_ssh_without_valid_status_does_not_pass(self):
        with patch.object(readiness, "SHUTDOWN_WAIT_SECONDS", 10), \
             patch.object(readiness.time, "monotonic", side_effect=range(100)), \
             patch.object(readiness.time, "sleep"), \
             patch.object(readiness, "ssh_endpoint_unreachable", return_value=False), \
             patch.object(readiness, "probe", return_value=None):
            self.assertFalse(readiness.wait_shutdown(self.connection, self.sample["boot_id"])[0])

    def test_new_boot_is_conflict(self):
        new = {**self.sample, "boot_id": "22222222-2222-2222-2222-222222222222"}
        with patch.object(readiness.time, "monotonic", side_effect=range(100)), \
             patch.object(readiness.time, "sleep"), \
             patch.object(readiness, "ssh_endpoint_unreachable", return_value=False), \
             patch.object(readiness, "probe", return_value=new):
            self.assertEqual(readiness.wait_shutdown(self.connection, self.sample["boot_id"]),
                             (False, new, "different_boot_observed"))

    def test_tcp_check_only_fixed_port_and_bounded_errors(self):
        import errno
        with patch.object(readiness.socket, "create_connection") as connect:
            self.assertFalse(readiness.ssh_endpoint_unreachable(self.connection[0], 3))
            connect.assert_called_once_with((self.connection[0], 22), timeout=3)
        for error, expected in [(TimeoutError(), True), (ConnectionRefusedError(), True),
                                (OSError(errno.EHOSTUNREACH, "unreachable"), True),
                                (OSError(errno.ENETUNREACH, "no route"), None),
                                (PermissionError(), None)]:
            with patch.object(readiness.socket, "create_connection", side_effect=error):
                self.assertIs(readiness.ssh_endpoint_unreachable(self.connection[0], 3), expected)

    def test_gate_and_exit_status(self):
        import json
        from io import StringIO
        for observed in (True, False):
            with patch.dict(os.environ, {"HOMELAB_SHUTDOWN_VERIFY": "true"}, clear=True), \
                 patch.object(readiness, "shutdown", return_value={
                     **readiness.shutdown_result(), "shutdown_observed": observed}), \
                 patch("sys.stdout", new_callable=StringIO) as output:
                self.assertEqual(readiness.shutdown_main(), 0 if observed else 1)
                self.assertFalse(json.loads(output.getvalue())["physical_off_verified"])
        with patch.dict(os.environ, {"HOMELAB_SHUTDOWN_VERIFY": "invalid"}, clear=True), \
             patch.object(readiness, "shutdown") as execute, patch("sys.stdout", new_callable=StringIO):
            self.assertEqual(readiness.shutdown_main(), 1)
            execute.assert_not_called()
        with patch.dict(os.environ, {}, clear=True), patch.object(readiness, "main", return_value=0) as legacy:
            self.assertEqual(readiness.shutdown_main(), 0)
            legacy.assert_called_once_with("shutdown")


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
