"""Fixed public-records job; no command, source, URL or date overrides."""
import json
import sys

from .db import connect
from .legistar import sync_legistar

LOCK = 481739027192
DAYS = 730


def run():
    # Hold a dedicated session lock during the separate collector connection.
    with connect() as guard:
        with guard.cursor() as cur:
            cur.execute("SELECT current_user, current_database(), pg_try_advisory_lock(%s)", (LOCK,))
            role, database, locked = cur.fetchone()
        if role != "humboldt_ingest" or database != "humboldt" or not locked:
            return {"outcome": "blocked"}
        guard.commit()
        result = sync_legistar(days_back=DAYS)
        # The collector commits its audit result before returning.
        if set(result) != {"meetings_seen", "meetings_written"} or any(
            type(v) is not int or v < 0 for v in result.values()
        ):
            return {"outcome": "unverified"}
        if result["meetings_seen"] == 0 or result["meetings_seen"] != result["meetings_written"]:
            return {"outcome": "unverified", **result}
        return {"outcome": "completed", **result}


def main():
    if len(sys.argv) != 1:
        print('{"outcome":"blocked"}')
        return 1
    try:
        result = run()
    except Exception:
        # Details are retained by the collector's audit table when available.
        # Never emit connection strings, URLs with credentials or traceback.
        result = {"outcome": "unverified"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["outcome"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
