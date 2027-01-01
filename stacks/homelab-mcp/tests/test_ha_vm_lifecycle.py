import io
import json
import stat
import os
import sys
import tempfile
import time
import unittest
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import truenas_ha_lifecycle as vm

IDENT = "a"*64
CONFIG = "b"*64
PLAN = "c"*64
RUNNING = (IDENT,CONFIG,"RUNNING",123)
STOPPED = (IDENT,CONFIG,"STOPPED",None)
BASE = (*RUNNING,"ha-vm-2026-12-31_21-14",57711)


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name,value in (("ROOT",self.root),("PLAN",None)):
            p = patch.object(vm,name,value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(vm,"fence",side_effect=lambda: nullcontext())
        p.start()
        self.addCleanup(p.stop)

    def env(self, **extra):
        return patch.dict(os.environ,{"TRUENAS_ADMIN_ENABLED":"true",
            "TRUENAS_HA_VM_LIFECYCLE_ENABLED":"true",
            "TRUENAS_HA_VM_IDENTITY_SHA256":IDENT,
            "TRUENAS_HA_VM_RECOVERY_VERIFIED_IDENTITY":IDENT,**extra},clear=True)

    def test_fixed_rpc_contract(self):
        self.assertEqual(vm.action_spec("stop")[2:],("vm.stop",[1,{"force":False,"force_after_timeout":False}]))
        self.assertEqual(vm.action_spec("start")[2:],("vm.start",[1,{"overcommit":False}]))
        for action in ("restart","force","poweroff","legacy",1,None):
            with self.assertRaises(ValueError):
                vm.action_spec(action)


    def commissioning_record(self):
        return {"version":1,"enabled":True,"identity":IDENT,
                "recovery_verified_identity":IDENT,"scope":"isolated_vm_disk_recovery"}

    def test_owner_record_strict_schema(self):
        row = self.commissioning_record()
        self.assertEqual(vm.parse_commissioning(json.dumps(row)),(IDENT,IDENT))
        for changes in ({"enabled":False},{"enabled":1},{"version":True},
                        {"version":2},{"scope":"full_restore"},
                        {"identity":"bad"},{"recovery_verified_identity":"d"*64},
                        {"extra":True}):
            with self.assertRaises(ValueError):
                vm.parse_commissioning(json.dumps({**row,**changes}))
        with self.assertRaises(ValueError):
            vm.parse_commissioning(json.dumps(row)[:-1]+',"enabled":true}')
        with self.assertRaises(ValueError):
            vm.parse_commissioning(json.dumps({k:v for k,v in row.items() if k != "scope"}))

    def test_owner_file_metadata_and_symlink(self):
        path = self.root / vm.COMMISSIONING_NAME
        path.write_text(json.dumps(self.commissioning_record()))
        actual = path.stat()
        from types import SimpleNamespace
        values = {key:getattr(actual,key) for key in
                  ("st_dev","st_ino","st_size","st_mtime_ns","st_ctime_ns")}
        values.update(st_uid=0,st_gid=456,st_nlink=1,st_mode=stat.S_IFREG|0o440)
        valid = SimpleNamespace(**values)
        with patch.object(vm,"receipt_storage"), \
                patch.object(vm.os,"geteuid",return_value=123), \
                patch.object(vm.os,"getegid",return_value=456), \
                patch.object(vm.os,"fstat",return_value=valid) as fs, \
                patch.object(Path,"lstat",return_value=valid):
            self.assertEqual(vm.commissioning_file(),(IDENT,IDENT))
            for invalid in ({"st_uid":123},{"st_gid":0},{"st_nlink":2},
                            {"st_mode":stat.S_IFREG|0o640},
                            {"st_mode":stat.S_IFREG|0o444},{"st_size":4097}):
                fs.return_value = SimpleNamespace(**{**values,**invalid})
                self.assertIsNone(vm.commissioning_file())
            fs.return_value = valid
            path.unlink()
            other = self.root / "other"
            other.write_text(json.dumps(self.commissioning_record()))
            path.symlink_to(other)
            self.assertIsNone(vm.commissioning_file())

    def test_owner_file_does_not_override_environment(self):
        with patch.dict(os.environ,{"TRUENAS_ADMIN_ENABLED":"true"},clear=True), \
                patch.object(vm,"commissioning_file",return_value=(IDENT,IDENT)) as local:
            self.assertTrue(vm.enabled())
            self.assertEqual(vm.pins_match(IDENT),(True,True))
            self.assertEqual(vm.pins_match("d"*64),(False,False))
            local.return_value = None
            self.assertFalse(vm.enabled())
            local.return_value = (IDENT,IDENT)
            os.environ["TRUENAS_ADMIN_ENABLED"] = "false"
            self.assertFalse(vm.enabled())
            os.environ["TRUENAS_ADMIN_ENABLED"] = "true"
            os.environ["TRUENAS_HA_VM_LIFECYCLE_ENABLED"] = "false"
            self.assertFalse(vm.enabled())
            self.assertEqual(vm.pins_match(IDENT),(False,False))
            local.reset_mock()
            os.environ["TRUENAS_HA_VM_LIFECYCLE_ENABLED"] = "true"
            self.assertEqual(vm.pins_match(IDENT),(False,False))
            local.assert_not_called()

    async def test_owner_file_preflight_missing_or_mismatched(self):
        with patch.dict(os.environ,{"TRUENAS_ADMIN_ENABLED":"true"},clear=True), \
                patch.object(vm,"commissioning_file",return_value=None) as local, \
                patch.object(vm,"binding",new=AsyncMock(return_value=RUNNING)), \
                patch.object(vm,"baseline",new=AsyncMock(return_value=BASE)) as base:
            self.assertFalse((await vm.preflight("stop"))["preflight_passed"])
            local.return_value = ("d"*64,"d"*64)
            self.assertFalse((await vm.preflight("stop"))["preflight_passed"])
            base.assert_not_awaited()
            local.return_value = (IDENT,IDENT)
            self.assertTrue((await vm.preflight("stop"))["preflight_passed"])

    async def test_private_binding(self):
        source = "USB_Storage_Space/homeassistant-test"
        row = {"uuid":"12345678-1234-1234-1234-123456789abc","autostart":True,
               "shutdown_timeout":90,"suspend_on_snapshot":True}
        attrs = [{"dtype":"DISK","path":"/dev/zvol/"+source},
                 {"dtype":"DISPLAY","bind":"127.0.0.1","password":"private"},
                 {"dtype":"NIC","mac":"private"},{"dtype":"USB","device":"private"}]
        disk = {"id":source,"type":"VOLUME","locked":False,
                "guid":{"rawvalue":"123456789"},"readonly":{"rawvalue":"off"},
                "volsize":{"rawvalue":"34359738368"},
                "encrypted":False,"key_loaded":False,
                "keystatus":{"parsed":None,"rawvalue":"none","value":"NONE",
                             "source":"NONE","source_info":None}}
        async def read(method,params):
            if method == "pool.dataset.query":
                return [disk]
            return {"state":"RUNNING","pid":123,"domain_state":"RUNNING"}
        with patch.object(vm.hv,"vm",new=AsyncMock(return_value=(row,attrs,source))), \
                patch.object(vm.tn,"_read",side_effect=read):
            before = await vm.binding()
            self.assertEqual(before[0],vm.digest([row["uuid"],source,123456789]))
            self.assertNotIn("private",str(before))
            disk["guid"]["rawvalue"] = "123456790"
            self.assertNotEqual((await vm.binding())[0],before[0])
            disk["guid"]["rawvalue"] = None
            with self.assertRaises(ValueError):
                await vm.binding()


    def test_positive_zvol_access_evidence(self):
        def row(enc, key, **flags):
            return {"encryption":{"rawvalue":enc},"keystatus":{"rawvalue":key},**flags}
        for value in (row("off","none"),row("off","-"),
                      row("off","none",locked=False,encrypted=False,key_loaded=False),
                      row("aes-256-gcm","available"),
                      row("aes-128-ccm","available",locked=False,encrypted=True,key_loaded=True)):
            self.assertTrue(vm.zvol_access_verified(value))
        for value in ({},row(None,None,locked=False),row("off",None),
                      row("off","available"),row("off","none",locked=True),
                      row("off","none",encrypted=True),row("off","none",locked=0),
                      row("aes-256-gcm","unavailable",locked=False),
                      row("aes-256-gcm","available",locked=True),
                      row("aes-256-gcm","available",key_loaded=False),
                      row("aes-256-gcm","available",encrypted=False),
                      row("aes-256-gcm",None),row("unknown","available")):
            self.assertFalse(vm.zvol_access_verified(value))


    def test_observed_unencrypted_projection_requires_all_affirmative_flags(self):
        observed = {"encrypted":False,"key_loaded":False,"locked":False,
                    "keystatus":{"parsed":None,"rawvalue":"none","value":"NONE",
                                 "source":"NONE","source_info":None}}
        self.assertTrue(vm.zvol_access_verified(observed))
        for flag in ("encrypted","key_loaded","locked"):
            self.assertFalse(vm.zvol_access_verified(
                {k:v for k,v in observed.items() if k != flag}))
            for wrong in (True,None,0,"false"):
                self.assertFalse(vm.zvol_access_verified({**observed,flag:wrong}))
        for wrong in (None,{},{"rawvalue":None},{"rawvalue":"available"},
                      {"rawvalue":"unavailable"}):
            self.assertFalse(vm.zvol_access_verified({**observed,"keystatus":wrong}))
        for wrong in (None,{},{"rawvalue":None},{"rawvalue":"unknown"},
                      {"rawvalue":"aes-256-gcm"}):
            self.assertFalse(vm.zvol_access_verified({**observed,"encryption":wrong}))
        self.assertFalse(vm.zvol_access_verified(
            {**observed,"encryption":{"rawvalue":"off"},"key_loaded":True}))

    async def test_preflight_distinguishes_access_and_uncommissioned_binding(self):
        with self.env(TRUENAS_HA_VM_LIFECYCLE_ENABLED="false"), \
             patch.object(vm,"binding",new=AsyncMock(side_effect=vm.ZvolAccessUnverified("private"))) as bind:
            result = await vm.preflight("stop")
            self.assertEqual(result["blocker"],"ZVOL_ACCESS_UNVERIFIED")
            self.assertFalse(result["binding_verified"])
            self.assertFalse(result["preflight_passed"])
            self.assertIsNone(result["confirmation"])
            self.assertNotIn("private",str(result))
            bind.side_effect = None
            bind.return_value = RUNNING
            result = await vm.preflight("stop")
            self.assertTrue(result["binding_verified"])
            self.assertFalse(result["preflight_passed"])
            self.assertEqual(result["blocker"],"COMMISSIONING_REQUIRED")

    async def test_default_disabled_and_missing_recovery(self):
        with patch.object(vm,"binding",new=AsyncMock(return_value=RUNNING)), \
                patch.object(vm,"baseline",new=AsyncMock()) as base:
            for cfg in ({"TRUENAS_HA_VM_LIFECYCLE_ENABLED":"false"},
                        {"TRUENAS_HA_VM_RECOVERY_VERIFIED_IDENTITY":""},
                        {"TRUENAS_HA_VM_IDENTITY_SHA256":"d"*64}):
                with self.env(**cfg):
                    result = await vm.preflight("stop")
                    self.assertFalse(result["preflight_passed"])
                    self.assertIsNone(result["confirmation"])
                    with self.assertRaises(ValueError):
                        await vm.execute("stop","invalid",True)
            base.assert_not_awaited()

    async def test_baseline_requires_fresh_replica_and_guest_idle(self):
        pools = [{"name":name,"status":"ONLINE","healthy":True} for name in ("USB_Storage_Space","Backup")]
        with self.env(), patch.object(vm,"binding",new=AsyncMock(return_value=RUNNING)), \
                patch.object(vm.tn,"_read",new=AsyncMock(return_value=pools)), \
                patch.object(vm.hv,"backup_audit",new=AsyncMock(return_value={
                    "recovery_baseline_verified":True,"snapshot":BASE[4],"replication_job_id":BASE[5]})) as audit, \
                patch.object(vm,"idle",new=AsyncMock()), \
                patch.object(vm,"guest_ready",new=AsyncMock(return_value=True)) as ready:
            self.assertEqual(await vm.baseline("stop"),BASE)
            ready.assert_awaited_once_with(check_backup=True)
            audit.return_value["recovery_baseline_verified"] = False
            with self.assertRaises(ValueError):
                await vm.baseline("stop")


    async def test_return_to_service_after_completed_stop(self):
        row = self.receipt("stop","COMPLETE",41)
        raw = {"id":41,"method":"vm.stop","arguments":vm.action_spec("stop")[3],
               "state":"SUCCESS","time_started":row["submitted_at"],
               "time_finished":row["submitted_at"]}
        pools = [{"name":"USB_Storage_Space","status":"ONLINE","healthy":True}]
        with self.env(), patch.object(vm,"binding",new=AsyncMock(return_value=STOPPED)), \
                patch.object(vm.tn,"_read",new=AsyncMock(return_value=pools)), \
                patch.object(vm.hv,"backup_audit",new=AsyncMock(side_effect=RuntimeError("backup unavailable"))) as audit, \
                patch.object(vm,"idle",new=AsyncMock()), \
                patch.object(vm,"admin_jobs",new=AsyncMock(return_value=[raw])):
            result = await vm.preflight("start")
            self.assertTrue(result["preflight_passed"])
            self.assertEqual(result["admission"],"PRIOR_COMPLETED_STOP")
            audit.assert_not_awaited()
            raw["arguments"] = [2,{"force":False,"force_after_timeout":False}]
            self.assertFalse((await vm.preflight("start"))["preflight_passed"])
            raw["arguments"] = vm.action_spec("stop")[3]
            pools[0]["healthy"] = False
            self.assertFalse((await vm.preflight("start"))["preflight_passed"])

    async def test_no_recovery_admission_without_matching_latest_completed_stop(self):
        row = self.receipt("stop","COMPLETE",41)
        self.assertEqual(vm.latest_completed_stop(IDENT,CONFIG),row)
        self.assertIsNone(vm.latest_completed_stop(IDENT,"d"*64))
        self.assertIsNone(vm.latest_completed_stop("d"*64,CONFIG))
        later = {**row,"plan_id":"e"*64,"action":"start","job_id":None,
                 "initial_pid":None,"submitted_at":"2099-01-01T00:00:00+00:00"}
        vm.save(vm.path_for(later["plan_id"]),later,initial=True)
        self.assertIsNone(vm.latest_completed_stop(IDENT,CONFIG))
        later["phase"] = "PENDING"
        vm.save(vm.path_for(later["plan_id"]),later)
        with self.assertRaises(ValueError):
            vm.latest_completed_stop(IDENT,CONFIG)

    async def test_stop_reserves_return_receipt_capacity(self):
        self.receipt("stop","COMPLETE",41)
        with self.env(), patch.object(vm,"MAX_RECEIPTS",2), \
                patch.object(vm,"binding",new=AsyncMock(return_value=RUNNING)), \
                patch.object(vm.tn,"_read",new=AsyncMock()) as read:
            self.assertFalse((await vm.preflight("stop"))["preflight_passed"])
            read.assert_not_awaited()

    async def test_submit_once_and_preserve_receipt(self):
        with self.env(), patch.object(vm,"binding",new=AsyncMock(return_value=RUNNING)), \
                patch.object(vm,"baseline",new=AsyncMock(return_value=BASE)), \
                patch.object(vm,"idle",new=AsyncMock()), \
                patch.object(vm,"admin_jobs",new=AsyncMock(return_value=[{"id":40}])), \
                patch.object(vm.tn,"_admin_exchange",new=AsyncMock(return_value=41)) as submit:
            plan = await vm.preflight("stop")
            self.assertTrue(plan["preflight_passed"])
            with self.assertRaises(ValueError):
                await vm.execute("stop",plan["confirmation"],False)
            result = await vm.execute("stop",plan["confirmation"],True)
            self.assertEqual(result["state"],"SUBMITTED")
            self.assertEqual(result["job_id"],41)
            self.assertEqual(vm.load(vm.path_for(result["plan_id"]))["phase"],"SUBMITTED")
            submit.assert_awaited_once_with("vm.stop",[1,{"force":False,"force_after_timeout":False}])
            with self.assertRaises(ValueError):
                await vm.execute("stop",plan["confirmation"],True)
            self.assertFalse((await vm.preflight("stop"))["preflight_passed"])
            submit.assert_awaited_once()

    async def test_ambiguous_start_fences_restart(self):
        base = (*STOPPED,BASE[4],BASE[5])
        with self.env(), patch.object(vm,"binding",new=AsyncMock(return_value=STOPPED)), \
                patch.object(vm,"baseline",new=AsyncMock(return_value=base)), \
                patch.object(vm,"idle",new=AsyncMock()), \
                patch.object(vm,"admin_jobs",new=AsyncMock(return_value=[{"id":40}])), \
                patch.object(vm.tn,"_admin_exchange",new=AsyncMock(side_effect=RuntimeError("private"))) as submit:
            plan = await vm.preflight("start")
            with self.assertRaises(RuntimeError):
                await vm.execute("start",plan["confirmation"],True)
            path = next(self.root.glob("*.json"))
            self.assertEqual(vm.load(path)["phase"],"PENDING")
            self.assertFalse((await vm.preflight("start"))["preflight_passed"])
            submit.assert_awaited_once_with("vm.start",[1,{"overcommit":False}])

    async def test_expired_or_drifted_confirmation(self):
        with self.env(), patch.object(vm,"binding",new=AsyncMock(return_value=RUNNING)), \
                patch.object(vm,"baseline",new=AsyncMock(return_value=BASE)) as base, \
                patch.object(vm.tn,"_admin_exchange",new=AsyncMock()) as submit:
            plan = await vm.preflight("stop")
            vm.PLAN = (*vm.PLAN[:2],time.monotonic()-1,vm.PLAN[3])
            with self.assertRaises(ValueError):
                await vm.execute("stop",plan["confirmation"],True)
            plan = await vm.preflight("stop")
            base.return_value = (*RUNNING,BASE[4],57712)
            with self.assertRaises(ValueError):
                await vm.execute("stop",plan["confirmation"],True)
            submit.assert_not_awaited()
            self.assertFalse(list(self.root.glob("*.json")))

    def receipt(self,action,phase,job_id):
        row = {"plan_id":PLAN,"action":action,"identity":IDENT,"config":CONFIG,
               "submitted_at":datetime.now(timezone.utc).isoformat(),"phase":phase,
               "job_id":job_id,"job_floor":40,"initial_pid":123 if action=="stop" else None}
        vm.save(vm.path_for(PLAN),row,initial=True)
        return row

    async def test_stop_requires_job_and_stopped(self):
        row = self.receipt("stop","SUBMITTED",41)
        raw = {"id":41,"method":"vm.stop","arguments":vm.action_spec("stop")[3],
               "state":"SUCCESS","time_started":row["submitted_at"],
               "time_finished":row["submitted_at"]}
        with self.env(), patch.object(vm,"admin_jobs",new=AsyncMock(return_value=[raw])), \
                patch.object(vm,"binding",new=AsyncMock(return_value=RUNNING)) as binding:
            self.assertEqual((await vm.status(PLAN))["state"],"SUBMITTED")
            binding.return_value = STOPPED
            raw["arguments"] = [2,{"force":False,"force_after_timeout":False}]
            self.assertEqual((await vm.status(PLAN))["native_job_state"],"UNKNOWN")
            raw["arguments"] = vm.action_spec("stop")[3]
            self.assertEqual((await vm.status(PLAN))["state"],"COMPLETE")

    async def test_start_requires_authenticated_guest(self):
        self.receipt("start","ACKNOWLEDGED",None)
        with self.env(), patch.object(vm,"binding",new=AsyncMock(return_value=RUNNING)), \
                patch.object(vm,"guest_ready",new=AsyncMock(side_effect=ValueError("not ready"))) as ready:
            self.assertEqual((await vm.status(PLAN))["state"],"ACKNOWLEDGED")
            ready.side_effect = None
            ready.return_value = True
            result = await vm.status(PLAN)
            self.assertEqual(result["state"],"COMPLETE")
            self.assertTrue(result["authenticated_ha_ready"])


if __name__ == "__main__":
    unittest.main()
