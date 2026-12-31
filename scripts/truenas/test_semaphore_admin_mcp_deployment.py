import base64
import json
from pathlib import Path
import stat
import subprocess
import unittest
from unittest.mock import patch

import semaphore_admin_mcp_deployment as client

IDENT = "a"*64


class DeploymentClientTests(unittest.TestCase):
    def env(self):
        return {
            "HOMELAB_MCP_DEPLOY_OPERATION":"apply",
            "HOMELAB_MCP_DEPLOY_PLAN_ID":IDENT,
            "HOMELAB_MCP_DEPLOY_HOST":"example.invalid",
            "HOMELAB_MCP_DEPLOY_HOST_KEY":"ssh-ed25519 "+"A"*64,
            "HOMELAB_MCP_DEPLOY_KEY_B64":base64.b64encode(
                b"-----BEGIN OPENSSH PRIVATE KEY-----\nsynthetic\n-----END OPENSSH PRIVATE KEY-----\n").decode()
        }

    def test_exact_pinned_transport_and_sanitized_response(self):
        def invoke(argv, **kw):
            self.assertEqual(argv[0],"/usr/bin/ssh")
            self.assertEqual(argv[-4:],["-l",client.USER,"example.invalid","admin-mcp-deployment"])
            self.assertIn("StrictHostKeyChecking=yes",argv)
            self.assertIn("ClearAllForwardings=yes",argv)
            self.assertIn("IdentityAgent=none",argv)
            self.assertIn("ForwardAgent=no",argv)
            self.assertNotIn(IDENT," ".join(argv))
            self.assertEqual(kw["input"],b"apply "+IDENT.encode()+b"\n")
            self.assertEqual(kw["env"],{"PATH":"/usr/bin:/bin","LC_ALL":"C"})
            key = Path(argv[argv.index("-i")+1])
            self.assertEqual(stat.S_IMODE(key.stat().st_mode),0o600)
            known = key.parent/"known_hosts"
            self.assertEqual(known.read_text(),"example.invalid ssh-ed25519 "+"A"*64+"\n")
            return subprocess.CompletedProcess(argv,0,json.dumps({
                "state":"SUBMITTED","plan_id":IDENT,"job_id":77}).encode(),b"")
        with patch.object(client.subprocess,"run",side_effect=invoke) as run:
            result = client.run(self.env())
        self.assertEqual(result,{"workflow":client.WORKFLOW,"state":"SUBMITTED",
                                 "job_id":77,"deployment_verified":False})
        self.assertEqual(run.call_count,1)

    def test_probe_and_reject_other_commands(self):
        env = self.env()
        env.update(HOMELAB_MCP_DEPLOY_OPERATION="probe",HOMELAB_MCP_DEPLOY_PLAN_ID="")
        self.assertEqual(client.request_bytes(env),(b"probe\n","probe",""))
        for change in ({"HOMELAB_MCP_DEPLOY_OPERATION":"finish"},
                       {"HOMELAB_MCP_DEPLOY_PLAN_ID":"x"},
                       {"HOMELAB_MCP_DEPLOY_OPERATION":"probe"},
                       {"HOMELAB_MCP_DEPLOY_HOST":"-oProxyCommand=bad"},
                       {"HOMELAB_MCP_DEPLOY_HOST_KEY":"bad"},
                       {"HOMELAB_MCP_DEPLOY_KEY_B64":"!"}):
            with self.subTest(change=change), patch.object(client.subprocess,"run") as run:
                with self.assertRaises(ValueError):
                    client.run({**self.env(),**change})
                run.assert_not_called()

    def test_response_identity_and_exit_status(self):
        for row,code in (({"state":"SUBMITTED","plan_id":"b"*64,"job_id":77},0),
                         ({"state":"SUBMITTED","plan_id":IDENT,"job_id":True},0),
                         ({"state":"SUBMITTED","plan_id":IDENT,"job_id":77},1),
                         ({"state":"COMPLETE","plan_id":IDENT,"job_id":77},0),
                         ({"state":"SUBMITTED","plan_id":IDENT,"job_id":77,"secret":"x"},0)):
            with self.subTest(row=row,code=code), self.assertRaises(ValueError):
                client.validate(json.dumps(row).encode(),code,"apply",IDENT)
        self.assertEqual(client.validate(b'{"state":"REMOTE_READY","submission_attempted":false}',0,"probe","")["state"],"REMOTE_READY")
        self.assertEqual(client.validate(json.dumps({"state":"REVIEW_REQUIRED","plan_id":IDENT}).encode(),1,"apply",IDENT)["state"],"REVIEW_REQUIRED")

    def test_timeout_never_retries(self):
        with patch.object(client.subprocess,"run",side_effect=subprocess.TimeoutExpired("ssh",610)) as run:
            with self.assertRaises(subprocess.TimeoutExpired):
                client.run(self.env())
        self.assertEqual(run.call_count,1)


if __name__ == "__main__":
    unittest.main()
