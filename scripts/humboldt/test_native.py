import copy
import json
import unittest
from unittest.mock import patch

import native_legistar_host as host
import prepare_native as prep
import semaphore_legistar as client


DB_IMAGE = "ghcr.io/brentclothier/humboldt-native-db@sha256:" + "a" * 64
APP_IMAGE = "ghcr.io/brentclothier/humboldt-native-app@sha256:" + "b" * 64
POLICY = {"db_image": DB_IMAGE, "app_image": APP_IMAGE, "ingest_password": "c" * 64}
NET = "d" * 64
RESULT = {"outcome": "completed", "meetings_seen": 5, "meetings_written": 5}


def fixtures():
    db = {"Id": "dbid", "HostConfig": {"PortBindings": None},
          "Mounts": [{"Type": "bind", "Source": host.DB_PATH,
                      "Destination": "/var/lib/postgresql/data", "RW": True}],
          "NetworkSettings": {"Networks": {"backend": {"NetworkID": NET, "Aliases": ["db"]}}}}
    api = {"Id": "apiid", "HostConfig": {"PortBindings": {
        "8780/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8780"}]}},
        "NetworkSettings": {"Networks": {"backend": {"NetworkID": NET}}}}
    net = {"Driver": "bridge", "Scope": "local", "Internal": False,
           "Labels": {"com.docker.compose.project": "ix-humboldt",
                      "com.docker.compose.network": "backend"},
           "Containers": {"dbid": {}, "apiid": {}}}
    return db, api, net


class RunnerTests(unittest.TestCase):
    def test_network(self):
        db, api, net = fixtures()
        with patch.object(host, "service", side_effect=[db, api]), patch.object(host, "inspect", return_value=net):
            self.assertEqual(host.verified_network(POLICY), NET)

    def test_extra_network_member_blocks(self):
        db, api, net = fixtures()
        net["Containers"]["unexpected"] = {}
        with patch.object(host, "service", side_effect=[db, api]), patch.object(host, "inspect", return_value=net):
            with self.assertRaises(ValueError):
                host.verified_network(POLICY)

    def test_database_port_blocks(self):
        db, api, net = fixtures()
        db["HostConfig"]["PortBindings"] = {"5432/tcp": []}
        with patch.object(host, "service", side_effect=[db, api]), patch.object(host, "inspect", return_value=net):
            with self.assertRaises(ValueError):
                host.verified_network(POLICY)

    def test_wrong_mount_blocks(self):
        db, api, net = fixtures()
        db["Mounts"][0]["Source"] = "/unexpected"
        with patch.object(host, "service", side_effect=[db, api]), patch.object(host, "inspect", return_value=net):
            with self.assertRaises(ValueError):
                host.verified_network(POLICY)

    def test_fixed_run_no_mount_or_secret_argument(self):
        with patch.object(host, "verified_network", return_value=NET), patch.object(
            host, "docker", side_effect=[b"", json.dumps(RESULT).encode()]
        ) as docker:
            self.assertEqual(host.execute(POLICY), RESULT)
            args = docker.call_args.args[0]
            self.assertEqual(args[-4:], ["python", APP_IMAGE, "-m", "humboldt_etl.native_job"])
            self.assertIn("--pull=never", args)
            self.assertIn("--read-only", args)
            self.assertNotIn("-v", args)
            self.assertNotIn("--mount", args)
            self.assertNotIn(POLICY["ingest_password"], args)
            self.assertEqual(docker.call_args.kwargs["env"]["DATABASE_USER"], "humboldt_ingest")

    def test_leftover_blocks_without_starting(self):
        with patch.object(host, "docker", return_value=b"humboldt-native-legistar") as docker:
            with self.assertRaises(ValueError):
                host.execute(POLICY)
            self.assertEqual(docker.call_count, 1)

    def test_partial_job_not_success(self):
        with patch.object(host, "verified_network", return_value=NET), patch.object(
            host, "docker", side_effect=[b"", b'{"outcome":"completed","meetings_seen":5,"meetings_written":4}']
        ):
            with self.assertRaises(ValueError):
                host.execute(POLICY)


class ClientTests(unittest.TestCase):
    def test_only_clean_completed_success(self):
        reply = json.dumps(RESULT).encode()
        self.assertEqual(client.interpret(reply, 0), RESULT)
        self.assertEqual(client.interpret(reply, 255), {"outcome": "unverified"})
        self.assertEqual(client.interpret(b'{"outcome":"blocked"}', 1), {"outcome": "blocked"})
        self.assertEqual(client.interpret(b'{"outcome":"completed","meetings_seen":0,"meetings_written":0}', 0),
                         {"outcome": "unverified"})

    def test_invalid_reply(self):
        with self.assertRaises(ValueError):
            client.interpret(b"not-json", 0)

    def test_host_injection_rejected(self):
        with self.assertRaises(ValueError):
            client.settings({"HUMBOLDT_RUNNER_HOST": "-oProxyCommand=bad"})


class PreparationTests(unittest.TestCase):
    def test_digest_only(self):
        with self.assertRaises(ValueError):
            prep.variables("ghcr.io/brentclothier/humboldt-native-db:latest", APP_IMAGE)
        v = prep.variables(DB_IMAGE, APP_IMAGE)
        self.assertEqual(len({v[k] for k in ("HUMBOLDT_ADMIN_PASSWORD", "HUMBOLDT_INGEST_PASSWORD",
                                           "HUMBOLDT_READER_PASSWORD")}), 3)

    def model(self, v):
        return {"name": "ix-humboldt", "services": {
            "db": {"image": DB_IMAGE, "networks": {"backend": None},
                   "environment": {"POSTGRES_PASSWORD": v["HUMBOLDT_ADMIN_PASSWORD"],
                                   "HUMBOLDT_INGEST_PASSWORD": v["HUMBOLDT_INGEST_PASSWORD"],
                                   "HUMBOLDT_READER_PASSWORD": v["HUMBOLDT_READER_PASSWORD"]},
                   "volumes": [{"type": "bind", "source": str(prep.DB),
                                "target": "/var/lib/postgresql/data", "bind": {"create_host_path": False}}]},
            "api": {"image": APP_IMAGE, "networks": {"backend": None},
                    "entrypoint": ["python", "-m", "uvicorn", "humboldt_etl.research_api:app",
                                   "--host", "0.0.0.0", "--port", "8780"],
                    "environment": {"RESEARCH_DB_PASSWORD": v["HUMBOLDT_READER_PASSWORD"]},
                    "ports": [{"host_ip": "127.0.0.1", "published": "8780", "target": 8780}]}},
            "networks": {"backend": {"name": "ix-humboldt_backend", "driver": "bridge"}}}

    def test_render_rejects_exposure_and_admin_secret(self):
        v = prep.variables(DB_IMAGE, APP_IMAGE)
        model = self.model(v)
        good = copy.deepcopy(model)
        with patch.object(prep.subprocess, "run") as run:
            run.return_value.stdout = json.dumps(good).encode()
            actual = prep.render(v)
            self.assertNotIn("name", actual)
            self.assertNotIn("name", actual["networks"]["backend"])
            model["services"]["api"]["ports"][0]["host_ip"] = "0.0.0.0"
            run.return_value.stdout = json.dumps(model).encode()
            with self.assertRaises(ValueError):
                prep.render(v)
            old_api = copy.deepcopy(good)
            old_api["services"]["api"]["entrypoint"][3] = "humboldt_etl.api:app"
            run.return_value.stdout = json.dumps(old_api).encode()
            with self.assertRaises(ValueError):
                prep.render(v)
            good["services"]["api"]["environment"]["RESEARCH_DB_PASSWORD"] = v["HUMBOLDT_ADMIN_PASSWORD"]
            run.return_value.stdout = json.dumps(good).encode()
            with self.assertRaises(ValueError):
                prep.render(v)


if __name__ == "__main__":
    unittest.main()
