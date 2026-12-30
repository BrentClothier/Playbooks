"""Synthetic tests only; never invoke host commands."""
import unittest
from unittest.mock import patch
import admin_mcp_preflight as p

def app():
    return {"id":p.APP,"custom_app":True,"state":"RUNNING","config":{
        "services":{p.APP:{"image":"ghcr.io/brentclothier/homelab-mcp@sha256:"+"a"*64},
        "openai-tunnel-client":{"image":p.TUNNEL}}}}

class PreflightTests(unittest.TestCase):
    def test_layout(self):
        a=app()
        self.assertEqual(set(p.config_refs(a)),p.SERVICES)
        a["config"]["services"][p.APP]["privileged"]=True
        with self.assertRaises(ValueError): p.config_refs(a)

    def test_unpinned(self):
        a=app()
        a["config"]["services"][p.APP]["image"]="ghcr.io/brentclothier/homelab-mcp:latest"
        with self.assertRaises(ValueError): p.config_refs(a)

    def test_extra_service(self):
        a=app()
        a["config"]["services"]["unexpected"]={}
        with self.assertRaises(ValueError): p.config_refs(a)

    def test_success_never_authorizes(self):
        with patch.object(p,"app_read",side_effect=[app(),app()]), \
             patch.object(p,"runtime",return_value={p.APP:("id","image","start")}), \
             patch.object(p,"cached"),patch.object(p,"pools"), \
             patch.object(p,"replication",return_value="auto-2026-12-30_04-15"), \
             patch.object(p,"replica_points"):
            result=p.collect()
        self.assertTrue(result["passed"])
        self.assertFalse(result["deployment_authorized"])
        self.assertFalse(result["rollback_tested"])

    def test_drift(self):
        changed=app()
        changed["config"]["services"][p.APP]["environment"]={"SECRET":"NOT_FOR_OUTPUT"}
        with patch.object(p,"app_read",side_effect=[app(),changed]), \
             patch.object(p,"runtime",return_value={p.APP:("id","image","start")}), \
             patch.object(p,"cached"),patch.object(p,"pools"), \
             patch.object(p,"replication",return_value="auto-2026-12-30_04-15"), \
             patch.object(p,"replica_points"):
            result=p.collect()
        self.assertFalse(result["passed"])
        self.assertFalse(result["checks"]["stable_observation"])
        self.assertNotIn("NOT_FOR_OUTPUT",str(result))

    def test_error_is_redacted(self):
        with patch.object(p,"app_read",side_effect=RuntimeError("PRIVATE")):
            result=p.collect()
        self.assertFalse(result["passed"])
        self.assertNotIn("PRIVATE",str(result))

    def test_number(self):
        for value in (True,0,-1,"0","garbage",2**64):
            with self.assertRaises(ValueError): p.number(value)

    def test_snapshot_mismatch(self):
        def fixture(argv):
            import json
            ds=json.loads(argv[3])[0][2]
            if argv[2]=="pool.dataset.query":
                return [{"id":ds,"type":"FILESYSTEM","locked":False,"mountpoint":"/mnt/"+ds,
                         "readonly":{"rawvalue":"on" if ds.startswith("Backup/") else "off"}}]
            return [{"id":ds,"properties":{"guid":{"rawvalue":2 if ds.startswith("Backup/") else 1},
                     "creation":{"rawvalue":100}}}]
        with patch.object(p,"read_json",side_effect=fixture):
            with self.assertRaises(ValueError): p.replica_points("auto-2026-12-30_04-15",101)

if __name__=="__main__": unittest.main()
