"""Fixed read-only HAOS VM evidence, not lifecycle authorization."""
import re
from datetime import datetime, timezone

import truenas_read as tn
from truenas_nvme import replicated_snapshot

VM_ID = 1
TARGET = "Backup/HAOS-VM"
SNAP_TASK = 8
REPL_TASK = 4
SCHEMA = "ha-vm-%Y-%m-%d_%H-%M"


def one(rows, key, value):
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get(key) != value:
        raise RuntimeError("Expected exact HA VM inventory row.")
    return rows[0]


async def vm():
    row = one(await tn._read("vm.query", [[["id", "=", VM_ID]], {"limit": 2}]), "id", VM_ID)
    if row.get("name") != "homeassistant":
        raise RuntimeError("HA VM identity mismatch.")
    devices = row.get("devices")
    if not isinstance(devices, list) or not 1 <= len(devices) <= 16:
        raise RuntimeError("HA VM device inventory incomplete.")
    attrs = []
    for device in devices:
        if not isinstance(device, dict) or not isinstance(device.get("attributes"), dict):
            raise RuntimeError("HA VM device metadata incomplete.")
        attrs.append(device["attributes"])
    disks = [d for d in attrs if d.get("dtype") == "DISK"]
    if len(disks) != 1:
        raise RuntimeError("Expected one HA VM disk.")
    path = disks[0].get("path")
    if not isinstance(path, str) or not re.fullmatch(r"/dev/zvol/USB_Storage_Space/homeassistant-[a-z0-9]{1,32}", path):
        raise RuntimeError("Unexpected HA VM disk mapping.")
    return row, attrs, path.removeprefix("/dev/zvol/")


def boolean(value):
    return value if type(value) is bool else None


def integer(value):
    return value if type(value) is int and 0 <= value <= 2**64 else None


def choice(value, choices):
    return value if isinstance(value, str) and value in choices else None


async def volume(name):
    row = one(await tn._read("pool.dataset.query", [[["id", "=", name]],
              {"limit": 2, "extra": {"flat": True, "retrieve_user_props": False}}]), "id", name)
    if row.get("type") != "VOLUME" or row.get("locked") is True:
        raise RuntimeError("Expected accessible HA zvol.")
    return row


def property_value(row, key):
    prop = row.get(key)
    return prop.get("rawvalue") if isinstance(prop, dict) else None


async def inventory():
    row, attrs, source = await vm()
    disk = await volume(source)
    status = await tn._read("vm.status", [VM_ID])
    if not isinstance(status, dict):
        raise RuntimeError("Unexpected VM status.")
    size = property_value(disk, "volsize")
    size = int(size) if isinstance(size, str) and re.fullmatch(r"[0-9]{1,20}", size) else integer(size)
    displays = [a for a in attrs if a.get("dtype") == "DISPLAY"]
    usb = [a for a in attrs if a.get("dtype") == "USB"]
    return {
        "vm_id": VM_ID, "name": "homeassistant",
        "uuid_reported": bool(isinstance(row.get("uuid"), str) and re.fullmatch(
            r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", row["uuid"])),
        "state": choice(status.get("state"), ("RUNNING", "STOPPED", "SUSPENDED")),
        "vcpus": integer(row.get("vcpus")), "cores": integer(row.get("cores")),
        "threads": integer(row.get("threads")), "memory_mib": integer(row.get("memory")),
        "autostart": boolean(row.get("autostart")),
        "shutdown_timeout": integer(row.get("shutdown_timeout")),
        "suspend_on_snapshot": boolean(row.get("suspend_on_snapshot")),
        "bootloader": choice(row.get("bootloader"), ("UEFI", "UEFI_CSM", "BIOS")),
        "secure_boot": boolean(row.get("enable_secure_boot")),
        "cpu_mode": choice(row.get("cpu_mode"), ("HOST-PASSTHROUGH", "HOST-MODEL", "CUSTOM")),
        "disk_mapping_verified": True, "disk_bytes": size,
        "nic_count": sum(a.get("dtype") == "NIC" for a in attrs),
        "usb_count": len(usb), "display_count": len(displays),
        "display_loopback_only": all(a.get("bind") in ("127.0.0.1", "::1") for a in displays) if displays else None,
        "coverage": "Fixed VM ID/name and expected disk mapping; no raw UUID, paths, credentials or radio selectors. Configuration and runtime reads are non-atomic; not a lifecycle or restore gate."
    }


def policy(s, r, source):
    schedule = s.get("schedule")
    links = r.get("periodic_snapshot_tasks")
    return (
        s.get("dataset") == source and s.get("enabled") is True
        and s.get("recursive") is False and s.get("exclude") == []
        and s.get("lifetime_value") == 14 and s.get("lifetime_unit") == "DAY"
        and s.get("naming_schema") == SCHEMA and s.get("allow_empty") is True
        and isinstance(schedule, dict)
        and all(schedule.get(k) == v for k, v in {
            "hour": "3", "minute": "30", "dom": "*", "month": "*",
            "dow": "*", "begin": "00:00", "end": "23:59"}.items())
        and r.get("source_datasets") == [source] and r.get("target_dataset") == TARGET
        and r.get("enabled") is True and r.get("recursive") is False and r.get("exclude") == []
        and r.get("transport") == "LOCAL" and r.get("direction") == "PUSH"
        and r.get("auto") is True and r.get("readonly") == "SET"
        and r.get("allow_from_scratch") is False and r.get("hold_pending_snapshots") is True
        and r.get("retention_policy") == "CUSTOM" and r.get("lifetime_value") == 30
        and r.get("lifetime_unit") == "DAY"
        and isinstance(links, list) and len(links) == 1
        and isinstance(links[0], dict) and links[0].get("id") == SNAP_TASK
    )


async def backup_audit():
    _, _, source = await vm()
    await volume(source)
    s = one(await tn._read("pool.snapshottask.query", [[["id", "=", SNAP_TASK]], {"limit": 2}]), "id", SNAP_TASK)
    r = one(await tn._read("replication.query", [[["id", "=", REPL_TASK]], {"limit": 2}]), "id", REPL_TASK)
    verified = policy(s, r, source)
    state = r.get("state") if isinstance(r.get("state"), dict) else {}
    snapshot_state = s.get("state") if isinstance(s.get("state"), dict) else {}
    job = r.get("job") if isinstance(r.get("job"), dict) else {}
    last = state.get("last_snapshot")
    name = last[len(source)+1:] if isinstance(last, str) and last.startswith(source + "@") else ""
    valid = bool(re.fullmatch(r"ha-vm-[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}", name))
    finished = (state.get("state") == "FINISHED" and snapshot_state.get("state") == "FINISHED"
                and snapshot_state.get("last_snapshot") == last
                and job.get("state") == "SUCCESS")
    readonly = None
    pair = None
    if verified and valid and finished:
        target = await volume(TARGET)
        raw = property_value(target, "readonly")
        readonly = raw == "on" if raw in ("on", "off") else None
        pair = await replicated_snapshot(source, TARGET, name)
    return {
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "policy_verified": verified, "snapshot_task": SNAP_TASK, "replication_task": REPL_TASK,
        "replication_job_id": integer(job.get("id")), "reported_success": finished,
        "snapshot": name if valid else None, "replica_readonly": readonly,
        "fresh_matching_snapshot": pair,
        "recovery_baseline_verified": verified and finished and readonly is True and pair is True,
        "coverage": "Exact recent snapshot GUID and creation match (36h), fixed task policy, and replica property only. Non-atomic metadata; not guest-consistency, full VM configuration backup, restore, retention history or write authorization."
    }


def register(mcp):
    @mcp.tool
    async def truenas_ha_vm_inventory():
        """Read fixed HA VM configuration and disk identity without private identifiers."""
        return await inventory()

    @mcp.tool
    async def truenas_ha_vm_backup_audit():
        """Read fixed HA VM backup policy and recent replicated snapshot identity."""
        return await backup_audit()
