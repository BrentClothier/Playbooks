import json
import unittest
import semaphore_admin_mcp_preflight as c

class ClientTests(unittest.TestCase):
    def fixture(self):
        return {"workflow":"admin_mcp_host_preflight","version":1,
                "checks":dict.fromkeys(c.CHECKS,True),"passed":True,
                "deployment_authorized":False,"rollback_tested":False}
    def test_projection(self):
        a=self.fixture()
        a["private"]="secret"
        self.assertNotIn("secret",str(c.validate(json.dumps(a),0)))
    def test_inconsistent(self):
        for key,value in [("deployment_authorized",True),("version",True),("passed",False),("checks",{})]:
            a=self.fixture()
            a[key]=value
            with self.assertRaises(ValueError): c.validate(json.dumps(a),0)
        with self.assertRaises(ValueError): c.validate(json.dumps(self.fixture()),1)
    def test_failure(self):
        a=self.fixture()
        a["checks"]["runtime_matches"]=False
        a["passed"]=False
        self.assertFalse(c.validate(json.dumps(a),1)["passed"])
    def test_missing_settings(self):
        with self.assertRaises(ValueError): c.run({})

if __name__=="__main__": unittest.main()
