"""Synthetic backend only; never reads production settings or contacts a NAS."""
import os
import uvicorn
from diagnostics import build_app

class Fixture:
    async def query(self, kind):
        rows = {
            "pools": [{"name": "fixture-pool", "status": "ONLINE",
                       "healthy": True, "size": 100000, "free": 75000,
                       "topology": {"secret": "DO_NOT_RETURN_FIXTURE"}}],
            "apps": [{"name": "fixture-app", "state": "RUNNING",
                      "upgrade_available": True,
                      "config": {"password": "DO_NOT_RETURN_FIXTURE"}}],
            "alerts": [{"klass": "FixtureAlert", "level": "WARNING",
                        "dismissed": False, "args": "DO_NOT_RETURN_FIXTURE"}],
            "snapshot_tasks": [{"id": 7, "enabled": True, "recursive": True,
                                "state": {"state": "FINISHED", "last_snapshot":
                                          "DO_NOT_RETURN_FIXTURE@auto-2026-12-29_04-15",
                                          "error": "DO_NOT_RETURN_FIXTURE"}}],
            "replication_tasks": [{"id": 3, "enabled": True, "recursive": True,
                                   "state": {"state": "FINISHED", "last_snapshot":
                                             "DO_NOT_RETURN_FIXTURE@auto-2026-12-29_04-15"},
                                   "job": {"id": 47150, "state": "SUCCESS",
                                           "progress": {"percent": 100, "description": "DO_NOT_RETURN_FIXTURE"}},
                                   "credentials": "DO_NOT_RETURN_FIXTURE"}],
        }
        return rows[kind]

if __name__ == "__main__":
    uvicorn.run(build_app(Fixture(), os.environ["DIAGNOSTICS_BEARER_TOKEN"]),
                host=os.getenv("CI_FIXTURE_BIND", "127.0.0.1"), port=18000, access_log=False)
