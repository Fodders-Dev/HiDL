"""Репозиторий настроек самочувствия, воды, аффирмаций и шагов."""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import secrets
import uuid
from typing import Any, Dict, List, Optional, Sequence, Tuple

import aiosqlite

from db.database import independent_connection
from db.repos.common import (
    DEFAULT_HOUSEHOLD_SETTINGS,
    _RU_ENDINGS,
    _USER_COLS,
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


_WELLNESS_COLS: Tuple[str, ...] = (
    "id",
    "user_id",
    "water_enabled",
    "meal_enabled",
    "focus_mode",
    "water_last_key",
    "meal_last_key",
    "focus_work",
    "focus_rest",
    "water_times",
    "meal_times",
    "tone",
    "meal_profile",
    "expiring_window_days",
    "affirm_mode",
    "affirm_enabled",
    "affirm_categories",
    "affirm_frequency",
    "affirm_hours",
    "meal_notify_enabled",
    "affirm_last_key",
    "created_at",
    "updated_at",
)

_WELLNESS_WITH_USERS_SELECT = ", ".join(
    [f"w.{c} AS w_{c}" for c in _WELLNESS_COLS]
    + [f"u.{c} AS u_{c}" for c in _USER_COLS]
)

# Wellness settings
async def get_wellness(conn: aiosqlite.Connection, user_id: int) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM wellness_settings WHERE user_id = ?", (user_id,)
    )
    row = await cursor.fetchone()
    return dict(row) if row else None


async def upsert_wellness(
    conn: aiosqlite.Connection,
    user_id: int,
    water_enabled: Optional[int] = None,
    meal_enabled: Optional[int] = None,
    focus_mode: Optional[int] = None,
    water_last_key: Optional[str] = None,
    meal_last_key: Optional[str] = None,
    focus_work: Optional[int] = None,
    focus_rest: Optional[int] = None,
    tone: Optional[str] = None,
    water_times: Optional[str] = None,
    meal_times: Optional[str] = None,
    meal_profile: Optional[str] = None,
    expiring_window_days: Optional[int] = None,
    affirm_mode: Optional[str] = None,
    # Новые поля для аффирмаций 2.0
    affirm_enabled: Optional[int] = None,
    affirm_categories: Optional[str] = None,
    affirm_frequency: Optional[str] = None,
    affirm_hours: Optional[str] = None,
    meal_notify_enabled: Optional[int] = None,
    affirm_last_key: Optional[str] = None,
) -> None:
    now = utc_now_str()
    existing = await get_wellness(conn, user_id)
    if existing:
        water = water_enabled if water_enabled is not None else existing["water_enabled"]
        meal = meal_enabled if meal_enabled is not None else existing["meal_enabled"]
        focus = focus_mode if focus_mode is not None else existing["focus_mode"]
        wkey = water_last_key if water_last_key is not None else existing.get("water_last_key", "")
        mkey = meal_last_key if meal_last_key is not None else existing.get("meal_last_key", "")
        work = focus_work if focus_work is not None else existing.get("focus_work", 20)
        rest = focus_rest if focus_rest is not None else existing.get("focus_rest", 10)
        tone_val = tone if tone is not None else existing.get("tone", "neutral")
        wtimes = water_times if water_times is not None else existing.get("water_times", "11:00,16:00")
        mtimes = meal_times if meal_times is not None else existing.get("meal_times", "13:00,19:00")
        mprof = meal_profile if meal_profile is not None else existing.get("meal_profile", "omnivore")
        exp_days = (
            expiring_window_days
            if expiring_window_days is not None
            else existing.get("expiring_window_days", 3)
        )
        affirm_val = affirm_mode if affirm_mode is not None else existing.get("affirm_mode", "off")
        # Новые поля
        affirm_en = affirm_enabled if affirm_enabled is not None else existing.get("affirm_enabled", 0)
        affirm_cats = affirm_categories if affirm_categories is not None else existing.get("affirm_categories", '["motivation","calm"]')
        affirm_freq = affirm_frequency if affirm_frequency is not None else existing.get("affirm_frequency", "daily")
        affirm_hrs = affirm_hours if affirm_hours is not None else existing.get("affirm_hours", "[9]")
        meal_notify = meal_notify_enabled if meal_notify_enabled is not None else existing.get("meal_notify_enabled", 1)
        affirm_lkey = affirm_last_key if affirm_last_key is not None else existing.get("affirm_last_key", "")
        
        await conn.execute(
            """
            UPDATE wellness_settings
            SET water_enabled = ?, meal_enabled = ?, focus_mode = ?, water_last_key = ?, meal_last_key = ?, 
                focus_work = ?, focus_rest = ?, tone = ?, water_times = ?, meal_times = ?, meal_profile = ?, 
                expiring_window_days = ?, affirm_mode = ?, affirm_enabled = ?, affirm_categories = ?,
                affirm_frequency = ?, affirm_hours = ?, meal_notify_enabled = ?, affirm_last_key = ?, updated_at = ?
            WHERE user_id = ?
            """,
            (water, meal, focus, wkey, mkey, work, rest, tone_val, wtimes, mtimes, mprof, 
             exp_days, affirm_val, affirm_en, affirm_cats, affirm_freq, affirm_hrs, meal_notify, affirm_lkey, now, user_id),
        )
    else:
        await conn.execute(
            """
            INSERT INTO wellness_settings (user_id, water_enabled, meal_enabled, focus_mode, water_last_key, meal_last_key, 
                focus_work, focus_rest, tone, water_times, meal_times, meal_profile, expiring_window_days, affirm_mode,
                affirm_enabled, affirm_categories, affirm_frequency, affirm_hours, meal_notify_enabled, affirm_last_key, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                water_enabled or 0,
                meal_enabled or 0,
                focus_mode or 0,
                water_last_key or "",
                meal_last_key or "",
                focus_work if focus_work is not None else 20,
                focus_rest if focus_rest is not None else 10,
                tone or "neutral",
                water_times or "11:00,16:00",
                meal_times or "13:00,19:00",
                meal_profile or "omnivore",
                expiring_window_days if expiring_window_days is not None else 3,
                affirm_mode or "off",
                affirm_enabled or 0,
                affirm_categories or '["motivation","calm"]',
                affirm_frequency or "daily",
                affirm_hours or "[9]",
                meal_notify_enabled if meal_notify_enabled is not None else 1,
                affirm_last_key or "",
                now,
                now,
            ),
        )
    await conn.commit()


# Expenses
async def add_expense(
    conn: aiosqlite.Connection,
    user_id: int,
    amount: float,
    category: str,
    *,
    scope: str = "personal",
) -> int:
    now = utc_now_str()
    clean_scope = "household" if scope == "household" else "personal"
    hid = await get_or_create_household(conn, user_id) if clean_scope == "household" else None
    cursor = await conn.execute(
        "INSERT INTO expenses (user_id, household_id, scope, amount, category, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (user_id, hid, clean_scope, amount, category, "", now),
    )
    await conn.commit()
    return cursor.lastrowid


async def household_monthly_expenses_summary(
    conn: aiosqlite.Connection,
    household_id: int,
    *,
    year_month: Optional[str] = None,
) -> Dict[str, Any]:
    """Сводка общих трат дома за месяц по участникам и категориям."""
    ym = year_month or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).strftime("%Y-%m")
    rows = rows_to_dicts(
        await conn.execute_fetchall(
            """
            SELECT e.user_id, COALESCE(u.name, 'Участник') AS member_name, e.amount, e.category
            FROM expenses e
            LEFT JOIN users u ON u.id = e.user_id
            WHERE e.household_id = ? AND e.scope = 'household' AND strftime('%Y-%m', e.created_at) = ?
            ORDER BY e.id DESC
            """,
            (int(household_id), ym),
        )
    )
    total = 0.0
    by_member_map: Dict[int, Dict[str, Any]] = {}
    by_cat: Dict[str, float] = {}
    for r in rows:
        amt = float(r.get("amount") or 0.0)
        uid = int(r["user_id"])
        name = str(r.get("member_name") or "Участник")
        cat = str(r.get("category") or "другое")
        total += amt
        if uid not in by_member_map:
            by_member_map[uid] = {"user_id": uid, "name": name, "total": 0.0}
        by_member_map[uid]["total"] = round(by_member_map[uid]["total"] + amt, 2)
        by_cat[cat] = round(by_cat.get(cat, 0.0) + amt, 2)
    by_member = sorted(by_member_map.values(), key=lambda x: -x["total"])
    return {
        "month": ym,
        "total": round(total, 2),
        "by_member": by_member,
        "by_category": by_cat,
    }


async def delete_expense(conn: aiosqlite.Connection, user_id: int, expense_id: int) -> None:
    """Удалить запись траты пользователя по ID."""
    await conn.execute(
        "DELETE FROM expenses WHERE id = ? AND user_id = ?",
        (expense_id, user_id),
    )
    await conn.commit()


async def update_expense_category(
    conn: aiosqlite.Connection, user_id: int, expense_id: int, category: str
) -> None:
    """Обновить категорию/название траты."""
    clean = str(category or "").strip()
    if not clean:
        return
    await conn.execute(
        "UPDATE expenses SET category = ? WHERE id = ? AND user_id = ?",
        (clean, int(expense_id), int(user_id)),
    )
    await conn.commit()


async def expenses_last_days(
    conn: aiosqlite.Connection, user_id: int, days: int = 7
) -> List[aiosqlite.Row]:
    cursor = await conn.execute(
        """
        SELECT * FROM expenses
        WHERE user_id = ? AND datetime(created_at) >= datetime('now', ?)
        ORDER BY created_at DESC
        """,
        (user_id, f"-{days} days"),
    )
    return await cursor.fetchall()


async def monthly_expense_sum(conn: aiosqlite.Connection, user_id: int) -> float:
    cursor = await conn.execute(
        """
        SELECT COALESCE(SUM(amount),0) as total
        FROM expenses
        WHERE user_id = ? AND strftime('%Y-%m', created_at) = strftime('%Y-%m', 'now')
        """,
        (user_id,),
    )
    row = await cursor.fetchone()
    return row["total"] if row else 0.0


async def category_expense_sum(
    conn: aiosqlite.Connection, user_id: int, category: str, days: int = 30
) -> float:
    cursor = await conn.execute(
        """
        SELECT COALESCE(SUM(amount),0) as total
        FROM expenses
        WHERE user_id = ? AND category = ? AND datetime(created_at) >= datetime('now', ?)
        """,
        (user_id, category, f"-{days} days"),
    )
    row = await cursor.fetchone()
    return row["total"] if row else 0.0


async def list_wellness_users(
    conn: aiosqlite.Connection,
    *,
    require_water_or_meal: bool = False,
    require_affirm: bool = False,
) -> List[Dict[str, Any]]:
    """Вернуть настройки самочувствия вместе с данными пользователей (без N+1)."""
    conditions: List[str] = []
    if require_water_or_meal:
        conditions.append("(COALESCE(w.water_enabled, 0) = 1 OR COALESCE(w.meal_enabled, 0) = 1)")
    if require_affirm:
        conditions.append("COALESCE(w.affirm_enabled, 0) = 1")
    where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    rows = await conn.execute_fetchall(
        f"""
        SELECT {_WELLNESS_WITH_USERS_SELECT}
        FROM wellness_settings w
        JOIN users u ON u.id = w.user_id
        {where_sql}
        ORDER BY u.id ASC
        """
    )
    result: List[Dict[str, Any]] = []
    for row in rows:
        d = dict(row)
        w_dict = {c: d.get(f"w_{c}") for c in _WELLNESS_COLS}
        u_dict = {c: d.get(f"u_{c}") for c in _USER_COLS}
        result.append({"wellness": w_dict, "user": u_dict})
    return result


async def list_wellness_map(
    conn: aiosqlite.Connection,
    user_ids: Optional[Sequence[int]] = None,
) -> Dict[int, Dict[str, Any]]:
    """Вернуть карту user_id -> dict(wellness_settings)."""
    if user_ids is None:
        rows = await conn.execute_fetchall("SELECT * FROM wellness_settings")
        return {int(r["user_id"]): dict(r) for r in rows}
    ids = list(dict.fromkeys(int(uid) for uid in user_ids if uid is not None))
    if not ids:
        return {}
    result: Dict[int, Dict[str, Any]] = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i : i + 500]
        placeholders = ",".join("?" for _ in chunk)
        rows = await conn.execute_fetchall(
            f"SELECT * FROM wellness_settings WHERE user_id IN ({placeholders})",
            chunk,
        )
        for r in rows:
            result[int(r["user_id"])] = dict(r)
    return result


async def list_category_expense_sums_map(
    conn: aiosqlite.Connection, user_id: int, *, days: int = 30
) -> Dict[str, float]:
    """Вернуть карту личных трат пользователя по категориям (lower-case) за N дней."""
    rows = await conn.execute_fetchall(
        """
        SELECT category, COALESCE(SUM(amount), 0) AS total
        FROM expenses
        WHERE user_id = ? AND datetime(created_at) >= datetime('now', ?)
        GROUP BY category
        """,
        (int(user_id), f"-{int(days)} days"),
    )
    totals: Dict[str, float] = {}
    for r in rows:
        key = str(r["category"] or "").strip().lower()
        if key:
            totals[key] = totals.get(key, 0.0) + float(r["total"] or 0.0)
    return totals
