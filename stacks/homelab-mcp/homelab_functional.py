"""Fixed authenticated functional read probes, no jobs or content returned."""
from datetime import datetime, timezone

import httpx

TERMINAL = frozenset(("success", "error", "stopped", "cancelled", "canceled", "failed"))


def task_summary(rows):
    if not isinstance(rows, list) or len(rows) > 200 or any(
            not isinstance(r, dict) or type(r.get("id")) is not int or r["id"] <= 0
            or not isinstance(r.get("status"), str) for r in rows):
        raise ValueError("Unexpected task history.")
    if len({r["id"] for r in rows}) != len(rows):
        raise ValueError("Duplicate task IDs.")
    latest = max(rows, key=lambda r: r["id"]) if rows else None
    return {"reported_task_count": len(rows),
            "nonterminal_or_unknown_count": sum(r["status"].lower() not in TERMINAL for r in rows),
            "latest_task_id": latest["id"] if latest else None,
            "latest_task_status": (latest["status"] if latest and latest["status"].lower() in TERMINAL
                                   else "NONTERMINAL_OR_UNKNOWN" if latest else None),
            "complete_idle_verified": False}


async def readiness(app, installed, semaphore_get, romm_get):
    if app not in ("semaphore", "romm"):
        raise ValueError("Expected semaphore or romm.")
    result = {"app": app, "observed_at": datetime.now(timezone.utc).isoformat(),
              "runtime_running": None, "authenticated_read_passed": None,
              "task_summary": None, "application_end_to_end_tested": False}
    try:
        result["runtime_running"] = (await installed(app)).get("state") == "RUNNING"
    except (ValueError, RuntimeError, OSError):
        pass
    try:
        if app == "semaphore":
            projects = await semaphore_get("/projects")
            if (not isinstance(projects, list) or len(projects) > 200
                    or not any(isinstance(p, dict) and p.get("id") == 1 for p in projects)):
                raise ValueError("Expected visible HomeLab project.")
            templates = await semaphore_get("/project/1/templates")
            if (not isinstance(templates, list) or not templates or len(templates) > 200
                    or any(not isinstance(t, dict) or type(t.get("id")) is not int
                           for t in templates)):
                raise ValueError("Unexpected template inventory.")
            tasks = await semaphore_get("/project/1/tasks/last")
            result["task_summary"] = task_summary(tasks)
            result["visible_project_count"] = len(projects)
            result["homelab_template_count"] = len(templates)
        else:
            platforms = await romm_get("platforms")
            if not isinstance(platforms, list) or len(platforms) > 2000:
                raise ValueError("Unexpected RomM catalog.")
            ids = [p["id"] for p in platforms if isinstance(p, dict)
                   and type(p.get("id")) is int and p["id"] > 0]
            if not ids:
                raise ValueError("No valid visible platform.")
            page = await romm_get("roms", {"platform_ids": [min(ids)], "limit": 1, "offset": 0,
                                  "with_files": "false", "with_provider_metadata": "false",
                                  "with_rom_id_index": "false", "with_char_index": "false",
                                  "with_total": "true", "order_by": "name", "order_dir": "asc"})
            if (not isinstance(page, dict) or not isinstance(page.get("items"), list)
                    or len(page["items"]) > 1 or type(page.get("total")) is not int
                    or page["total"] < 0):
                raise ValueError("Unexpected RomM catalog page.")
            result["platform_count"] = len(ids)
            result["sample_catalog_query_passed"] = True
        result["authenticated_read_passed"] = True
    except (ValueError, RuntimeError, OSError, TimeoutError, httpx.HTTPError):
        result["authenticated_read_passed"] = False
    result["coverage"] = ("Authenticated fixed API reads and separate TrueNAS runtime state. "
                          "No login, task execution, complete idle guarantee, playback, save sync or recovery test.")
    return result
