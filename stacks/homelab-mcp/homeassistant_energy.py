"""Read narrowly scoped closed-month Home Assistant recorder energy totals."""
import asyncio
from datetime import datetime, timezone
import json
import math
import ssl
from zoneinfo import ZoneInfo

from homeassistant_read import allowed_sensors, configuration

PACIFIC = ZoneInfo("America/Los_Angeles")
KINDS = ("production", "consumption")


def month_bounds(months_ago, now):
    if type(months_ago) is not int or not 1 <= months_ago <= 12:
        raise ValueError("Choose a completed calendar month 1 to 12 months ago.")
    local = now.astimezone(PACIFIC)
    index = local.year * 12 + local.month - 1 - months_ago
    year, month = divmod(index, 12)
    next_year, next_month = divmod(index + 1, 12)
    return datetime(year, month + 1, 1, tzinfo=PACIFIC), datetime(next_year, next_month + 1, 1, tzinfo=PACIFIC)


def energy_ids():
    allowed = allowed_sensors()
    ids = {}
    for kind in KINDS:
        candidates = sorted(s for s in allowed if s.startswith("sensor.envoy_")
                            and s.endswith("_lifetime_energy_" + kind))
        if len(candidates) != 1:
            raise RuntimeError("Exactly one allowed Enphase lifetime meter per energy type is required.")
        ids[kind] = candidates[0]
    return ids


def recorder_command(start, end, ids):
    return {"id": 1, "type": "recorder/statistics_during_period",
            "start_time": start.isoformat(), "end_time": end.isoformat(),
            "statistic_ids": list(ids.values()), "period": "hour",
            "types": ["change"], "units": {"energy": "kWh"}}


async def fetch_month(start, end, ids):
    from websockets.asyncio.client import connect

    class NoRedirectConnect(connect):
        def process_redirect(self, exc):
            return exc

    async def read(ws):
        value = json.loads(await ws.recv())
        if not isinstance(value, dict):
            raise ValueError
        return value

    origin, token = configuration()
    try:
        async with asyncio.timeout(20):
            async with NoRedirectConnect("wss://" + origin[len("https://"):] + "/api/websocket",
                                         proxy=None, open_timeout=8, close_timeout=2,
                                         ssl=ssl.create_default_context(), max_size=1024 * 1024,
                                         max_queue=4) as ws:
                if (await read(ws)).get("type") != "auth_required":
                    raise ValueError
                await ws.send(json.dumps({"type": "auth", "access_token": token}))
                if (await read(ws)).get("type") != "auth_ok":
                    raise ValueError
                await ws.send(json.dumps(recorder_command(start, end, ids)))
                result = await read(ws)
                if (result.get("type") != "result" or result.get("id") != 1
                        or result.get("success") is not True or not isinstance(result.get("result"), dict)):
                    raise ValueError
                return result["result"]
    except Exception:
        raise RuntimeError("Home Assistant recorder read failed; check current token access and HTTPS connectivity.") from None


def totals(rows, start, end):
    lower, upper = int(start.timestamp()), int(end.timestamp())
    expect = set(range(lower, upper, 3600))
    good = {}
    duplicates = set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        stamp, change = row.get("start"), row.get("change")
        if type(stamp) not in (int, float) or not math.isfinite(stamp):
            continue
        # Recorder returns Unix milliseconds; discard any out-of-period samples.
        if stamp % 1000 or stamp // 1000 not in expect:
            continue
        second = int(stamp // 1000)
        if second in good:
            duplicates.add(second)
        if type(change) in (int, float) and math.isfinite(change) and 0 <= change <= 10000:
            good[second] = change
    for second in duplicates:
        good.pop(second, None)
    return {"kwh": round(math.fsum(good.values()), 3) if len(good) == len(expect) else None,
            "hours_available": len(good), "hours_expected": len(expect)}


def register(mcp, get=fetch_month, now=lambda: datetime.now(timezone.utc)):
    @mcp.tool
    async def homeassistant_energy_month(months_ago: int = 1) -> dict:
        """Read a completed Pacific calendar month of allowlisted Enphase solar/use totals in kWh.

        No arbitrary entity, dates, raw time series, billing or import/export data.
        Missing/incomplete meter statistics produce a null total, not zero.
        """
        start, end = month_bounds(months_ago, now())
        ids = energy_ids()
        raw = await get(start, end, ids)
        if not isinstance(raw, dict):
            raise RuntimeError("Unexpected Home Assistant recorder response.")
        return {"month": start.strftime("%Y-%m"), "timezone": PACIFIC.key,
                "start": start.isoformat(), "end_exclusive": end.isoformat(),
                **{kind: totals(raw.get(ids[kind]), start, end) for kind in KINDS}}
