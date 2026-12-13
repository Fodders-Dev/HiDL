"""Репозиторий планов дня (утренний/вечерний и текущий план)."""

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

# --- Day plans (evening / morning planning) ---


async def get_day_plan(
    conn: aiosqlite.Connection, user_id: int, plan_date: str
) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM day_plans WHERE user_id = ? AND plan_date = ?",
        (user_id, plan_date),
    )
    return await cursor.fetchone()


async def upsert_day_plan(
    conn: aiosqlite.Connection,
    user_id: int,
    plan_date: str,
    items: List[Dict[str, Any]],
) -> int:
    """
    Создать или обновить план дня и его пункты.

    items: список dict с ключами title, category, is_important (bool).
    """
    now = utc_now_str()
    cursor = await conn.execute(
        "SELECT id FROM day_plans WHERE user_id = ? AND plan_date = ?",
        (user_id, plan_date),
    )
    row = await cursor.fetchone()
    if row:
        plan_id = row["id"]
        await conn.execute(
            "UPDATE day_plans SET updated_at = ? WHERE id = ?",
            (now, plan_id),
        )
    else:
        await conn.execute(
            "INSERT OR IGNORE INTO day_plans (user_id, plan_date, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (user_id, plan_date, now, now),
        )
        plan_row = await (await conn.execute(
            "SELECT id FROM day_plans WHERE user_id=? AND plan_date=?", (user_id, plan_date)
        )).fetchone()
        plan_id = int(plan_row["id"])
    # Replacing a manually authored plan must leave Desk-managed items intact.
    await conn.execute("DELETE FROM day_plan_items WHERE plan_id = ? AND COALESCE(external_key, '') = ''", (plan_id,))
    for item in items:
        await conn.execute(
            """
            INSERT INTO day_plan_items
            (plan_id, user_id, title, category, is_important, done, synced_to_today, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?)
            """,
            (
                plan_id,
                user_id,
                item.get("title", "").strip(),
                item.get("category", "misc"),
                1 if item.get("is_important") else 0,
                now,
                now,
            ),
        )
    await conn.commit()
    return plan_id


async def list_day_plan_items(
    conn: aiosqlite.Connection, user_id: int, plan_date: str
) -> List[aiosqlite.Row]:
    cursor = await conn.execute(
        """
        SELECT dpi.*
        FROM day_plans dp
        JOIN day_plan_items dpi ON dpi.plan_id = dp.id
        WHERE dp.user_id = ? AND dp.plan_date = ?
        ORDER BY dpi.is_important DESC, dpi.id
        """,
        (user_id, plan_date),
    )
    return await cursor.fetchall()


async def mark_day_plan_item_done(
    conn: aiosqlite.Connection,
    item_id: int,
    done: bool = True,
    *,
    user_id: Optional[int] = None,
) -> None:
    now = utc_now_str()
    if user_id is not None:
        await conn.execute(
            "UPDATE day_plan_items SET done = ?, updated_at = ? WHERE id = ? AND user_id = ?",
            (1 if done else 0, now, int(item_id), int(user_id)),
        )
    else:
        await conn.execute(
            "UPDATE day_plan_items SET done = ?, updated_at = ? WHERE id = ?",
            (1 if done else 0, now, int(item_id)),
        )
    await conn.commit()


async def mark_day_plan_items_synced(
    conn: aiosqlite.Connection, item_ids: List[int]
) -> None:
    if not item_ids:
        return
    now = utc_now_str()
    placeholders = ",".join("?" for _ in item_ids)
    params: Tuple[Any, ...] = tuple(item_ids)
    await conn.execute(
        f"UPDATE day_plan_items SET synced_to_today = 1, updated_at = ? WHERE id IN ({placeholders})",
        (now, *params),
    )
    await conn.commit()


async def mark_day_plan_morning_sent(
    conn: aiosqlite.Connection, plan_id: int, date_str: str
) -> None:
    """Пометить, что утренний пинг по плану был отправлен."""
    now = utc_now_str()
    await conn.execute(
        "UPDATE day_plans SET morning_sent = ?, updated_at = ? WHERE id = ?",
        (date_str, now, plan_id),
    )
    await conn.commit()


async def add_day_plan_item(
    conn: aiosqlite.Connection,
    user_id: int,
    plan_date: str,
    title: str,
    category: str = "misc",
    is_important: bool = False,
) -> int:
    """Добавить пункт в план дня, создавая план при необходимости."""
    now = utc_now_str()
    plan = await get_day_plan(conn, user_id, plan_date)
    if plan:
        plan_id = plan["id"]
        await conn.execute(
            "UPDATE day_plans SET updated_at = ? WHERE id = ?",
            (now, plan_id),
        )
    else:
        await conn.execute(
            "INSERT OR IGNORE INTO day_plans (user_id, plan_date, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (user_id, plan_date, now, now),
        )
        plan_row = await (await conn.execute(
            "SELECT id FROM day_plans WHERE user_id=? AND plan_date=?", (user_id, plan_date)
        )).fetchone()
        plan_id = int(plan_row["id"])
    cursor = await conn.execute(
        """
        INSERT INTO day_plan_items
        (plan_id, user_id, title, category, is_important, done, synced_to_today, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?)
        """,
        (
            plan_id,
            user_id,
            title.strip(),
            category,
            1 if is_important else 0,
            now,
            now,
        ),
    )
    await conn.commit()
    return int(cursor.lastrowid)


async def get_day_plan_item(
    conn: aiosqlite.Connection, user_id: int, item_id: int
) -> Optional[Dict[str, Any]]:
    cursor = await conn.execute(
        "SELECT * FROM day_plan_items WHERE id = ? AND user_id = ?",
        (item_id, user_id),
    )
    row = await cursor.fetchone()
    return row_to_dict(row) if row else None


async def update_day_plan_item_title(
    conn: aiosqlite.Connection, user_id: int, item_id: int, title: str
) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE day_plan_items SET title = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (title.strip(), now, item_id, user_id),
    )
    await conn.commit()


async def delete_day_plan_item(
    conn: aiosqlite.Connection, user_id: int, item_id: int
) -> None:
    """Удалить пункт плана дня пользователя."""
    await conn.execute(
        "DELETE FROM day_plan_items WHERE id = ? AND user_id = ?",
        (item_id, user_id),
    )
    await conn.commit()
