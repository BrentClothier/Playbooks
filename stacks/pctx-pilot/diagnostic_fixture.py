"""Synthetic backend only; never reads production settings or contacts a NAS."""
import os
import uvicorn
from diagnostics import build_app, BACKUP_PROFILES

class Fixture:
    async def query(self, kind, profile=None, suffix=None):
        if kind == "backup_root_pair":
            _, _, source, replica, _ = BACKUP_PROFILES[profile]
            return [{"id": ds + "@" + suffix, "properties": {
                     "guid": {"rawvalue": "12345"}, "creation": {"rawvalue": "1735791300"}},
                     "private": "DO_NOT_RETURN_FIXTURE"} for ds in (source, replica)]
        rows = {
            "pools": [{"name": "fixture-pool", "status": "ONLINE",
                       "healthy": True, "warning": False, "size": 100000, "allocated": 25000, "free": 75000,
                       "fragmentation": "24",
                       "topology": {"data": [{"type": "MIRROR", "status": "ONLINE", "children": [
                           {"type": "DISK", "status": "ONLINE", "children": [],
                            "read_errors": 0, "write_errors": 0, "checksum_errors": 0,
                            "path": "DO_NOT_RETURN_FIXTURE"},
                           {"type": "DISK", "status": "DEGRADED", "children": [],
                            "read_errors": 1, "serial": "DO_NOT_RETURN_FIXTURE"}]}],
                           "cache": [], "log": [], "spare": [], "special": [], "dedup": [],
                           "secret": "DO_NOT_RETURN_FIXTURE"},
                       "scan": {"function": "SCRUB", "state": "FINISHED", "errors": 0,
                                "end_time": "2026-01-02T03:04:05+00:00",
                                "private": "DO_NOT_RETURN_FIXTURE"}}],
            "apps": [{"name": "fixture-app", "state": "RUNNING",
                      "upgrade_available": True, "image_updates_available": False,
                      "custom_app": False, "action_required": False,
                      "version": "1.0.0", "human_version": "2.3.4_1.0.0",
                      "latest_version": "1.0.1", "latest_app_version": "2.3.4",
                      "version_details": {"changelog": "DO_NOT_RETURN_FIXTURE"},
                      "config": {"password": "DO_NOT_RETURN_FIXTURE"}}],
            "alerts": [{"klass": "FixtureAlert", "level": "WARNING",
                        "dismissed": False, "args": "DO_NOT_RETURN_FIXTURE"}],
            "snapshot_tasks": [{"id": 7, "enabled": True, "recursive": True,
                                "state": {"state": "FINISHED", "last_snapshot":
                                          "DO_NOT_RETURN_FIXTURE@auto-2025-01-02_04-15",
                                          "error": "DO_NOT_RETURN_FIXTURE"}}],
            "replication_tasks": [{"id": 3, "enabled": True, "recursive": True,
                                   "state": {"state": "FINISHED", "last_snapshot":
                                             "DO_NOT_RETURN_FIXTURE@auto-2025-01-02_04-15"},
                                   "job": {"id": 42, "state": "SUCCESS",
                                           "progress": {"percent": 100, "description": "DO_NOT_RETURN_FIXTURE"}},
                                   "credentials": "DO_NOT_RETURN_FIXTURE"}],
        }
        # Synthetic fixed profile inventory; first row retains previous test marker.
        if kind in ("snapshot_tasks", "replication_tasks"):
            result = []
            for name, (sid, rid, src, dst, recursive) in BACKUP_PROFILES.items():
                state = {"state": "FINISHED", "last_snapshot": src + "@auto-2025-01-02_04-15",
                         "error": "DO_NOT_RETURN_FIXTURE"}
                if kind == "snapshot_tasks":
                    result.append({"id": sid, "enabled": True, "recursive": recursive,
                                   "dataset": src, "state": state})
                else:
                    result.append({"id": rid, "enabled": True, "recursive": recursive,
                        "source_datasets": [src], "target_dataset": dst, "direction": "PUSH",
                        "transport": "LOCAL", "auto": True, "periodic_snapshot_tasks": [{"id": sid}],
                        "state": state, "job": {"id": 42, "state": "SUCCESS",
                        "progress": {"percent": 100}}, "credentials": "DO_NOT_RETURN_FIXTURE"})
            return result
        return rows[kind]

if __name__ == "__main__":
    uvicorn.run(build_app(Fixture(), os.environ["DIAGNOSTICS_BEARER_TOKEN"]),
                host=os.getenv("CI_FIXTURE_BIND", "127.0.0.1"), port=18000, access_log=False)
