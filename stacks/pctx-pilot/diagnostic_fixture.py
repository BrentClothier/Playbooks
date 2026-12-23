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
        }
        return rows[kind]

if __name__ == "__main__":
    uvicorn.run(build_app(Fixture(), os.environ["DIAGNOSTICS_BEARER_TOKEN"]),
                host=os.getenv("CI_FIXTURE_BIND", "127.0.0.1"), port=18000, access_log=False)
