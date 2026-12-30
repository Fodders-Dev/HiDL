"""Read-only SQL-запросы для аналитики удержания и использования модулей HiDL."""

from __future__ import annotations

from typing import Any, Dict, List

import aiosqlite


async def list_activity_dates_for_retention(
    conn: aiosqlite.Connection,
) -> Dict[int, set[str]]:
    """Собрать множество дат YYYY-MM-DD активности по каждому user_id."""
    activity: Dict[int, set[str]] = {}
    queries = (
        "SELECT user_id, substr(updated_at, 1, 10) AS d FROM day_plan_items WHERE done = 1",
        "SELECT user_id, substr(created_at, 1, 10) AS d FROM day_plan_items",
        "SELECT user_id, plan_date AS d FROM agent_day_blocks WHERE status IN ('in_progress', 'done')",
        "SELECT user_id, entry_date AS d FROM journal_entries WHERE is_deleted = 0",
        "SELECT user_id, local_date AS d FROM meal_logs",
        "SELECT user_id, local_date AS d FROM pulse_checkins WHERE status = 'done'",
        "SELECT user_id, substr(updated_at, 1, 10) AS d FROM pantry_items",
    )
    for sql in queries:
        try:
            cur = await conn.execute(sql)
            rows = await cur.fetchall()
        except Exception:
            continue
        for row in rows:
            uid = int(row["user_id"])
            d_str = str(row["d"] or "").strip()[:10]
            if len(d_str) == 10 and d_str[4] == "-" and d_str[7] == "-":
                activity.setdefault(uid, set()).add(d_str)
    return activity


async def list_users_for_analytics(conn: aiosqlite.Connection) -> List[Dict[str, Any]]:
    """Вернуть всех пользователей в порядке id для read-only отчёта удержания."""
    cur = await conn.execute("SELECT * FROM users ORDER BY id")
    return [dict(r) for r in await cur.fetchall()]


async def list_agent_schedule_styles(conn: aiosqlite.Connection) -> Dict[int, str]:
    """Вернуть отображение user_id -> schedule_style из agent_profiles."""
    cur = await conn.execute("SELECT user_id, schedule_style FROM agent_profiles")
    return {
        int(r["user_id"]): str(r["schedule_style"] or "timeline")
        for r in await cur.fetchall()
    }


async def get_retention_volume_counts(
    conn: aiosqlite.Connection,
    d7_start: str,
) -> Dict[str, int]:
    """Собрать агрегаты объёма действий за последние 7 дней (read-only)."""
    vol_queries = {
        "journal_7d": (
            "SELECT COUNT(*) FROM journal_entries WHERE is_deleted = 0 AND entry_date >= ?",
            (d7_start,),
        ),
        "tasks_done_7d": (
            "SELECT COUNT(*) FROM day_plan_items WHERE done = 1 AND substr(updated_at, 1, 10) >= ?",
            (d7_start,),
        ),
        "blocks_done_7d": (
            "SELECT COUNT(*) FROM agent_day_blocks WHERE status = 'done' AND plan_date >= ?",
            (d7_start,),
        ),
        "meals_7d": (
            "SELECT COUNT(*) FROM meal_logs WHERE local_date >= ?",
            (d7_start,),
        ),
        "pantry_updated_7d": (
            "SELECT COUNT(*) FROM pantry_items WHERE substr(updated_at, 1, 10) >= ?",
            (d7_start,),
        ),
        "vault_wardrobe_7d": (
            "SELECT (SELECT COUNT(*) FROM life_vault_items WHERE substr(created_at, 1, 10) >= ?) + "
            "(SELECT COUNT(*) FROM wardrobe_items WHERE substr(created_at, 1, 10) >= ?)",
            (d7_start, d7_start),
        ),
    }
    volume: Dict[str, int] = {}
    for key, (sql, params) in vol_queries.items():
        try:
            row = await (await conn.execute(sql, params)).fetchone()
            volume[key] = int(row[0] or 0) if row else 0
        except Exception:
            volume[key] = 0
    return volume
