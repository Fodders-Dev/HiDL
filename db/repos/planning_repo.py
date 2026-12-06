"""Репозиторий напоминаний, бюджета/счетов, очков, фокуса, покупок и расписания."""

from __future__ import annotations

import datetime
import re
from typing import Any, Dict, List, Optional, Tuple

import aiosqlite

from db.repos.common import (
    _USER_COLS,
    _haystack_matches_query,
    _household_sharing_state,
    _normalize_task_tokens,
    _ru_stem,
    get_household,
    get_or_create_household,
    utc_now_str,
)
from db.repos.pantry_repo import (
    _pantry_canonical_merge_group,
    _pantry_from_base,
    _pantry_token_signature,
    _pantry_unit_base,
)
from db.repos.users_repo import _resolve_actor_name
from utils.rows import row_to_dict


_CUSTOM_REMINDER_COLS: Tuple[str, ...] = (
    "id",
    "user_id",
    "title",
    "reminder_time",
    "frequency_days",
    "target_weekday",
    "last_sent_date",
    "is_active",
    "created_at",
    "updated_at",
)

_REMINDERS_WITH_USERS_SELECT = ", ".join(
    [f"r.{c} AS r_{c}" for c in _CUSTOM_REMINDER_COLS]
    + [f"u.{c} AS u_{c}" for c in _USER_COLS]
)


# Custom reminders
async def create_custom_reminder(
    conn: aiosqlite.Connection,
    user_id: int,
    title: str,
    reminder_time: str,
    frequency_days: int = 1,
    target_weekday: Optional[int] = None,
) -> int:
    now = utc_now_str()
    cursor = await conn.execute(
        """
        INSERT INTO custom_reminders (user_id, title, reminder_time, frequency_days, target_weekday, last_sent_date, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, NULL, ?, ?)
        """,
        (user_id, title, reminder_time, frequency_days, target_weekday, now, now),
    )
    await conn.commit()
    return cursor.lastrowid


async def list_custom_reminders(conn: aiosqlite.Connection, user_id: int) -> List[aiosqlite.Row]:
    cursor = await conn.execute(
        """
        SELECT * FROM custom_reminders
        WHERE user_id = ? AND (is_active IS NULL OR is_active = 1)
        ORDER BY id DESC
        """,
        (user_id,),
    )
    return await cursor.fetchall()


async def list_active_custom_reminders_with_users(
    conn: aiosqlite.Connection,
) -> List[Dict[str, Any]]:
    """Вернуть все активные пользовательские напоминания вместе с данными пользователя."""
    rows = await conn.execute_fetchall(
        f"""
        SELECT {_REMINDERS_WITH_USERS_SELECT}
        FROM custom_reminders r
        JOIN users u ON u.id = r.user_id
        WHERE (r.is_active IS NULL OR r.is_active = 1)
        ORDER BY r.id DESC
        """
    )
    result: List[Dict[str, Any]] = []
    for row in rows:
        d = dict(row)
        rem = {c: d.get(f"r_{c}") for c in _CUSTOM_REMINDER_COLS}
        usr = {c: d.get(f"u_{c}") for c in _USER_COLS}
        result.append({"reminder": rem, "user": usr})
    return result


async def get_custom_reminder(
    conn: aiosqlite.Connection, user_id: int, reminder_id: int
) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM custom_reminders WHERE id = ? AND user_id = ?",
        (reminder_id, user_id),
    )
    return await cursor.fetchone()


async def archive_custom_reminder(conn: aiosqlite.Connection, user_id: int, reminder_id: int) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE custom_reminders SET is_active = 0, updated_at = ? WHERE id = ? AND user_id = ?",
        (now, reminder_id, user_id),
    )
    await conn.commit()


async def delete_custom_reminder(conn: aiosqlite.Connection, user_id: int, reminder_id: int) -> None:
    await conn.execute(
        "DELETE FROM custom_reminders WHERE id = ? AND user_id = ?",
        (reminder_id, user_id),
    )
    await conn.commit()


async def find_custom_reminder_by_title(
    conn: aiosqlite.Connection, user_id: int, query: str
) -> Optional[Dict[str, Any]]:
    """Найти активное напоминание по точному/нечёткому совпадению названия."""
    q_clean, q_stems = _normalize_task_tokens(query)
    if not q_clean and not q_stems:
        return None
    rows = [row_to_dict(r) for r in await list_custom_reminders(conn, user_id)]
    for row in rows:
        t_clean, _ = _normalize_task_tokens(str(row.get("title") or ""))
        if t_clean and t_clean == q_clean:
            return row
    for row in rows:
        raw_t = str(row.get("title") or "")
        t_clean, _ = _normalize_task_tokens(raw_t)
        if q_clean and t_clean and (q_clean in t_clean or t_clean in q_clean):
            return row
        if q_clean and _haystack_matches_query(raw_t, q_clean):
            return row
    if q_stems:
        q_set = set(q_stems)
        for row in rows:
            _, t_stems = _normalize_task_tokens(str(row.get("title") or ""))
            if q_set & set(t_stems):
                return row
    return None


async def update_custom_reminder_time(
    conn: aiosqlite.Connection, user_id: int, reminder_id: int, reminder_time: str
) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE custom_reminders SET reminder_time = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (reminder_time, now, reminder_id, user_id),
    )
    await conn.commit()


async def update_custom_reminder_title(
    conn: aiosqlite.Connection, user_id: int, reminder_id: int, title: str
) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE custom_reminders SET title = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (title.strip(), now, reminder_id, user_id),
    )
    await conn.commit()


async def update_custom_reminder_freq(
    conn: aiosqlite.Connection,
    user_id: int,
    reminder_id: int,
    frequency_days: int,
    target_weekday: Optional[int] = None,
) -> None:
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE custom_reminders
        SET frequency_days = ?, target_weekday = ?, updated_at = ?
        WHERE id = ? AND user_id = ?
        """,
        (frequency_days, target_weekday, now, reminder_id, user_id),
    )
    await conn.commit()


async def set_custom_reminder_sent(
    conn: aiosqlite.Connection, reminder_id: int, sent_date: str
) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE custom_reminders SET last_sent_date = ?, updated_at = ? WHERE id = ?",
        (sent_date, now, reminder_id),
    )
    await conn.commit()


async def log_custom_task(
    conn: aiosqlite.Connection,
    reminder_id: int,
    user_id: int,
    reminder_date: str,
    status: str,
) -> None:
    now = utc_now_str()
    existing = await conn.execute_fetchall(
        """
        SELECT id FROM custom_tasks
        WHERE reminder_id = ? AND user_id = ? AND reminder_date = ?
        """,
        (reminder_id, user_id, reminder_date),
    )
    if existing:
        await conn.execute(
            """
            UPDATE custom_tasks
            SET status = ?, updated_at = ?
            WHERE reminder_id = ? AND user_id = ? AND reminder_date = ?
            """,
            (status, now, reminder_id, user_id, reminder_date),
        )
    else:
        await conn.execute(
            """
            INSERT INTO custom_tasks
            (reminder_id, user_id, reminder_date, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (reminder_id, user_id, reminder_date, status, now, now),
        )
    await conn.commit()


async def custom_statuses_for_date(
    conn: aiosqlite.Connection, user_id: int, reminder_date: str
) -> Dict[int, str]:
    cursor = await conn.execute(
        """
        SELECT reminder_id, status
        FROM custom_tasks
        WHERE user_id = ? AND reminder_date = ?
        """,
        (user_id, reminder_date),
    )
    rows = await cursor.fetchall()
    result: Dict[int, str] = {}
    for row in rows:
        result[row["reminder_id"]] = row["status"]
    return result


# Budget limits
async def get_budget(conn: aiosqlite.Connection, user_id: int) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute("SELECT * FROM budgets WHERE user_id = ?", (user_id,))
    return await cursor.fetchone()


async def upsert_budget(
    conn: aiosqlite.Connection,
    user_id: int,
    monthly_limit: float,
    payday_day: int | None = None,
    food_budget: float | None = None,
) -> None:
    now = utc_now_str()
    existing = await get_budget(conn, user_id)
    payday_val = payday_day if payday_day is not None else None
    food_val = food_budget if food_budget is not None else None
    if existing:
        cols = ["monthly_limit = ?"]
        params: list[Any] = [monthly_limit]
        if payday_val is not None:
            cols.append("payday_day = ?")
            params.append(payday_val)
        if food_val is not None:
            cols.append("food_budget = ?")
            params.append(food_val)
        params += [now, user_id]
        await conn.execute(
            f"UPDATE budgets SET {', '.join(cols)}, updated_at = ? WHERE user_id = ?",
            params,
        )
    else:
        payday_to_save = payday_val if payday_val is not None else 1
        food_to_save = food_val if food_val is not None else 0
        await conn.execute(
            "INSERT INTO budgets (user_id, monthly_limit, payday_day, food_budget, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, monthly_limit, payday_to_save, food_to_save, now, now),
        )
    await conn.commit()


async def upsert_budget_category(
    conn: aiosqlite.Connection, user_id: int, category: str, limit_amount: float
) -> None:
    now = utc_now_str()
    existing = await conn.execute_fetchall(
        "SELECT id FROM budget_categories WHERE user_id = ? AND category = ?",
        (user_id, category),
    )
    if existing:
        await conn.execute(
            "UPDATE budget_categories SET limit_amount = ?, updated_at = ? WHERE user_id = ? AND category = ?",
            (limit_amount, now, user_id, category),
        )
    else:
        await conn.execute(
            """
            INSERT INTO budget_categories (user_id, category, limit_amount, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_id, category, limit_amount, now, now),
        )
    await conn.commit()


async def list_budget_categories(conn: aiosqlite.Connection, user_id: int) -> List[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM budget_categories WHERE user_id = ? ORDER BY category", (user_id,)
    )
    return await cursor.fetchall()


async def expenses_between(
    conn: aiosqlite.Connection,
    user_id: int,
    date_from: str,
    date_to: str,
    categories: list[str] | None = None,
) -> float:
    """Sum expenses in [date_from, date_to) based on date(created_at)."""
    sql = """
        SELECT COALESCE(SUM(amount),0) as total
        FROM expenses
        WHERE user_id = ?
          AND date(created_at) >= date(?)
          AND date(created_at) < date(?)
    """
    params: list[Any] = [user_id, date_from, date_to]
    if categories:
        placeholders = ",".join("?" for _ in categories)
        sql += f" AND lower(category) IN ({placeholders})"
        params.extend([c.lower() for c in categories])
    cursor = await conn.execute(sql, params)
    row = await cursor.fetchone()
    return row["total"] if row else 0.0


# Bills
async def list_bills(conn: aiosqlite.Connection, user_id: int) -> List[aiosqlite.Row]:
    hid = await get_or_create_household(conn, user_id)
    house = await get_household(conn, hid)
    share_bills = bool((house or {}).get("settings", {}).get("share_bills", True))
    if share_bills:
        cursor = await conn.execute(
            """
            SELECT b.*, u.name AS paid_by_name
            FROM bills b
            LEFT JOIN users u ON u.id = b.paid_by_user_id
            WHERE b.user_id = ? OR (b.scope = 'household' AND b.household_id = ?)
            ORDER BY b.day_of_month, b.id
            """,
            (user_id, hid),
        )
    else:
        cursor = await conn.execute(
            """
            SELECT b.*, u.name AS paid_by_name
            FROM bills b
            LEFT JOIN users u ON u.id = b.paid_by_user_id
            WHERE b.user_id = ?
            ORDER BY b.day_of_month, b.id
            """,
            (user_id,),
        )
    return await cursor.fetchall()


async def get_bill_by_id(
    conn: aiosqlite.Connection, user_id: int, bill_id: int
) -> Optional[Dict[str, Any]]:
    hid = await get_or_create_household(conn, user_id)
    cur = await conn.execute(
        """
        SELECT b.*, u.name AS paid_by_name
        FROM bills b
        LEFT JOIN users u ON u.id = b.paid_by_user_id
        WHERE b.id = ? AND (b.user_id = ? OR (b.scope = 'household' AND b.household_id = ?))
        """,
        (int(bill_id), user_id, hid),
    )
    row = await cur.fetchone()
    return row_to_dict(row) if row else None


async def upsert_bill(
    conn: aiosqlite.Connection,
    user_id: int,
    title: str,
    amount: float,
    day_of_month: int,
    *,
    scope: str = "personal",
) -> int:
    now = utc_now_str()
    clean_scope = "household" if scope == "household" else "personal"
    hid = await get_or_create_household(conn, user_id) if clean_scope == "household" else None
    cursor = await conn.execute(
        "SELECT id FROM bills WHERE user_id = ? AND title = ?", (user_id, title)
    )
    row = await cursor.fetchone()
    if row:
        await conn.execute(
            """
            UPDATE bills
            SET amount = ?, day_of_month = ?, scope = ?, household_id = ?, updated_at = ?
            WHERE id = ?
            """,
            (amount, day_of_month, clean_scope, hid, now, row["id"]),
        )
        await conn.commit()
        return row["id"]
    cursor = await conn.execute(
        """
        INSERT INTO bills (
            user_id, household_id, scope, title, amount, day_of_month,
            last_paid_month, paid_by_user_id, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, '', NULL, ?, ?)
        """,
        (user_id, hid, clean_scope, title, amount, day_of_month, now, now),
    )
    await conn.commit()
    return cursor.lastrowid


async def mark_bill_paid(conn: aiosqlite.Connection, user_id: int, bill_id: int, month: str) -> None:
    now = utc_now_str()
    hid = await get_or_create_household(conn, user_id)
    house = await get_household(conn, hid)
    share_bills = bool((house or {}).get("settings", {}).get("share_bills", True))
    if share_bills:
        await conn.execute(
            """
            UPDATE bills
            SET last_paid_month = ?, paid_by_user_id = ?, updated_at = ?
            WHERE id = ? AND (user_id = ? OR (scope = 'household' AND household_id = ?))
            """,
            (month, user_id, now, bill_id, user_id, hid),
        )
    else:
        await conn.execute(
            "UPDATE bills SET last_paid_month = ?, paid_by_user_id = ?, updated_at = ? WHERE id = ? AND user_id = ?",
            (month, user_id, now, bill_id, user_id),
        )
    await conn.commit()


async def toggle_bill_scope(
    conn: aiosqlite.Connection, user_id: int, bill_id: int
) -> Optional[str]:
    """Переключить счёт между личным ('personal') и общим ('household')."""
    bill = await get_bill_by_id(conn, user_id, bill_id)
    if not bill:
        return None
    new_scope = "personal" if bill.get("scope") == "household" else "household"
    hid = await get_or_create_household(conn, user_id) if new_scope == "household" else None
    now = utc_now_str()
    await conn.execute(
        "UPDATE bills SET scope = ?, household_id = ?, updated_at = ? WHERE id = ?",
        (new_scope, hid, now, int(bill_id)),
    )
    await conn.commit()
    return new_scope


async def bills_due_soon(
    conn: aiosqlite.Connection, user_id: int, local_date: str, days_ahead: int = 3
) -> List[Dict[str, Any]]:
    bills = await list_bills(conn, user_id)
    today = datetime.date.fromisoformat(local_date)
    window = today + datetime.timedelta(days=days_ahead)
    current_month = today.strftime("%Y-%m")
    due = []
    for b in bills:
        day = max(1, min(28, int(b["day_of_month"] or 1)))
        try:
            due_date = today.replace(day=day)
        except ValueError:
            last_day = (today.replace(day=1) + datetime.timedelta(days=32)).replace(day=1) - datetime.timedelta(days=1)
            due_date = last_day
        if b["last_paid_month"] == current_month:
            continue
        if today <= due_date <= window:
            due.append(dict(b) | {"due_date": due_date.isoformat()})
    return due


# Points / геймификация
async def add_points(
    conn: aiosqlite.Connection, user_id: int, delta: int, local_date: Optional[str] = None
) -> None:
    """Изменить очки, не опускаясь ниже нуля."""
    if delta == 0:
        return
    if local_date is None:
        local_date = datetime.date.today().isoformat()
    now = utc_now_str()
    cursor = await conn.execute(
        "SELECT points_total, points_month FROM users WHERE id = ?", (user_id,)
    )
    row = await cursor.fetchone()
    total = max(0, (row["points_total"] if row else 0) + delta)
    month = max(0, (row["points_month"] if row else 0) + delta)
    await conn.execute(
        "UPDATE users SET points_total = ?, points_month = ?, updated_at = ? WHERE id = ?",
        (total, month, now, user_id),
    )
    await conn.execute(
        "INSERT INTO points_log (user_id, points, local_date, created_at) VALUES (?, ?, ?, ?)",
        (user_id, delta, local_date, now),
    )
    await conn.commit()


async def points_window(conn: aiosqlite.Connection, user_id: int, days: int = 7) -> int:
    since = datetime.date.today() - datetime.timedelta(days=days - 1)
    cursor = await conn.execute(
        "SELECT COALESCE(SUM(points),0) as pts FROM points_log WHERE user_id = ? AND local_date >= ?",
        (user_id, since.isoformat()),
    )
    row = await cursor.fetchone()
    return row["pts"] if row else 0


async def points_week(conn: aiosqlite.Connection, user_id: int, local_date: str) -> int:
    """Очки за текущую неделю (с понедельника по local_date включительно)."""
    try:
        d = datetime.date.fromisoformat(local_date)
    except Exception:
        d = datetime.date.today()
    week_start = d - datetime.timedelta(days=d.weekday())  # Monday
    cursor = await conn.execute(
        "SELECT COALESCE(SUM(points),0) as pts FROM points_log WHERE user_id = ? AND local_date >= ?",
        (user_id, week_start.isoformat()),
    )
    row = await cursor.fetchone()
    return row["pts"] if row else 0


async def points_today(conn: aiosqlite.Connection, user_id: int, local_date: Optional[str] = None) -> int:
    if local_date is None:
        local_date = datetime.date.today().isoformat()
    cursor = await conn.execute(
        "SELECT COALESCE(SUM(points),0) as pts FROM points_log WHERE user_id = ? AND local_date = ?",
        (user_id, local_date),
    )
    row = await cursor.fetchone()
    return row["pts"] if row else 0


async def points_streak(conn: aiosqlite.Connection, user_id: int, today: Optional[str] = None) -> int:
    """Подряд дней с очками, включая сегодня (или переданную дату)."""
    if today is None:
        today = datetime.date.today().isoformat()
    cursor = await conn.execute(
        "SELECT local_date, SUM(points) as pts FROM points_log WHERE user_id = ? GROUP BY local_date ORDER BY local_date DESC",
        (user_id,),
    )
    rows = await cursor.fetchall()
    dates_with_points = {row["local_date"] for row in rows if row["pts"] and row["pts"] > 0}
    streak = 0
    current = datetime.date.fromisoformat(today)
    while True:
        if current.isoformat() in dates_with_points:
            streak += 1
            current -= datetime.timedelta(days=1)
        else:
            break
    return streak


async def points_summary(
    conn: aiosqlite.Connection, user_id: int, local_date: str
) -> Dict[str, int]:
    """Вернуть очки за сегодня, за неделю (с понедельника) и текущий стрик за 1 SQL-запрос."""
    try:
        d = datetime.date.fromisoformat(local_date)
    except Exception:
        d = datetime.date.today()
    today_str = local_date or d.isoformat()
    week_start_str = (d - datetime.timedelta(days=d.weekday())).isoformat()

    rows = await conn.execute_fetchall(
        "SELECT local_date, COALESCE(SUM(points), 0) AS pts FROM points_log WHERE user_id = ? GROUP BY local_date",
        (int(user_id),),
    )
    by_date: Dict[str, int] = {}
    for row in rows:
        dt_key = str(row["local_date"] or "")
        if dt_key:
            by_date[dt_key] = int(row["pts"] or 0)

    today_pts = int(by_date.get(today_str, 0))
    week_pts = int(sum(pts for dt_key, pts in by_date.items() if dt_key >= week_start_str))

    dates_with_points = {dt_key for dt_key, pts in by_date.items() if pts > 0}
    streak = 0
    current = d
    while current.isoformat() in dates_with_points:
        streak += 1
        current -= datetime.timedelta(days=1)

    return {"today": today_pts, "week": week_pts, "streak": streak}


async def home_stats_window(conn: aiosqlite.Connection, user_id: int, days: int = 7) -> Tuple[int, int]:
    """Количество дел по дому и очков за последние N дней."""
    since = datetime.date.today() - datetime.timedelta(days=days - 1)
    cursor = await conn.execute(
        """
        SELECT COUNT(*) as cnt, COALESCE(SUM(points),0) as pts
        FROM regular_tasks
        WHERE user_id = ? AND last_done_date IS NOT NULL AND date(last_done_date) >= date(?)
          AND (is_active IS NULL OR is_active=1)
        """,
        (user_id, since.isoformat()),
    )
    row = await cursor.fetchone()
    return (row["cnt"] if row else 0, row["pts"] if row else 0)


async def home_stats_since(conn: aiosqlite.Connection, user_id: int, since_date: str) -> Tuple[int, int]:
    """Количество дел по дому и очков с даты (YYYY-MM-DD) включительно."""
    cursor = await conn.execute(
        """
        SELECT COUNT(*) as cnt, COALESCE(SUM(points),0) as pts
        FROM regular_tasks
        WHERE user_id = ? AND last_done_date IS NOT NULL AND date(last_done_date) >= date(?)
          AND (is_active IS NULL OR is_active=1)
        """,
        (user_id, since_date),
    )
    row = await cursor.fetchone()
    return (row["cnt"] if row else 0, row["pts"] if row else 0)


# Focus cafe sessions
async def create_focus_session(
    conn: aiosqlite.Connection,
    user_id: int,
    task_title: str,
    duration_min: int,
    start_ts: str,
    checkin_ts: str,
    end_ts: str,
) -> int:
    now = utc_now_str()
    cursor = await conn.execute(
        """
        INSERT INTO focus_sessions (
            user_id, task_title, duration_min, start_ts, checkin_ts, end_ts,
            created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (user_id, task_title, duration_min, start_ts, checkin_ts, end_ts, now, now),
    )
    await conn.commit()
    return cursor.lastrowid


async def get_active_focus_session(conn: aiosqlite.Connection, user_id: int) -> Optional[Dict[str, Any]]:
    cursor = await conn.execute(
        """
        SELECT * FROM focus_sessions
        WHERE user_id = ? AND result = ''
        ORDER BY id DESC
        LIMIT 1
        """,
        (user_id,),
    )
    row = await cursor.fetchone()
    return dict(row) if row else None


async def list_active_focus_sessions(conn: aiosqlite.Connection) -> List[Dict[str, Any]]:
    rows = await conn.execute_fetchall(
        "SELECT * FROM focus_sessions WHERE result = ''"
    )
    return [dict(r) for r in rows] if rows else []


async def mark_focus_checkin_sent(conn: aiosqlite.Connection, session_id: int) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE focus_sessions SET checkin_sent = 1, updated_at = ? WHERE id = ?",
        (now, session_id),
    )
    await conn.commit()


async def mark_focus_checkin_response(
    conn: aiosqlite.Connection, session_id: int, response: str
) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE focus_sessions SET checkin_response = ?, updated_at = ? WHERE id = ?",
        (response, now, session_id),
    )
    await conn.commit()


async def mark_focus_end_sent(conn: aiosqlite.Connection, session_id: int) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE focus_sessions SET end_sent = 1, updated_at = ? WHERE id = ?",
        (now, session_id),
    )
    await conn.commit()


async def complete_focus_session(conn: aiosqlite.Connection, session_id: int, result: str) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE focus_sessions SET result = ?, updated_at = ? WHERE id = ?",
        (result, now, session_id),
    )
    await conn.commit()


async def reset_month_points(conn: aiosqlite.Connection, current_month: str) -> None:
    await conn.execute(
        "UPDATE users SET points_month = 0, last_points_reset = ?, updated_at = ?",
        (current_month, utc_now_str()),
    )
    await conn.commit()


# Shopping List Logic
def _shopping_scope_clause(scope: str, household_id: Optional[int], user_id: int) -> Tuple[str, Tuple[Any, ...]]:
    """Изолированный SQL-фильтр для личного и общего списка покупок."""
    if scope == "personal":
        return "scope = 'personal' AND user_id = ?", (user_id,)
    return (
        "(scope IS NULL OR scope = '' OR scope = 'household') AND (household_id = ? OR (household_id IS NULL AND user_id = ?))",
        (household_id, user_id),
    )


async def create_shopping_item(
    conn: aiosqlite.Connection,
    user_id: int,
    name: str,
    qty: float = 1.0,
    unit: str = "шт",
    category: str = "misc",
    scope: str = "household",
) -> int:
    scope = scope if scope in {"household", "personal"} else "household"
    household_id = None
    if scope == "household":
        household_id = await get_or_create_household(conn, user_id)
        try:
            await conn.execute(
                """
                UPDATE shopping_list
                SET household_id = ?
                WHERE user_id = ? AND (household_id IS NULL OR household_id = 0)
                  AND (scope IS NULL OR scope = '' OR scope = 'household')
                """,
                (household_id, user_id),
            )
            await conn.commit()
        except Exception:
            pass
    scope_sql, scope_params = _shopping_scope_clause(scope, household_id, user_id)
    cursor = await conn.execute(
        f"""
        SELECT id, quantity, unit FROM shopping_list
        WHERE LOWER(item_name) = LOWER(?) AND is_bought = 0 AND {scope_sql}
        """,
        (name.strip(), *scope_params),
    )
    row = await cursor.fetchone()
    now = utc_now_str()
    if row:
        cur_base, cur_kind, _ = _pantry_unit_base(float(row["quantity"] or 0), str(row["unit"] or "шт"))
        add_base, add_kind, _ = _pantry_unit_base(float(qty or 0), str(unit or "шт"))
        if cur_kind == add_kind and cur_kind != "other":
            new_qty = _pantry_from_base(cur_base + add_base, str(row["unit"] or unit or "шт"))
        else:
            new_qty = round(float(row["quantity"] or 0) + float(qty or 0), 2)
        await conn.execute(
            "UPDATE shopping_list SET quantity = ?, updated_at = ? WHERE id = ?",
            (new_qty, now, row["id"]),
        )
        await conn.commit()
        return row["id"]
    cursor = await conn.execute(
        """
        INSERT INTO shopping_list
        (user_id, household_id, scope, item_name, quantity, unit, category, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (user_id, household_id, scope, name.strip(), qty, unit, category, now, now),
    )
    await conn.commit()
    return cursor.lastrowid


async def list_shopping_items(conn: aiosqlite.Connection, user_id: int, scope: str = "household") -> List[aiosqlite.Row]:
    scope = scope if scope in {"household", "personal"} else "household"
    if scope == "household":
        household_id = await get_or_create_household(conn, user_id)
        if household_id:
            cursor = await conn.execute(
                """
                SELECT * FROM shopping_list
                WHERE (scope IS NULL OR scope = '' OR scope = 'household')
                  AND (household_id = ? OR (user_id = ? AND (household_id IS NULL OR household_id = 0)))
                ORDER BY is_bought, category, item_name
                """,
                (household_id, user_id),
            )
            rows = await cursor.fetchall()
            if any(not r["household_id"] for r in rows):
                try:
                    await conn.execute(
                        """
                        UPDATE shopping_list
                        SET household_id = ?
                        WHERE user_id = ? AND (household_id IS NULL OR household_id = 0)
                          AND (scope IS NULL OR scope = '' OR scope = 'household')
                        """,
                        (household_id, user_id),
                    )
                    await conn.commit()
                    scope_sql, scope_params = _shopping_scope_clause(scope, household_id, user_id)
                    cursor = await conn.execute(
                        f"""
                        SELECT * FROM shopping_list
                        WHERE {scope_sql}
                        ORDER BY is_bought, category, item_name
                        """,
                        scope_params,
                    )
                    rows = await cursor.fetchall()
                except Exception:
                    pass
            return rows
    else:
        household_id = None
    scope_sql, scope_params = _shopping_scope_clause(scope, household_id, user_id)
    cursor = await conn.execute(
        f"""
        SELECT * FROM shopping_list
        WHERE {scope_sql}
        ORDER BY is_bought, category, item_name
        """,
        scope_params,
    )
    return await cursor.fetchall()


async def mark_shopping_bought(
    conn: aiosqlite.Connection, user_id: int, item_id: int, bought: bool = True, scope: str = "household"
) -> None:
    scope = scope if scope in {"household", "personal"} else "household"
    household_id = None
    if scope == "household":
        household_id = await get_or_create_household(conn, user_id)
    now = utc_now_str()
    scope_sql, scope_params = _shopping_scope_clause(scope, household_id, user_id)
    await conn.execute(
        f"""
        UPDATE shopping_list
        SET is_bought = ?, updated_at = ?
        WHERE id = ? AND {scope_sql}
        """,
        (1 if bought else 0, now, item_id, *scope_params),
    )
    await conn.commit()


async def delete_shopping_item(conn: aiosqlite.Connection, user_id: int, item_id: int, scope: str = "household") -> None:
    scope = scope if scope in {"household", "personal"} else "household"
    household_id = None
    if scope == "household":
        household_id = await get_or_create_household(conn, user_id)
    scope_sql, scope_params = _shopping_scope_clause(scope, household_id, user_id)
    await conn.execute(
        f"""
        DELETE FROM shopping_list
        WHERE id = ? AND {scope_sql}
        """,
        (item_id, *scope_params),
    )
    await conn.commit()


async def find_and_delete_shopping_item_by_name(
    conn: aiosqlite.Connection,
    user_id: int,
    query: str,
    scope: str = "household",
) -> Optional[Dict[str, Any]]:
    """Найти позицию в списке покупок по названию/основе слова, удалить её и вернуть данные."""
    needle = (query or "").strip().casefold().replace("ё", "е")
    if not needle:
        return None
    rows = [row_to_dict(r) for r in await list_shopping_items(conn, user_id, scope=scope)]
    if not rows:
        return None

    # Предпочитаем ещё не купленные позиции; сперва точное совпадение, затем по основе слова.
    ordered = sorted(rows, key=lambda r: int(bool(r.get("is_bought"))))
    for row in ordered:
        name_norm = str(row.get("item_name") or "").strip().casefold().replace("ё", "е")
        if name_norm == needle:
            await delete_shopping_item(conn, user_id, int(row["id"]), scope=scope)
            return row

    needle_tokens = re.findall(r"[a-zа-я0-9]+", needle)
    for row in ordered:
        name = str(row.get("item_name") or "")
        name_norm = name.casefold().replace("ё", "е")
        if _haystack_matches_query(name_norm, needle):
            await delete_shopping_item(conn, user_id, int(row["id"]), scope=scope)
            return row
        if needle_tokens:
            name_stems = {_ru_stem(w) for w in re.findall(r"[a-zа-я0-9]+", name_norm)}
            if all(_ru_stem(tok) in name_stems for tok in needle_tokens):
                await delete_shopping_item(conn, user_id, int(row["id"]), scope=scope)
                return row
    return None


async def update_shopping_item_name(
    conn: aiosqlite.Connection, user_id: int, item_id: int, name: str, scope: str = "household"
) -> None:
    scope = scope if scope in {"household", "personal"} else "household"
    household_id = None
    if scope == "household":
        household_id = await get_or_create_household(conn, user_id)
    now = utc_now_str()
    scope_sql, scope_params = _shopping_scope_clause(scope, household_id, user_id)
    await conn.execute(
        f"""
        UPDATE shopping_list
        SET item_name = ?, updated_at = ?
        WHERE id = ? AND {scope_sql}
        """,
        (name.strip(), now, item_id, *scope_params),
    )
    await conn.commit()


async def complete_shopping_trip(conn: aiosqlite.Connection, user_id: int, scope: str = "household") -> int:
    """Move bought items from shopping list to pantry (and restock household supplies)."""
    scope = scope if scope in {"household", "personal"} else "household"
    now = utc_now_str()
    uid = int(user_id)
    household_id = await get_or_create_household(conn, uid)
    scope_sql, scope_params = _shopping_scope_clause(scope, household_id, uid)
    rows = await conn.execute_fetchall(
        f"SELECT * FROM shopping_list WHERE is_bought = 1 AND {scope_sql}",
        scope_params,
    )
    if not rows:
        return 0

    pantry_cur = await conn.execute_fetchall(
        """
        SELECT * FROM pantry_items
        WHERE household_id = ? AND (is_active IS NULL OR is_active = 1)
        ORDER BY id ASC
        """,
        (household_id,),
    )
    pantry_rows: List[Dict[str, Any]] = [dict(r) for r in pantry_cur]

    supply_cats = {"бытовое", "химия", "supplies", "household_supply"}
    has_supply = any(str(r["category"] or "").strip().casefold() in supply_cats for r in rows)
    supplies_by_name: Dict[str, int] = {}
    actor_name: Optional[str] = None
    if has_supply:
        _, share_supplies = await _household_sharing_state(conn, uid, "share_supplies")
        if share_supplies:
            sup_rows = await conn.execute_fetchall(
                "SELECT id, name FROM supplies WHERE household_id = ? OR user_id = ? ORDER BY id ASC",
                (household_id, uid),
            )
        else:
            sup_rows = await conn.execute_fetchall(
                "SELECT id, name FROM supplies WHERE user_id = ? ORDER BY id ASC",
                (uid,),
            )
        for sr in sup_rows:
            k = str(sr["name"] or "").strip().casefold()
            if k and k not in supplies_by_name:
                supplies_by_name[k] = int(sr["id"])

    count = 0
    for row in rows:
        cat_norm = str(row["category"] or "").strip().casefold()
        item_name = str(row["item_name"] or "").strip()
        if cat_norm in supply_cats:
            sup_id = supplies_by_name.get(item_name.casefold())
            if sup_id is not None:
                if actor_name is None:
                    actor_name = await _resolve_actor_name(conn, uid)
                await conn.execute(
                    """
                    UPDATE supplies
                    SET status = 'full', updated_by_user_id = ?, updated_by_name = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (uid, actor_name, now, sup_id),
                )
            count += 1
            continue

        clean_name = re.sub(r"\s+", " ", item_name)
        if clean_name:
            norm_key = clean_name.casefold().replace("ё", "е")
            add_amt = float(row["quantity"] or 1.0)
            unit_str = str(row["unit"] or "шт")
            _, add_kind, canon_u = _pantry_unit_base(add_amt, unit_str)
            store_unit = canon_u or unit_str.strip() or "шт"
            store_cat = str(row["category"] or "прочее").strip() or "прочее"
            if store_cat.lower() in {"misc", "food"}:
                store_cat = "прочее"

            match_row = next(
                (
                    r for r in pantry_rows
                    if re.sub(r"\s+", " ", str(r.get("name") or "").strip()).casefold().replace("ё", "е") == norm_key
                ),
                None,
            )
            if match_row is None:
                cand_sig = _pantry_token_signature(clean_name)
                if cand_sig is not None:
                    match_row = next(
                        (
                            r for r in pantry_rows
                            if _pantry_token_signature(str(r.get("name") or "")) == cand_sig
                        ),
                        None,
                    )
            if match_row is None:
                cand_group = _pantry_canonical_merge_group(clean_name)
                if cand_group is not None:
                    match_row = next(
                        (
                            r for r in pantry_rows
                            if _pantry_canonical_merge_group(str(r.get("name") or "")) == cand_group
                        ),
                        None,
                    )

            if match_row is not None:
                cur_amt = float(match_row.get("amount") or 0)
                cur_unit = str(match_row.get("unit") or "шт")
                cur_base, cur_kind, _ = _pantry_unit_base(cur_amt, cur_unit)
                add_base, _, _ = _pantry_unit_base(add_amt, store_unit)
                if cur_kind == add_kind and cur_kind != "other":
                    new_amt = _pantry_from_base(cur_base + add_base, cur_unit)
                    new_unit = cur_unit
                else:
                    new_amt = round(cur_amt + add_amt, 2)
                    new_unit = cur_unit

                cur_cat = str(match_row.get("category") or "прочее")
                next_cat = (
                    store_cat
                    if (cur_cat in {"", "прочее", "продукты", "misc"} and store_cat not in {"", "прочее", "продукты"})
                    else cur_cat
                )
                await conn.execute(
                    """
                    UPDATE pantry_items
                    SET amount = ?, unit = ?, category = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (new_amt, new_unit, next_cat, now, int(match_row["id"])),
                )
                match_row["amount"] = new_amt
                match_row["unit"] = new_unit
                match_row["category"] = next_cat
            else:
                ins_cur = await conn.execute(
                    """
                    INSERT INTO pantry_items (user_id, household_id, name, amount, unit, expires_at, category, low_threshold, is_active, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, NULL, ?, NULL, 1, ?, ?)
                    """,
                    (uid, household_id, clean_name, float(add_amt or 0), store_unit, store_cat, now, now),
                )
                pantry_rows.append(
                    {
                        "id": int(ins_cur.lastrowid),
                        "user_id": uid,
                        "household_id": household_id,
                        "name": clean_name,
                        "amount": float(add_amt or 0),
                        "unit": store_unit,
                        "expires_at": None,
                        "category": store_cat,
                        "low_threshold": None,
                        "is_active": 1,
                    }
                )
        count += 1

    await conn.execute(
        f"DELETE FROM shopping_list WHERE is_bought = 1 AND {scope_sql}",
        scope_params,
    )
    await conn.commit()
    return count


# --- Schedule (daily planner) ---


async def create_schedule_block(
    conn: aiosqlite.Connection,
    user_id: int,
    title: str,
    start_time: str,
    end_time: str,
    weekdays: str,
    location: str = "",
) -> int:
    now = utc_now_str()
    cursor = await conn.execute(
        """
        INSERT INTO schedule_blocks
        (user_id, title, start_time, end_time, weekdays, location, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (user_id, title.strip(), start_time, end_time, weekdays, location.strip(), now, now),
    )
    await conn.commit()
    return cursor.lastrowid


async def list_schedule_blocks(conn: aiosqlite.Connection, user_id: int) -> List[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM schedule_blocks WHERE user_id = ? ORDER BY start_time",
        (user_id,),
    )
    return await cursor.fetchall()


async def delete_schedule_block(conn: aiosqlite.Connection, user_id: int, block_id: int) -> None:
    await conn.execute("DELETE FROM schedule_blocks WHERE id = ? AND user_id = ?", (block_id, user_id))
    await conn.commit()


async def create_schedule_event(
    conn: aiosqlite.Connection,
    user_id: int,
    event_date: str,
    start_time: str,
    end_time: str,
    title: str,
    category: str = "misc",
    source: str = "manual",
) -> int:
    now = utc_now_str()
    cursor = await conn.execute(
        """
        INSERT INTO schedule_events
        (user_id, event_date, start_time, end_time, title, category, source, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (user_id, event_date, start_time, end_time, title.strip(), category, source, now, now),
    )
    await conn.commit()
    return cursor.lastrowid


async def list_schedule_events(conn: aiosqlite.Connection, user_id: int, event_date: str) -> List[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM schedule_events WHERE user_id = ? AND event_date = ? ORDER BY start_time",
        (user_id, event_date),
    )
    return await cursor.fetchall()


async def delete_schedule_event(conn: aiosqlite.Connection, user_id: int, event_id: int) -> None:
    await conn.execute("DELETE FROM schedule_events WHERE id = ? AND user_id = ?", (event_id, user_id))
    await conn.commit()
