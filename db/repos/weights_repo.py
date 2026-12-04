"""Репозиторий взвешиваний и целей по весу."""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import secrets
import uuid
from typing import Any, Dict, List, Optional, Tuple

import aiosqlite

from db.database import independent_connection
from db.repos.common import (
    DEFAULT_HOUSEHOLD_SETTINGS,
    _RU_ENDINGS,
    _decode_household_settings,
    _haystack_matches_query,
    _household_sharing_state,
    _ru_stem,
    _safe_json_dict,
    _safe_json_list,
    generate_household_invite_code,
    get_household,
    get_or_create_household,
    utc_now_str,
)
from utils.rows import row_to_dict, rows_to_dicts

# Weights tracking
async def add_weight(
    conn: aiosqlite.Connection,
    user_id: int,
    weight: float,
    *,
    body_fat_pct: float | None = None,
    muscle_mass_kg: float | None = None,
    water_pct: float | None = None,
    visceral_fat: float | None = None,
    bmi: float | None = None,
    source: str = "manual",
    note: str = "",
) -> int:
    now = utc_now_str()
    cur = await conn.execute(
        """
        INSERT INTO weights (
            user_id, weight, body_fat_pct, muscle_mass_kg, water_pct,
            visceral_fat, bmi, source, note, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_id,
            float(weight),
            body_fat_pct,
            muscle_mass_kg,
            water_pct,
            visceral_fat,
            bmi,
            str(source or "manual").strip() or "manual",
            str(note or "").strip(),
            now,
        ),
    )
    await conn.commit()
    return int(cur.lastrowid)


async def set_body_profile(conn: aiosqlite.Connection, user_id: int, height: float, goal: str) -> None:
    now = utc_now_str()
    await conn.execute(
        """
        INSERT INTO weights (user_id, weight, created_at)
        VALUES (?, ?, ?)
        """,
        (user_id, -abs(height), now),
    )
    await conn.commit()


async def list_weights(conn: aiosqlite.Connection, user_id: int, limit: int = 10) -> List[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM weights WHERE user_id = ? AND weight > 0 ORDER BY datetime(created_at) DESC, id DESC LIMIT ?",
        (user_id, limit),
    )
    return await cursor.fetchall()


async def get_latest_weight(conn: aiosqlite.Connection, user_id: int) -> Optional[Dict[str, Any]]:
    """Вернуть последнюю положительную запись весов пользователя (строго личную)."""
    cursor = await conn.execute(
        "SELECT * FROM weights WHERE user_id = ? AND weight > 0 ORDER BY datetime(created_at) DESC, id DESC LIMIT 1",
        (user_id,),
    )
    row = await cursor.fetchone()
    return row_to_dict(row) if row else None


async def merge_recent_weight_metrics(
    conn: aiosqlite.Connection,
    user_id: int,
    *,
    body_fat_pct: float | None = None,
    muscle_mass_kg: float | None = None,
    water_pct: float | None = None,
    visceral_fat: float | None = None,
    bmi: float | None = None,
    within_minutes: int = 120,
    now_utc: Optional[datetime.datetime] = None,
) -> Optional[Dict[str, Any]]:
    """Дополнить свежий замер весов показателями со второго скрина (без перезаписи веса)."""
    latest = await get_latest_weight(conn, user_id)
    if not latest:
        return None
    raw_created = str(latest.get("created_at") or "").strip().rstrip("Z")
    try:
        created_dt = datetime.datetime.fromisoformat(raw_created)
        if created_dt.tzinfo is not None:
            created_dt = created_dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    except Exception:
        return None
    ref_now = now_utc or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    if ref_now.tzinfo is not None:
        ref_now = ref_now.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    if abs((ref_now - created_dt).total_seconds()) > max(1, int(within_minutes)) * 60:
        return None

    updates: Dict[str, Any] = {}
    for col, val in (
        ("body_fat_pct", body_fat_pct),
        ("muscle_mass_kg", muscle_mass_kg),
        ("water_pct", water_pct),
        ("visceral_fat", visceral_fat),
        ("bmi", bmi),
    ):
        if val is not None:
            updates[col] = float(val)
    if not updates:
        return None

    set_sql = ", ".join(f"{col} = ?" for col in updates)
    params = [*updates.values(), int(latest["id"]), int(user_id)]
    await conn.execute(
        f"UPDATE weights SET {set_sql} WHERE id = ? AND user_id = ?",
        tuple(params),
    )
    await conn.commit()
    cur = await conn.execute("SELECT * FROM weights WHERE id = ?", (int(latest["id"]),))
    refreshed = await cur.fetchone()
    return row_to_dict(refreshed) if refreshed else None


async def has_karma_event_today(
    conn: aiosqlite.Connection,
    user_id: int,
    local_date: str,
    event_type: str,
) -> bool:
    """Проверить, фиксировалось ли сегодня событие кармы указанного типа."""
    cur = await conn.execute(
        "SELECT 1 FROM karma_events WHERE user_id = ? AND local_date = ? AND event_type = ? LIMIT 1",
        (int(user_id), str(local_date), str(event_type)),
    )
    return (await cur.fetchone()) is not None


async def has_karma_event_recent(
    conn: aiosqlite.Connection,
    user_id: int,
    event_type: str,
    since_date: str,
) -> bool:
    """Проверить, фиксировалось ли событие кармы указанного типа начиная с since_date."""
    cur = await conn.execute(
        "SELECT 1 FROM karma_events WHERE user_id = ? AND local_date >= ? AND event_type = ? LIMIT 1",
        (int(user_id), str(since_date), str(event_type)),
    )
    return (await cur.fetchone()) is not None


async def weight_trend(conn: aiosqlite.Connection, user_id: int, days: int = 30) -> float:
    since = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(days=days)
    cursor = await conn.execute(
        "SELECT weight, created_at FROM weights WHERE user_id = ? AND weight > 0 AND datetime(created_at) >= datetime(?) ORDER BY datetime(created_at) ASC, id ASC",
        (user_id, since.isoformat()),
    )
    rows = await cursor.fetchall()
    if len(rows) < 2:
        return 0.0
    return rows[-1]["weight"] - rows[0]["weight"]


async def body_metrics_trend(
    conn: aiosqlite.Connection, user_id: int, days: int = 30
) -> Dict[str, Any]:
    """Посчитать динамику веса, % жира, мышц и воды за N дней (строго личные замеры)."""
    since = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(days=days)
    cur = await conn.execute(
        """
        SELECT * FROM weights
        WHERE user_id = ? AND weight > 0 AND datetime(created_at) >= datetime(?)
        ORDER BY datetime(created_at) ASC, id ASC
        """,
        (user_id, since.isoformat()),
    )
    period_rows = rows_to_dicts(await cur.fetchall())
    latest = await get_latest_weight(conn, user_id)

    def _delta(field: str) -> Optional[float]:
        vals = [float(r[field]) for r in period_rows if r.get(field) is not None and float(r[field]) > 0]
        if len(vals) < 2:
            return None
        return round(vals[-1] - vals[0], 2)

    return {
        "latest": latest,
        "count": len(period_rows),
        "days": days,
        "weight_delta": _delta("weight"),
        "fat_delta": _delta("body_fat_pct"),
        "muscle_delta": _delta("muscle_mass_kg"),
        "water_delta": _delta("water_pct"),
        "visceral_delta": _delta("visceral_fat"),
    }


async def upsert_regular_task(
    conn: aiosqlite.Connection,
    user_id: int,
    title: str,
    frequency_days: int,
    last_done_date: Optional[str],
    next_due_date: str,
    zone: str = "",
    points: int = 3,
    is_active: int = 1,
) -> None:
    now = utc_now_str()
    cursor = await conn.execute(
        "SELECT id FROM regular_tasks WHERE user_id = ? AND title = ?", (user_id, title)
    )
    row = await cursor.fetchone()
    if row:
        await conn.execute(
            """
            UPDATE regular_tasks
            SET frequency_days = ?, last_done_date = ?, next_due_date = ?, zone = ?, points = ?, is_active = ?, updated_at = ?
            WHERE id = ?
            """,
            (frequency_days, last_done_date, next_due_date, zone, points, is_active, now, row["id"]),
        )
    else:
        await conn.execute(
            """
            INSERT INTO regular_tasks (user_id, title, frequency_days, zone, points, is_active, last_done_date, next_due_date, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, title, frequency_days, zone, points, is_active, last_done_date, next_due_date, now, now),
        )
    await conn.commit()


async def deactivate_regular_task(conn: aiosqlite.Connection, user_id: int, task_id: int) -> None:
    uid = int(user_id)
    hid, shared = await _household_sharing_state(conn, uid, "share_home_tasks")
    now = utc_now_str()
    if shared:
        await conn.execute(
            "UPDATE regular_tasks SET is_active = 0, updated_at = ? WHERE id = ? AND (user_id = ? OR household_id = ?)",
            (now, int(task_id), uid, hid),
        )
    else:
        await conn.execute(
            "UPDATE regular_tasks SET is_active = 0, updated_at = ? WHERE id = ? AND user_id = ?",
            (now, int(task_id), uid),
        )
    await conn.commit()


async def custom_stats(
    conn: aiosqlite.Connection, user_id: int, days: int = 7
) -> List[aiosqlite.Row]:
    cursor = await conn.execute(
        """
        SELECT reminder_date, status, COUNT(*) as cnt
        FROM custom_tasks
        WHERE user_id = ? AND date(reminder_date) >= date('now', ?)
        GROUP BY reminder_date, status
        """,
        (user_id, f"-{days} days"),
    )
    return await cursor.fetchall()


async def routine_stats(
    conn: aiosqlite.Connection, user_id: int, days: int = 7
) -> List[aiosqlite.Row]:
    cursor = await conn.execute(
        """
        SELECT routine_date, status, COUNT(*) as cnt
        FROM user_tasks
        WHERE user_id = ? AND date(routine_date) >= date('now', ?)
        GROUP BY routine_date, status
        """,
        (user_id, f"-{days} days"),
    )
    return await cursor.fetchall()
