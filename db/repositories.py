import datetime
import hashlib
import json
import re
import secrets
import uuid
from typing import Any, Dict, List, Optional, Tuple

import aiosqlite

from utils.rows import row_to_dict, rows_to_dicts
from db.database import independent_connection


from db.repos.common import (  # noqa: F401
    DEFAULT_HOUSEHOLD_SETTINGS,
    _decode_household_settings,
    _household_sharing_state,
    _safe_json_dict,
    _safe_json_list,
    generate_household_invite_code,
    get_household,
    get_or_create_household,
    utc_now_str,
)

def calc_next_due(base_date: str, freq_days: int) -> str:
    """Helper: add freq_days to base_date (ISO) and return ISO string."""
    try:
        base = datetime.date.fromisoformat(base_date)
    except Exception:
        base = datetime.date.today()
    return (base + datetime.timedelta(days=freq_days)).isoformat()


async def get_user_by_telegram_id(
    conn: aiosqlite.Connection, telegram_id: int
) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)
    )
    return await cursor.fetchone()


async def list_users(conn: aiosqlite.Connection) -> List[aiosqlite.Row]:
    cursor = await conn.execute("SELECT * FROM users ORDER BY id")
    return await cursor.fetchall()


async def create_user(
    conn: aiosqlite.Connection,
    telegram_id: int,
    name: str,
    timezone: str,
    wake_up_time: str,
    sleep_time: str,
    goals: str = "",
    strictness: str = "neutral",
    gender: str = "neutral",
) -> int:
    now = utc_now_str()
    try:
        cursor = await conn.execute(
            """
            INSERT INTO users
            (telegram_id, name, timezone, wake_up_time, sleep_time, strictness, goals, gender, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                telegram_id,
                name,
                timezone,
                wake_up_time,
                sleep_time,
                strictness,
                goals,
                gender,
                now,
                now,
            ),
        )
    except Exception:
        cursor = await conn.execute(
            """
            INSERT INTO users
            (telegram_id, name, timezone, wake_up_time, sleep_time, strictness, goals, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                telegram_id,
                name,
                timezone,
                wake_up_time,
                sleep_time,
                strictness,
                goals,
                now,
                now,
            ),
        )
    await conn.commit()
    return cursor.lastrowid


async def get_user(conn: aiosqlite.Connection, user_id: int) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute("SELECT * FROM users WHERE id = ?", (user_id,))
    return await cursor.fetchone()


async def update_user_profile_mode(conn: aiosqlite.Connection, user_id: int, mode: str) -> None:
    mode = str(mode or "").strip().lower()
    if mode not in {"adult", "student"}:
        raise ValueError("profile mode must be 'adult' or 'student'")
    await conn.execute(
        "UPDATE users SET profile_mode = ?, updated_at = ? WHERE id = ?",
        (mode, utc_now_str(), int(user_id)),
    )
    await conn.commit()


async def update_user_timezone(
    conn: aiosqlite.Connection, user_id: int, timezone: str
) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET timezone = ?, updated_at = ? WHERE id = ?",
        (timezone, now, user_id),
    )
    await conn.commit()


async def update_user_schedule(
    conn: aiosqlite.Connection, user_id: int, wake_up: str, sleep: str
) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET wake_up_time = ?, sleep_time = ?, updated_at = ? WHERE id = ?",
        (wake_up, sleep, now, user_id),
    )
    await conn.commit()


async def update_user_wake(conn: aiosqlite.Connection, user_id: int, wake_up: str) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET wake_up_time = ?, updated_at = ? WHERE id = ?",
        (wake_up, now, user_id),
    )
    await conn.commit()


async def update_user_sleep(
    conn: aiosqlite.Connection, user_id: int, sleep_time: str
) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET sleep_time = ?, updated_at = ? WHERE id = ?",
        (sleep_time, now, user_id),
    )
    await conn.commit()


async def set_user_day_off(conn: aiosqlite.Connection, user_id: int, date_str: str) -> None:
    """Установить или сбросить разовый выходной (без утреннего будильника)."""
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET day_off_date = ?, updated_at = ? WHERE id = ?",
        (str(date_str or "").strip(), now, int(user_id)),
    )
    await conn.commit()


async def set_user_sleep_override(
    conn: aiosqlite.Connection, user_id: int, date_str: str, hhmm: str
) -> None:
    """Установить разовый сдвиг отбоя только на одну дату."""
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET sleep_override_date = ?, sleep_override_time = ?, updated_at = ? WHERE id = ?",
        (str(date_str or "").strip(), str(hhmm or "").strip(), now, int(user_id)),
    )
    await conn.commit()


async def set_user_wake_override(
    conn: aiosqlite.Connection, user_id: int, date_str: str, hhmm: str
) -> None:
    """Установить разовый сдвиг подъёма только на одну дату."""
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET wake_override_date = ?, wake_override_time = ?, updated_at = ? WHERE id = ?",
        (str(date_str or "").strip(), str(hhmm or "").strip(), now, int(user_id)),
    )
    await conn.commit()


async def set_user_weight_skip_until(
    conn: aiosqlite.Connection, user_id: int, date_str: str
) -> None:
    """Отложить утренний запрос взвешивания до указанной даты."""
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET weight_skip_until = ?, updated_at = ? WHERE id = ?",
        (str(date_str or "").strip(), now, int(user_id)),
    )
    await conn.commit()


async def update_sleep_mode(
    conn: aiosqlite.Connection,
    user_id: int,
    enabled: bool,
) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET sleep_mode_enabled = ?, updated_at = ? WHERE id = ?",
        (1 if enabled else 0, now, user_id),
    )
    await conn.commit()


async def update_sleep_targets(
    conn: aiosqlite.Connection,
    user_id: int,
    target_sleep: str,
    target_wake: str,
) -> None:
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE users
        SET sleep_target_sleep = ?, sleep_target_wake = ?, updated_at = ?
        WHERE id = ?
        """,
        (target_sleep, target_wake, now, user_id),
    )
    await conn.commit()


async def update_sleep_shift_settings(
    conn: aiosqlite.Connection,
    user_id: int,
    shift_step: int,
    shift_every: int,
    last_shift_date: str | None = None,
) -> None:
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE users
        SET sleep_shift_step = ?, sleep_shift_every = ?, sleep_last_shift_date = ?, updated_at = ?
        WHERE id = ?
        """,
        (shift_step, shift_every, last_shift_date, now, user_id),
    )
    await conn.commit()


async def update_sleep_ping(
    conn: aiosqlite.Connection,
    user_id: int,
    kind: str,
    local_date: str,
) -> None:
    now = utc_now_str()
    if kind == "evening":
        field = "sleep_last_evening_date"
    elif kind == "morning":
        field = "sleep_last_morning_date"
    else:
        return
    await conn.execute(
        f"UPDATE users SET {field} = ?, updated_at = ? WHERE id = ?",
        (local_date, now, user_id),
    )
    await conn.commit()


async def update_sleep_last_shift(
    conn: aiosqlite.Connection, user_id: int, local_date: str
) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET sleep_last_shift_date = ?, updated_at = ? WHERE id = ?",
        (local_date, now, user_id),
    )
    await conn.commit()


async def update_daily_brief_sent(
    conn: aiosqlite.Connection, user_id: int, local_date: str
) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET daily_brief_last_date = ?, updated_at = ? WHERE id = ?",
        (local_date, now, user_id),
    )
    await conn.commit()


async def update_user_goals(
    conn: aiosqlite.Connection, user_id: int, goals: str
) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET goals = ?, updated_at = ? WHERE id = ?",
        (goals, now, user_id),
    )
    await conn.commit()


async def update_user_gender(
    conn: aiosqlite.Connection, user_id: int, gender: str
) -> None:
    """Update user's gender (male/female/neutral) for personalized messages."""
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET gender = ?, updated_at = ? WHERE id = ?",
        (gender, now, user_id),
    )
    await conn.commit()



async def get_household_by_code(
    conn: aiosqlite.Connection, invite_code: str
) -> Optional[aiosqlite.Row]:
    clean = (invite_code or "").strip()
    if not clean:
        return None
    cursor = await conn.execute(
        "SELECT * FROM households WHERE UPPER(invite_code) = UPPER(?)", (clean,)
    )
    return await cursor.fetchone()


async def set_user_household(
    conn: aiosqlite.Connection, user_id: int, household_id: int
) -> None:
    now = utc_now_str()
    uid = int(user_id)
    hid = int(household_id)
    await conn.execute(
        "UPDATE users SET household_id = ?, updated_at = ? WHERE id = ?",
        (hid, now, uid),
    )
    await conn.execute(
        "UPDATE user_recipes SET household_id = ? WHERE user_id = ?",
        (hid, uid),
    )

    # Deduplicate shared regular_tasks when joining a household (keep newer copy)
    existing_tasks = rows_to_dicts(
        await conn.execute_fetchall(
            """
            SELECT id, title, COALESCE(last_done_date, '') AS last_done_date, COALESCE(updated_at, '') AS updated_at
            FROM regular_tasks
            WHERE household_id = ? AND user_id != ? AND (is_active IS NULL OR is_active=1)
            """,
            (hid, uid),
        )
    )
    existing_task_map = {str(r["title"] or "").strip().casefold(): r for r in existing_tasks}
    user_tasks = rows_to_dicts(
        await conn.execute_fetchall(
            """
            SELECT id, title, COALESCE(last_done_date, '') AS last_done_date, COALESCE(updated_at, '') AS updated_at
            FROM regular_tasks
            WHERE user_id = ? AND (is_active IS NULL OR is_active=1)
            """,
            (uid,),
        )
    )
    for ut in user_tasks:
        key = str(ut["title"] or "").strip().casefold()
        target = existing_task_map.get(key)
        if target:
            u_stamp = (ut["last_done_date"], ut["updated_at"], int(ut["id"]))
            t_stamp = (target["last_done_date"], target["updated_at"], int(target["id"]))
            if ut["last_done_date"] and u_stamp > t_stamp:
                await conn.execute(
                    "UPDATE regular_tasks SET is_active = 0, updated_at = ? WHERE id = ?",
                    (now, int(target["id"])),
                )
                await conn.execute(
                    "UPDATE regular_tasks SET household_id = ?, updated_at = ? WHERE id = ?",
                    (hid, now, int(ut["id"])),
                )
                existing_task_map[key] = ut
            else:
                await conn.execute(
                    "UPDATE regular_tasks SET household_id = ?, is_active = 0, updated_at = ? WHERE id = ?",
                    (hid, now, int(ut["id"])),
                )
        else:
            await conn.execute(
                "UPDATE regular_tasks SET household_id = ?, updated_at = ? WHERE id = ?",
                (hid, now, int(ut["id"])),
            )

    # Deduplicate shared supplies when joining a household
    existing_supplies = rows_to_dicts(
        await conn.execute_fetchall(
            "SELECT id, name, status, COALESCE(updated_at, '') AS updated_at FROM supplies WHERE household_id = ? AND user_id != ?",
            (hid, uid),
        )
    )
    existing_sup_map = {str(r["name"] or "").strip().casefold(): r for r in existing_supplies}
    user_supplies = rows_to_dicts(
        await conn.execute_fetchall(
            "SELECT id, name, status, COALESCE(updated_at, '') AS updated_at FROM supplies WHERE user_id = ?",
            (uid,),
        )
    )
    for us in user_supplies:
        key = str(us["name"] or "").strip().casefold()
        target = existing_sup_map.get(key)
        if target:
            if target["status"] == "full" and us["status"] != "full":
                await conn.execute(
                    "UPDATE supplies SET status = ?, updated_at = ? WHERE id = ?",
                    (us["status"], now, int(target["id"])),
                )
            await conn.execute("DELETE FROM supplies WHERE id = ?", (int(us["id"]),))
        else:
            await conn.execute(
                "UPDATE supplies SET household_id = ?, updated_at = ? WHERE id = ?",
                (hid, now, int(us["id"])),
            )

    await conn.commit()


async def regenerate_household_invite_code(conn: aiosqlite.Connection, household_id: int) -> str:
    """Выпустить новый случайный код приглашения в дом."""
    new_code = generate_household_invite_code()
    await conn.execute(
        "UPDATE households SET invite_code = ? WHERE id = ?",
        (new_code, int(household_id)),
    )
    await conn.commit()
    return new_code


async def update_household_settings(
    conn: aiosqlite.Connection, household_id: int, **updates: Any
) -> Dict[str, bool]:
    """Обновить булевые настройки общего дома."""
    house = await get_household(conn, household_id)
    settings = dict((house or {}).get("settings") or DEFAULT_HOUSEHOLD_SETTINGS)
    for key in DEFAULT_HOUSEHOLD_SETTINGS:
        if key in updates:
            settings[key] = bool(updates[key])
    await conn.execute(
        "UPDATE households SET settings_json = ? WHERE id = ?",
        (json.dumps(settings, ensure_ascii=False), int(household_id)),
    )
    await conn.commit()
    return settings


async def list_household_members(
    conn: aiosqlite.Connection, household_id: int
) -> List[Dict[str, Any]]:
    """Вернуть список участников дома."""
    cur = await conn.execute(
        "SELECT * FROM users WHERE household_id = ? ORDER BY id ASC",
        (int(household_id),),
    )
    return rows_to_dicts(await cur.fetchall())


async def leave_household(conn: aiosqlite.Connection, user_id: int) -> int:
    """Отсоединить пользователя в новый собственный дом со свежим кодом."""
    now = utc_now_str()
    cur_u = await conn.execute("SELECT name FROM users WHERE id = ?", (user_id,))
    u_row = await cur_u.fetchone()
    name = (u_row["name"] if u_row else "") or "Дом"
    new_code = generate_household_invite_code()
    cur = await conn.execute(
        "INSERT INTO households (name, invite_code, settings_json, created_at) VALUES (?, ?, ?, ?)",
        (name, new_code, json.dumps(DEFAULT_HOUSEHOLD_SETTINGS), now),
    )
    new_hid = int(cur.lastrowid)
    await conn.execute(
        "UPDATE users SET household_id = ?, updated_at = ? WHERE id = ?",
        (new_hid, now, user_id),
    )
    await conn.execute(
        "UPDATE user_recipes SET household_id = ? WHERE user_id = ?",
        (new_hid, user_id),
    )
    await conn.execute(
        "UPDATE regular_tasks SET household_id = ? WHERE user_id = ?",
        (new_hid, user_id),
    )
    await conn.execute(
        "UPDATE supplies SET household_id = ? WHERE user_id = ?",
        (new_hid, user_id),
    )
    await conn.commit()
    return new_hid


async def remove_household_member(
    conn: aiosqlite.Connection, actor_user_id: int, target_user_id: int
) -> Optional[Dict[str, Any]]:
    """Открепить участника из общего дома в отдельный дом и обновить код приглашения."""
    actor_id = int(actor_user_id)
    target_id = int(target_user_id)
    if actor_id == target_id:
        return None
    actor = await get_user(conn, actor_id)
    target = await get_user(conn, target_id)
    if not actor or not target:
        return None
    shared_hid = actor["household_id"]
    if not shared_hid or int(shared_hid) != int(target["household_id"] or 0):
        return None
    new_hid = await leave_household(conn, target_id)
    new_code = await regenerate_household_invite_code(conn, int(shared_hid))
    return {
        "target_user": dict(target),
        "old_household_id": int(shared_hid),
        "new_household_id": int(new_hid),
        "new_invite_code": str(new_code),
    }


async def delete_user_account(conn: aiosqlite.Connection, user_id: int) -> bool:
    """Полностью удалить данные пользователя, не затрагивая общие данные партнёра по дому."""
    uid = int(user_id)
    user_row = await get_user(conn, uid)
    if not user_row:
        return False
    user = dict(user_row)

    hid = user.get("household_id")
    solo_hid: Optional[int] = None
    if hid:
        members = await list_household_members(conn, int(hid))
        if len(members) > 1:
            solo_hid = await leave_household(conn, uid)
        else:
            solo_hid = int(hid)

    existing_tables_rows = await conn.execute_fetchall(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )
    existing_tables = [str(r["name"]) for r in existing_tables_rows]

    # Clean up Desk link tokens keyed by desk_user_id before wiping desk_links
    if "desk_links" in existing_tables and "desk_link_tokens" in existing_tables:
        dl_row = await (
            await conn.execute("SELECT desk_user_id FROM desk_links WHERE user_id = ?", (uid,))
        ).fetchone()
        if dl_row and dl_row["desk_user_id"]:
            await conn.execute(
                "DELETE FROM desk_link_tokens WHERE desk_user_id = ? OR consumed_by_user_id = ?",
                (str(dl_row["desk_user_id"]), uid),
            )
        else:
            await conn.execute("DELETE FROM desk_link_tokens WHERE consumed_by_user_id = ?", (uid,))

    # Handle child tables before parents safely
    for tbl in reversed(existing_tables):
        if tbl in {"users", "households"}:
            continue
        cols_rows = await conn.execute_fetchall(f'PRAGMA table_info("{tbl}")')
        col_names = {str(c["name"]) for c in cols_rows}
        if "user_id" in col_names:
            await conn.execute(f'DELETE FROM "{tbl}" WHERE user_id = ?', (uid,))
        if solo_hid is not None and "household_id" in col_names:
            await conn.execute(f'DELETE FROM "{tbl}" WHERE household_id = ?', (solo_hid,))
        if "created_by_user_id" in col_names:
            await conn.execute(f'DELETE FROM "{tbl}" WHERE created_by_user_id = ?', (uid,))
        if "from_user_id" in col_names:
            await conn.execute(f'DELETE FROM "{tbl}" WHERE from_user_id = ?', (uid,))

    if solo_hid is not None and "households" in existing_tables:
        await conn.execute("DELETE FROM households WHERE id = ?", (solo_hid,))
    await conn.execute("DELETE FROM users WHERE id = ?", (uid,))
    await conn.commit()
    return True


from db.repos.day_plan_repo import (  # noqa: F401
    add_day_plan_item,
    delete_day_plan_item,
    get_day_plan,
    get_day_plan_item,
    list_day_plan_items,
    mark_day_plan_item_done,
    mark_day_plan_items_synced,
    mark_day_plan_morning_sent,
    update_day_plan_item_title,
    upsert_day_plan,
)

from db.repos.pantry_repo import (  # noqa: F401
    _OAT_MILK_EXCLUDE_WORDS,
    _OAT_MILK_INCLUDE_WORDS,
    _PANTRY_EXACT_SYNONYMS,
    _pantry_canonical_merge_group,
    _pantry_from_base,
    _pantry_token_signature,
    _pantry_unit_base,
    create_pantry_item,
    delete_pantry_item,
    find_and_delete_pantry_item_by_name,
    find_pantry_item_by_name,
    list_pantry_items,
    pantry_expiring,
    restore_pantry_item,
    update_pantry_item,
    update_pantry_item_name,
    upsert_pantry_item_merged,
    upsert_pantry_item_with_meta,
)

# --- Бытовая химия и расходники (supplies) ---


async def ensure_supplies(conn: aiosqlite.Connection, user_id: int) -> None:
    """Создать базовый список бытовой химии и расходников для дома/пользователя."""
    uid = int(user_id)
    hid, shared = await _household_sharing_state(conn, uid, "share_supplies")
    await conn.execute(
        "UPDATE supplies SET household_id = ? WHERE user_id = ? AND household_id IS NULL",
        (hid, uid),
    )
    if shared:
        cursor = await conn.execute(
            "SELECT COUNT(*) AS cnt FROM supplies WHERE household_id = ? OR user_id = ?",
            (hid, uid),
        )
    else:
        cursor = await conn.execute(
            "SELECT COUNT(*) AS cnt FROM supplies WHERE user_id = ?", (uid,)
        )
    row = await cursor.fetchone()
    if row and row["cnt"] > 0:
        await conn.commit()
        return
    now = utc_now_str()
    defaults = [
        ("Мусорные пакеты", "расходники"),
        ("Средство для посуды", "бытовая химия"),
        ("Средство для пола", "бытовая химия"),
        ("Средство для унитаза", "бытовая химия"),
        ("Губки/тряпки", "расходники"),
    ]
    for name, category in defaults:
        await conn.execute(
            """
            INSERT INTO supplies (user_id, household_id, name, category, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'full', ?, ?)
            """,
            (uid, hid, name, category, now, now),
        )
    await conn.commit()


async def list_supplies(conn: aiosqlite.Connection, user_id: int) -> List[Dict[str, Any]]:
    """Вернуть все записи по бытовой химии и расходникам пользователя (или дома)."""
    uid = int(user_id)
    hid, shared = await _household_sharing_state(conn, uid, "share_supplies")
    await conn.execute(
        "UPDATE supplies SET household_id = ? WHERE user_id = ? AND household_id IS NULL",
        (hid, uid),
    )
    await conn.commit()
    if shared:
        rows = rows_to_dicts(
            await conn.execute_fetchall(
                """
                SELECT * FROM supplies
                WHERE household_id = ? OR user_id = ?
                ORDER BY datetime(updated_at) DESC, id DESC
                """,
                (hid, uid),
            )
        )
        dedup: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            k = str(r.get("name") or "").strip().casefold()
            if k and k not in dedup:
                dedup[k] = r
        return sorted(dedup.values(), key=lambda x: str(x.get("name") or "").casefold())
    rows = rows_to_dicts(
        await conn.execute_fetchall(
            """
            SELECT * FROM supplies
            WHERE user_id = ?
            ORDER BY name
            """,
            (uid,),
        )
    )
    return rows


async def get_supply_by_id(
    conn: aiosqlite.Connection, user_id: int, supply_id: int
) -> Optional[Dict[str, Any]]:
    uid = int(user_id)
    hid, shared = await _household_sharing_state(conn, uid, "share_supplies")
    if shared:
        cur = await conn.execute(
            "SELECT * FROM supplies WHERE id = ? AND (household_id = ? OR user_id = ?)",
            (int(supply_id), hid, uid),
        )
    else:
        cur = await conn.execute(
            "SELECT * FROM supplies WHERE id = ? AND user_id = ?",
            (int(supply_id), uid),
        )
    row = await cur.fetchone()
    return row_to_dict(row) if row else None


async def _resolve_actor_name(
    conn: aiosqlite.Connection, user_id: int, actor_name: str = ""
) -> str:
    clean_actor = str(actor_name or "").strip()
    if clean_actor:
        return clean_actor
    u = await get_user(conn, int(user_id))
    return str(row_to_dict(u).get("name") or "") if u else ""


async def update_supply_status(
    conn: aiosqlite.Connection,
    user_id: int,
    supply_id: int,
    status: str,
    *,
    actor_name: str = "",
) -> Optional[Dict[str, Any]]:
    """Обновить статус конкретного расходника (full/low/empty) с атрибуцией автора."""
    uid = int(user_id)
    item = await get_supply_by_id(conn, uid, supply_id)
    if not item:
        return None
    clean_actor = await _resolve_actor_name(conn, uid, actor_name)
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE supplies
        SET status = ?, updated_by_user_id = ?, updated_by_name = ?, updated_at = ?
        WHERE id = ?
        """,
        (status, uid, clean_actor, now, int(supply_id)),
    )
    await conn.commit()
    return await get_supply_by_id(conn, uid, supply_id)


async def add_supply_item(
    conn: aiosqlite.Connection,
    user_id: int,
    name: str,
    category: str = "расходники",
) -> int:
    """Добавить новый расходник/бытовую химию в общий список дома."""
    uid = int(user_id)
    clean_name = str(name or "").strip()
    if not clean_name:
        return 0
    existing = await list_supplies(conn, uid)
    for row in existing:
        if str(row.get("name") or "").strip().casefold() == clean_name.casefold():
            return int(row["id"])
    hid = await get_or_create_household(conn, uid)
    actor_name = await _resolve_actor_name(conn, uid)
    now = utc_now_str()
    cur = await conn.execute(
        """
        INSERT INTO supplies (
            user_id, household_id, name, category, status,
            updated_by_user_id, updated_by_name, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, 'full', ?, ?, ?, ?)
        """,
        (uid, hid, clean_name, str(category or "расходники").strip(), uid, actor_name, now, now),
    )
    await conn.commit()
    return int(cur.lastrowid)


async def insert_receipt_photo(
    conn: aiosqlite.Connection,
    user_id: int,
    file_id: str,
) -> int:
    """Сохранить фото чека для будущего распознавания."""
    now = utc_now_str()
    cursor = await conn.execute(
        """
        INSERT INTO receipt_photos (user_id, file_id, created_at)
        VALUES (?, ?, ?)
        """,
        (user_id, file_id, now),
    )
    await conn.commit()
    return cursor.lastrowid


# --- Meds / vitamins ---


async def create_med(
    conn: aiosqlite.Connection,
    user_id: int,
    name: str,
    dose_text: str,
    schedule_type: str,
    times: str,
    days_of_week: str | None,
    notes: str = "",
) -> int:
    now = utc_now_str()
    cursor = await conn.execute(
        """
        INSERT INTO meds (user_id, name, dose_text, schedule_type, times, days_of_week, notes, active, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
        """,
        (user_id, name.strip(), dose_text.strip(), schedule_type, times, days_of_week, notes.strip(), now, now),
    )
    await conn.commit()
    return cursor.lastrowid


async def list_meds(conn: aiosqlite.Connection, user_id: int, active_only: bool = True) -> List[aiosqlite.Row]:
    if active_only:
        cursor = await conn.execute(
            "SELECT * FROM meds WHERE user_id = ? AND active = 1 ORDER BY id",
            (user_id,),
        )
    else:
        cursor = await conn.execute(
            "SELECT * FROM meds WHERE user_id = ? ORDER BY id",
            (user_id,),
        )
    return await cursor.fetchall()


async def get_med(conn: aiosqlite.Connection, med_id: int) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute("SELECT * FROM meds WHERE id = ?", (med_id,))
    return await cursor.fetchone()


async def set_med_active(conn: aiosqlite.Connection, med_id: int, active: bool) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE meds SET active = ?, updated_at = ? WHERE id = ?",
        (1 if active else 0, now, med_id),
    )
    await conn.commit()


async def update_med_times(
    conn: aiosqlite.Connection,
    med_id: int,
    schedule_type: str,
    times: str,
) -> None:
    """Обновить тип расписания и часы приёма для курса витаминов/лекарств."""
    now = utc_now_str()
    await conn.execute(
        "UPDATE meds SET schedule_type = ?, times = ?, updated_at = ? WHERE id = ?",
        (schedule_type, times, now, med_id),
    )
    await conn.commit()


async def insert_med_log(
    conn: aiosqlite.Connection,
    user_id: int,
    med_id: int,
    plan_date: str,
    planned_time: str,
) -> int:
    now = utc_now_str()
    cursor = await conn.execute(
        """
        INSERT INTO med_logs (user_id, med_id, taken_at, plan_date, planned_time, created_at, updated_at)
        VALUES (?, ?, NULL, ?, ?, ?, ?)
        """,
        (user_id, med_id, plan_date, planned_time, now, now),
    )
    await conn.commit()
    return cursor.lastrowid


async def get_med_log_by_key(
    conn: aiosqlite.Connection,
    user_id: int,
    med_id: int,
    plan_date: str,
    planned_time: str,
) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute(
        """
        SELECT * FROM med_logs
        WHERE user_id = ? AND med_id = ? AND plan_date = ? AND planned_time = ?
        """,
        (user_id, med_id, plan_date, planned_time),
    )
    return await cursor.fetchone()


async def get_med_log(conn: aiosqlite.Connection, log_id: int) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute("SELECT * FROM med_logs WHERE id = ?", (log_id,))
    return await cursor.fetchone()


async def set_med_taken(conn: aiosqlite.Connection, log_id: int, taken_at: str | None = None) -> None:
    now = utc_now_str()
    taken = taken_at or now
    await conn.execute(
        "UPDATE med_logs SET taken_at = ?, updated_at = ? WHERE id = ?",
        (taken, now, log_id),
    )
    await conn.commit()


async def meds_stats_for_date(
    conn: aiosqlite.Connection, user_id: int, plan_date: str
) -> tuple[int, int]:
    cursor = await conn.execute(
        """
        SELECT
          COUNT(*) as total,
          SUM(CASE WHEN taken_at IS NOT NULL THEN 1 ELSE 0 END) as taken
        FROM med_logs
        WHERE user_id = ? AND plan_date = ?
        """,
        (user_id, plan_date),
    )
    row = await cursor.fetchone()
    if not row:
        return 0, 0
    total = row["total"] or 0
    taken = row["taken"] or 0
    return total, taken


async def list_med_logs_for_date(
    conn: aiosqlite.Connection, user_id: int, plan_date: str
) -> List[aiosqlite.Row]:
    """
    Вернуть все напоминания по таблеткам/витаминам на выбранную дату
    вместе с названиями курсов.
    """
    cursor = await conn.execute(
        """
        SELECT l.*, m.name, m.dose_text
        FROM med_logs l
        JOIN meds m ON m.id = l.med_id
        WHERE l.user_id = ? AND l.plan_date = ?
        ORDER BY l.planned_time
        """,
        (user_id, plan_date),
    )
    return await cursor.fetchall()


def get_user_equipment(user: Any) -> List[str]:
    """Извлечь список домашнего инвентаря пользователя из users.equipment_json."""
    d = row_to_dict(user) if not isinstance(user, dict) else user
    raw = d.get("equipment_json")
    if isinstance(raw, list):
        items = raw
    else:
        try:
            parsed = json.loads(raw or "[]")
            items = parsed if isinstance(parsed, list) else []
        except Exception:
            items = []
    out: List[str] = []
    seen: set[str] = set()
    for item in items:
        key = str(item or "").strip()
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


async def update_user_body(
    conn: aiosqlite.Connection,
    user_id: int,
    height_cm: float | None = None,
    weight_goal: str | None = None,
    weight_target: float | None = None,
    *,
    age_years: int | None = None,
    sex: str | None = None,
    activity_level: str | None = None,
    equipment: List[str] | None = None,
    custom_kcal_target: int | None = None,
) -> None:
    now = utc_now_str()
    fields = []
    values = []
    if height_cm is not None:
        fields.append("height_cm = ?")
        values.append(height_cm)
    if weight_goal is not None:
        fields.append("weight_goal = ?")
        values.append(weight_goal)
    if weight_target is not None:
        fields.append("weight_target = ?")
        values.append(weight_target)
    if age_years is not None:
        fields.append("age_years = ?")
        values.append(max(0, int(age_years)))
    if sex is not None:
        fields.append("sex = ?")
        values.append(str(sex).strip().lower())
    if activity_level is not None:
        fields.append("activity_level = ?")
        values.append(str(activity_level).strip().lower())
    if equipment is not None:
        clean_eq = [str(e).strip() for e in equipment if str(e).strip()]
        fields.append("equipment_json = ?")
        values.append(json.dumps(list(dict.fromkeys(clean_eq)), ensure_ascii=False))
    if custom_kcal_target is not None:
        fields.append("custom_kcal_target = ?")
        values.append(max(0, int(custom_kcal_target)))
    if not fields:
        return
    fields.append("updated_at = ?")
    values.append(now)
    values.append(user_id)
    sql = f"UPDATE users SET {', '.join(fields)} WHERE id = ?"
    await conn.execute(sql, tuple(values))
    await conn.commit()


async def update_user_coach_settings(
    conn: aiosqlite.Connection,
    user_id: int,
    *,
    weight_goal: str | None = None,
    coach_mode: str | None = None,
    nutrition_checkin_enabled: bool | int | None = None,
    nutrition_checkin_last_date: str | None = None,
) -> None:
    """Обновить цель и настройки стиля коуча / вечернего разбора питания."""
    now = utc_now_str()
    fields = []
    values: list[Any] = []
    if weight_goal is not None:
        g = str(weight_goal).strip().lower()
        if g == "maintain":
            g = "keep"
        if g in {"loss", "recomp", "keep", "gain", "mindful"}:
            fields.append("weight_goal = ?")
            values.append(g)
    if coach_mode is not None:
        m = str(coach_mode).strip().lower()
        if m in {"gentle", "balanced", "strict"}:
            fields.append("coach_mode = ?")
            values.append(m)
    if nutrition_checkin_enabled is not None:
        fields.append("nutrition_checkin_enabled = ?")
        values.append(1 if nutrition_checkin_enabled else 0)
    if nutrition_checkin_last_date is not None:
        fields.append("nutrition_checkin_last_date = ?")
        values.append(str(nutrition_checkin_last_date).strip())
    if not fields:
        return
    fields.append("updated_at = ?")
    values.append(now)
    values.append(int(user_id))
    await conn.execute(f"UPDATE users SET {', '.join(fields)} WHERE id = ?", tuple(values))
    await conn.commit()


async def set_user_pause(
    conn: aiosqlite.Connection, user_id: int, pause_until: str
) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET pause_until = ?, updated_at = ? WHERE id = ?",
        (pause_until, now, user_id),
    )
    await conn.commit()


async def clear_user_pause(conn: aiosqlite.Connection, user_id: int) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET pause_until = NULL, updated_at = ? WHERE id = ?",
        (now, user_id),
    )
    await conn.commit()


async def set_quiet_mode(conn: aiosqlite.Connection, user_id: int, enabled: bool) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET quiet_mode = ?, updated_at = ? WHERE id = ?",
        (1 if enabled else 0, now, user_id),
    )
    await conn.commit()


async def update_focus_strikes(conn: aiosqlite.Connection, user_id: int, delta: int) -> int:
    now = utc_now_str()
    cursor = await conn.execute(
        "SELECT focus_strikes FROM users WHERE id = ?", (user_id,)
    )
    row = await cursor.fetchone()
    current = row["focus_strikes"] if row and row["focus_strikes"] is not None else 0
    new_val = max(0, current + delta)
    await conn.execute(
        "UPDATE users SET focus_strikes = ?, updated_at = ? WHERE id = ?",
        (new_val, now, user_id),
    )
    await conn.commit()
    return new_val


async def set_focus_cooldown(conn: aiosqlite.Connection, user_id: int, until_ts: str | None) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET focus_cooldown_until = ?, updated_at = ? WHERE id = ?",
        (until_ts, now, user_id),
    )
    await conn.commit()


async def toggle_adhd(conn: aiosqlite.Connection, user_id: int, enabled: bool) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET adhd_mode = ?, updated_at = ? WHERE id = ?",
        (1 if enabled else 0, now, user_id),
    )
    await conn.commit()


async def update_weight_prompt(conn: aiosqlite.Connection, user_id: int, date_str: str) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET last_weight_prompt = ?, updated_at = ? WHERE id = ?",
        (date_str, now, user_id),
    )
    await conn.commit()


async def update_care_date(conn: aiosqlite.Connection, user_id: int, column: str, date_str: str) -> None:
    now = utc_now_str()
    await conn.execute(
        f"UPDATE users SET {column} = ?, updated_at = ? WHERE id = ?",
        (date_str, now, user_id),
    )
    await conn.commit()


async def list_routines(conn: aiosqlite.Connection) -> List[aiosqlite.Row]:
    cursor = await conn.execute("SELECT * FROM routines ORDER BY id")
    return await cursor.fetchall()


async def get_routine_by_key(
    conn: aiosqlite.Connection, routine_key: str
) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM routines WHERE routine_key = ?", (routine_key,)
    )
    return await cursor.fetchone()


async def get_routine_by_id(
    conn: aiosqlite.Connection, routine_id: int
) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM routines WHERE id = ?", (routine_id,)
    )
    return await cursor.fetchone()


async def get_routine_items(
    conn: aiosqlite.Connection, routine_id: int
) -> List[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM routine_items WHERE routine_id = ? ORDER BY sort_order",
        (routine_id,),
    )
    return await cursor.fetchall()


# --- routine_steps: пользовательские шаги рутин ---


async def ensure_routine_steps(conn: aiosqlite.Connection, user_id: int) -> None:
    """Создать пользовательские шаги рутины из шаблонов, если их ещё нет."""
    cursor = await conn.execute(
        "SELECT COUNT(*) as cnt FROM routine_steps WHERE user_id = ?", (user_id,)
    )
    row = await cursor.fetchone()
    if row and row["cnt"] > 0:
        await _migrate_routine_steps(conn, user_id)
        return
    routines = await list_routines(conn)
    now = utc_now_str()
    for routine in routines:
        routine_type = routine["routine_key"]
        items = await get_routine_items(conn, routine["id"])
        order = 1
        for item in items:
            title = item["title"]
            await conn.execute(
                """
                INSERT INTO routine_steps
                (user_id, routine_type, title, order_index, points, is_active, trigger_after_step_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, 1, 1, NULL, ?, ?)
                """,
                (user_id, routine_type, title, order, now, now),
            )
            order += 1
    await conn.commit()
    await _migrate_routine_steps(conn, user_id)


async def list_routine_steps_for_routine(
    conn: aiosqlite.Connection, user_id: int, routine_id: int, include_inactive: bool = False
) -> List[aiosqlite.Row]:
    """Вернуть шаги рутины для пользователя (с учётом активности и порядка)."""
    await ensure_routine_steps(conn, user_id)
    routine = await get_routine_by_id(conn, routine_id)
    if not routine:
        return []
    routine_type = routine["routine_key"]
    if include_inactive:
        cursor = await conn.execute(
            """
            SELECT * FROM routine_steps
            WHERE user_id = ? AND routine_type = ?
            ORDER BY order_index, id
            """,
            (user_id, routine_type),
        )
    else:
        cursor = await conn.execute(
            """
            SELECT * FROM routine_steps
            WHERE user_id = ? AND routine_type = ? AND is_active = 1
            ORDER BY order_index, id
            """,
            (user_id, routine_type),
        )
    return await cursor.fetchall()


async def _migrate_routine_steps(conn: aiosqlite.Connection, user_id: int) -> None:
    """
    Лёгкая миграция пользовательских шагов рутин:
    - правим устаревшие формулировки (без удаления пользовательских пунктов);
    - добавляем недостающие базовые пункты (идемпотентно).
    """
    now = utc_now_str()
    recommended: dict[str, list[str]] = {
        "morning": [
            "Стакан воды (можно прямо у кровати)",
            "Умыться и почистить зубы",
            "Заправить кровать и открыть окно на 2–5 минут",
            "Зарядка 2–5 минут (шея/плечи/спина)",
            "Завтрак/перекус (без идеала, просто чтобы было топливо)",
            "Выбери 1 главное дело на сегодня (остальное — бонус)",
            "Проверь, что с собой ключи/телефон/карта (и зарядка, если нужно)",
        ],
        "day": [
            "Поесть нормально (хоть на 10 минут, без идеала)",
            "Стакан воды",
            "Чуть подвигаться: 10–15 минут на улице или пройтись по дому",
            "Один маленький шаг по главному делу (5–10 минут)",
            "Мини‑порядок 2 минуты (стол/раковина/мусор)",
        ],
        "evening": [
            "Лёгкий ужин/перекус (чтобы не ложиться на пустой желудок)",
            "Гигиена: умыться и зубы",
            "5 минут на дом: посуда/поверхность/мусор",
            "Собрать на завтра: ключи/зарядка/документы",
            "Тёплый душ или растяжка 3 минуты (снять напряжение)",
            "Проветрить комнату перед сном",
        ],
    }

    replacements: list[tuple[str, str]] = [
        ("Выпить воды", "Стакан воды (можно прямо у кровати)"),
        ("Заправить кровать и открыть окно", "Заправить кровать и открыть окно на 2–5 минут"),
        ("Съесть что-то простое (хотя бы 5 минут)", "Завтрак/перекус (без идеала, просто чтобы было топливо)"),
        ("Позавтракать чем угодно, не кофе", "Завтрак/перекус (без идеала, просто чтобы было топливо)"),
        ("Проверь, что есть чистые вещи на день", "Проверь, что с собой ключи/телефон/карта (и зарядка, если нужно)"),
        ("Проверь, что с собой ключи/кошелёк/телефон (и зарядка, если нужно)", "Проверь, что с собой ключи/телефон/карта (и зарядка, если нужно)"),
        ("Пообедать без фастфуда", "Поесть нормально (хоть на 10 минут, без идеала)"),
        ("Выйти на улицу хотя бы на 15 минут", "Чуть подвигаться: 10–15 минут на улице или пройтись по дому"),
        ("Разобрать посуду/кружки со стола", "Мини‑порядок 2 минуты (стол/раковина/мусор)"),
        ("Короткий душ и гигиена", "Гигиена: умыться и зубы"),
        ("Помыть посуду", "5 минут на дом: посуда/поверхность/мусор"),
        ("Подготовить одежду на завтра", "Собрать на завтра: ключи/зарядка/документы"),
        ("Сложить вещи по местам", "Собрать на завтра: ключи/зарядка/документы"),
    ]

    for routine_type in ("morning", "day", "evening"):
        for old, new in replacements:
            await conn.execute(
                """
                UPDATE routine_steps
                SET title = ?, updated_at = ?
                WHERE user_id = ? AND routine_type = ? AND title = ?
                """,
                (new, now, user_id, routine_type, old),
            )

        existing_rows = await conn.execute_fetchall(
            "SELECT title, order_index FROM routine_steps WHERE user_id = ? AND routine_type = ?",
            (user_id, routine_type),
        )
        existing_titles = {row["title"] for row in existing_rows}
        order_index = max([row["order_index"] for row in existing_rows], default=0)
        for title in recommended.get(routine_type, []):
            if title in existing_titles:
                continue
            order_index += 1
            await conn.execute(
                """
                INSERT INTO routine_steps
                (user_id, routine_type, title, order_index, points, is_active, trigger_after_step_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, 1, 1, NULL, ?, ?)
                """,
                (user_id, routine_type, title, order_index, now, now),
            )

    await conn.commit()


async def toggle_routine_step(
    conn: aiosqlite.Connection, user_id: int, step_id: int
) -> None:
    """Включить/выключить шаг рутины."""
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE routine_steps
        SET is_active = CASE WHEN is_active = 1 THEN 0 ELSE 1 END,
            updated_at = ?
        WHERE id = ? AND user_id = ?
        """,
        (now, step_id, user_id),
    )
    await conn.commit()


async def update_routine_step_title(
    conn: aiosqlite.Connection, user_id: int, step_id: int, title: str
) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE routine_steps SET title = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (title.strip(), now, step_id, user_id),
    )
    await conn.commit()


async def add_routine_step(
    conn: aiosqlite.Connection,
    user_id: int,
    routine_type: str,
    title: str,
    after_step_id: Optional[int] = None,
    points: int = 1,
) -> int:
    """Добавить шаг в конец рутины или после указанного шага."""
    await ensure_routine_steps(conn, user_id)
    cursor = await conn.execute(
        "SELECT MAX(order_index) as mx FROM routine_steps WHERE user_id = ? AND routine_type = ?",
        (user_id, routine_type),
    )
    row = await cursor.fetchone()
    order_index = (row["mx"] or 0) + 1
    now = utc_now_str()
    cursor = await conn.execute(
        """
        INSERT INTO routine_steps
        (user_id, routine_type, title, order_index, points, is_active, trigger_after_step_id, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)
        """,
        (user_id, routine_type, title.strip(), order_index, points, after_step_id, now, now),
    )
    await conn.commit()
    return cursor.lastrowid


async def set_routine_step_trigger(
    conn: aiosqlite.Connection,
    user_id: int,
    step_id: int,
    trigger_after_step_id: Optional[int],
) -> None:
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE routine_steps
        SET trigger_after_step_id = ?, updated_at = ?
        WHERE id = ? AND user_id = ?
        """,
        (trigger_after_step_id, now, step_id, user_id),
    )
    await conn.commit()


async def get_routine_by_step(
    conn: aiosqlite.Connection, user_id: int, step_id: int
) -> Optional[Dict[str, Any]]:
    cursor = await conn.execute(
        """
        SELECT rs.*, r.id as routine_id
        FROM routine_steps rs
        JOIN routines r ON r.routine_key = rs.routine_type
        WHERE rs.user_id = ? AND rs.id = ?
        """,
        (user_id, step_id),
    )
    row = await cursor.fetchone()
    return dict(row) if row else None


async def ensure_user_routines(conn: aiosqlite.Connection, user_id: int) -> None:
    routines = await list_routines(conn)
    for routine in routines:
        cursor = await conn.execute(
            "SELECT id FROM user_routines WHERE user_id = ? AND routine_id = ?",
            (user_id, routine["id"]),
        )
        exists = await cursor.fetchone()
        if exists:
            continue
        await conn.execute(
            """
            INSERT INTO user_routines (user_id, routine_id, reminder_time, last_sent_date)
            VALUES (?, ?, ?, NULL)
            """,
            (user_id, routine["id"], routine["default_time"]),
        )
    await conn.commit()


async def list_user_routines(
    conn: aiosqlite.Connection, user_id: int
) -> List[aiosqlite.Row]:
    cursor = await conn.execute(
        """
        SELECT ur.*, r.title, r.routine_key
        FROM user_routines ur
        JOIN routines r ON r.id = ur.routine_id
        WHERE ur.user_id = ?
        ORDER BY r.id
        """,
        (user_id,),
    )
    return await cursor.fetchall()


async def get_user_routine(
    conn: aiosqlite.Connection, user_id: int, routine_id: int
) -> Optional[aiosqlite.Row]:
    """Return user's routine settings with joined routine meta."""
    cursor = await conn.execute(
        """
        SELECT ur.*, r.title, r.routine_key, r.default_time
        FROM user_routines ur
        JOIN routines r ON r.id = ur.routine_id
        WHERE ur.user_id = ? AND ur.routine_id = ?
        """,
        (user_id, routine_id),
    )
    return await cursor.fetchone()


async def update_user_routine_time(
    conn: aiosqlite.Connection, user_id: int, routine_key: str, hhmm: str
) -> None:
    """Update reminder time for a specific routine of user by routine_key."""
    routine = await get_routine_by_key(conn, routine_key)
    if not routine:
        return
    await conn.execute(
        """
        UPDATE user_routines
        SET reminder_time = ?
        WHERE user_id = ? AND routine_id = ?
        """,
        (hhmm, user_id, routine["id"]),
    )
    await conn.commit()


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


async def get_custom_reminder(conn: aiosqlite.Connection, user_id: int, reminder_id: int) -> Optional[aiosqlite.Row]:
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
    rows = rows_to_dicts(await list_custom_reminders(conn, user_id))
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


# Regular home tasks (полотенца, постель и т.д.)
async def ensure_regular_tasks(
    conn: aiosqlite.Connection, user_id: int, local_date: Optional[str] = None
) -> None:
    """Seed default home tasks with zones/points if none exist."""
    uid = int(user_id)
    hid, shared = await _household_sharing_state(conn, uid, "share_home_tasks")
    await conn.execute(
        "UPDATE regular_tasks SET household_id = ? WHERE user_id = ? AND household_id IS NULL",
        (hid, uid),
    )
    if shared:
        cursor = await conn.execute(
            "SELECT COUNT(*) as cnt FROM regular_tasks WHERE (household_id = ? OR user_id = ?) AND (is_active IS NULL OR is_active=1)",
            (hid, uid),
        )
    else:
        cursor = await conn.execute(
            "SELECT COUNT(*) as cnt FROM regular_tasks WHERE user_id = ? AND (is_active IS NULL OR is_active=1)",
            (uid,),
        )
    row = await cursor.fetchone()
    if row and row["cnt"] > 0:
        await conn.commit()
        return
    today = local_date or datetime.date.today().isoformat()
    now = utc_now_str()
    defaults = [
        ("Полотенца", 7, "bathroom", 3),
        ("Полы/пылесос", 7, "hallway", 3),
        ("Ванна/раковина/унитаз", 7, "bathroom", 3),
        ("Проверить холодильник", 7, "fridge", 3),
        ("Стол/поверхности на кухне", 7, "kitchen", 3),
        ("Постельное бельё", 14, "bedroom", 3),
        ("Генерально помыть холодильник", 30, "fridge", 5),
        ("Прожиг стиралки", 30, "laundry", 5),
        ("Плинтусы/ручки/выключатели", 30, "misc", 4),
        ("Уборка труднодоступных мест", 30, "misc", 4),
        ("Фильтр стиралки/пылесоса", 90, "laundry", 5),
        ("Разобрать аптечку", 90, "misc", 5),
        ("Разобрать хаос-угол", 90, "misc", 4),
    ]
    for title, freq, zone, points in defaults:
        next_due = datetime.date.fromisoformat(today) + datetime.timedelta(days=freq)
        await conn.execute(
            """
            INSERT INTO regular_tasks (
                user_id, household_id, title, frequency_days, zone, points, is_active,
                last_done_date, next_due_date, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, 1, NULL, ?, ?, ?)
            """,
            (uid, hid, title, freq, zone, points, next_due.isoformat(), now, now),
        )
    await conn.commit()


async def list_regular_tasks(
    conn: aiosqlite.Connection,
    user_id: int,
    due_only: bool = False,
    local_date: Optional[str] = None,
    due_in_days: Optional[int] = None,
    include_inactive: bool = False,
) -> List[Dict[str, Any]]:
    uid = int(user_id)
    hid, shared = await _household_sharing_state(conn, uid, "share_home_tasks")
    await conn.execute(
        "UPDATE regular_tasks SET household_id = ? WHERE user_id = ? AND household_id IS NULL",
        (hid, uid),
    )
    await conn.commit()

    conditions = ["(household_id = ? OR user_id = ?)" if shared else "user_id = ?"]
    params: list[Any] = [hid, uid] if shared else [uid]
    if not include_inactive:
        conditions.append("(is_active IS NULL OR is_active=1)")
    where_clause = " AND ".join(conditions)
    raw_rows = rows_to_dicts(
        await conn.execute_fetchall(
            f"SELECT * FROM regular_tasks WHERE {where_clause} ORDER BY id ASC",
            params,
        )
    )
    if shared:
        best_by_title: Dict[str, Dict[str, Any]] = {}
        for r in raw_rows:
            k = str(r.get("title") or "").strip().casefold()
            if not k:
                continue
            prev = best_by_title.get(k)
            if prev is None:
                best_by_title[k] = r
            else:
                r_key = (str(r.get("last_done_date") or ""), str(r.get("updated_at") or ""), int(r["id"]))
                p_key = (str(prev.get("last_done_date") or ""), str(prev.get("updated_at") or ""), int(prev["id"]))
                if r_key > p_key:
                    best_by_title[k] = r
        rows = list(best_by_title.values())
    else:
        rows = raw_rows

    if (due_only or due_in_days is not None) and local_date:
        base_dt = datetime.date.fromisoformat(local_date)
        max_dt = (
            base_dt
            if due_only and due_in_days is None
            else (
                base_dt + datetime.timedelta(days=int(due_in_days))
                if due_in_days is not None
                else None
            )
        )
        filtered = []
        for r in rows:
            nd = str(r.get("next_due_date") or "").strip()
            if not nd:
                continue
            try:
                nd_dt = datetime.date.fromisoformat(nd[:10])
            except Exception:
                continue
            if due_only and due_in_days is None and nd_dt <= base_dt:
                filtered.append(r)
            elif max_dt is not None and nd_dt <= max_dt:
                filtered.append(r)
        rows = filtered

    rows.sort(key=lambda r: (str(r.get("next_due_date") or "9999-12-31"), int(r["id"])))
    return rows


async def next_regular_task_date(
    conn: aiosqlite.Connection, user_id: int
) -> Optional[str]:
    tasks = await list_regular_tasks(conn, user_id, include_inactive=False)
    dates = [str(t.get("next_due_date") or "") for t in tasks if t.get("next_due_date")]
    return min(dates) if dates else None


async def mark_regular_done(
    conn: aiosqlite.Connection,
    user_id: int,
    task_id: int,
    done_date: str,
    *,
    actor_name: str = "",
) -> Optional[Dict[str, Any]]:
    uid = int(user_id)
    hid, shared = await _household_sharing_state(conn, uid, "share_home_tasks")
    where = "id = ? AND (user_id = ? OR household_id = ?)" if shared else "id = ? AND user_id = ?"
    params: tuple[Any, ...] = (int(task_id), uid, hid) if shared else (int(task_id), uid)
    cursor = await conn.execute(f"SELECT * FROM regular_tasks WHERE {where}", params)
    row = await cursor.fetchone()
    if not row:
        return None
    freq = row["frequency_days"] or 7
    next_due = calc_next_due(done_date, freq)
    clean_actor = await _resolve_actor_name(conn, uid, actor_name)
    now = utc_now_str()
    await conn.execute(
        f"""
        UPDATE regular_tasks
        SET last_done_date = ?, next_due_date = ?,
            last_done_by_user_id = ?, last_done_by_name = ?, updated_at = ?
        WHERE {where}
        """,
        (done_date, next_due, uid, clean_actor, now, *params),
    )
    await conn.commit()
    cur2 = await conn.execute("SELECT * FROM regular_tasks WHERE id = ?", (int(task_id),))
    res = await cur2.fetchone()
    return row_to_dict(res) if res else None


async def postpone_regular_task(
    conn: aiosqlite.Connection, user_id: int, task_id: int, days: int = 1
) -> None:
    uid = int(user_id)
    hid, shared = await _household_sharing_state(conn, uid, "share_home_tasks")
    where = "id = ? AND (user_id = ? OR household_id = ?)" if shared else "id = ? AND user_id = ?"
    params: tuple[Any, ...] = (int(task_id), uid, hid) if shared else (int(task_id), uid)
    now = utc_now_str()
    cursor = await conn.execute(f"SELECT next_due_date FROM regular_tasks WHERE {where}", params)
    row = await cursor.fetchone()
    if not row:
        return
    current_due = row["next_due_date"] if row["next_due_date"] else datetime.date.today().isoformat()
    new_due = calc_next_due(current_due, days)
    await conn.execute(
        f"""
        UPDATE regular_tasks
        SET next_due_date = ?, updated_at = ?
        WHERE {where} AND (is_active IS NULL OR is_active=1)
        """,
        (new_due, now, *params),
    )
    await conn.commit()


async def set_regular_frequency(
    conn: aiosqlite.Connection, user_id: int, task_id: int, frequency_days: int
) -> None:
    uid = int(user_id)
    hid, shared = await _household_sharing_state(conn, uid, "share_home_tasks")
    where = "id = ? AND (user_id = ? OR household_id = ?)" if shared else "id = ? AND user_id = ?"
    params: tuple[Any, ...] = (int(task_id), uid, hid) if shared else (int(task_id), uid)
    freq = max(1, frequency_days)
    now = utc_now_str()
    await conn.execute(
        f"""
        UPDATE regular_tasks
        SET frequency_days = ?, next_due_date = date(coalesce(last_done_date, next_due_date), '+' || ? || ' day'), updated_at = ?
        WHERE {where} AND (is_active IS NULL OR is_active=1)
        """,
        (freq, freq, now, *params),
    )
    await conn.commit()


async def list_regular_tasks_done_on_date(
    conn: aiosqlite.Connection, user_id: int, done_date: str
) -> List[Dict[str, Any]]:
    uid = int(user_id)
    hid, shared = await _household_sharing_state(conn, uid, "share_home_tasks")
    if shared:
        return rows_to_dicts(
            await conn.execute_fetchall(
                """
                SELECT * FROM regular_tasks
                WHERE (household_id = ? OR user_id = ?) AND last_done_date = ? AND (is_active IS NULL OR is_active=1)
                ORDER BY id
                """,
                (hid, uid, done_date),
            )
        )
    return rows_to_dicts(
        await conn.execute_fetchall(
            """
            SELECT * FROM regular_tasks
            WHERE user_id = ? AND last_done_date = ? AND (is_active IS NULL OR is_active=1)
            ORDER BY id
            """,
            (uid, done_date),
        )
    )


async def list_regular_tasks_done_in_range(
    conn: aiosqlite.Connection, household_id: int, start_date: str, end_date: str
) -> List[Dict[str, Any]]:
    return rows_to_dicts(
        await conn.execute_fetchall(
            """
            SELECT * FROM regular_tasks
            WHERE household_id = ? AND last_done_date >= ? AND last_done_date <= ?
              AND (is_active IS NULL OR is_active=1)
            ORDER BY last_done_date DESC, id DESC
            """,
            (int(household_id), start_date, end_date),
        )
    )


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


from db.repos.weights_repo import (  # noqa: F401
    add_weight,
    body_metrics_trend,
    custom_stats,
    deactivate_regular_task,
    get_latest_weight,
    has_karma_event_recent,
    has_karma_event_today,
    list_weights,
    merge_recent_weight_metrics,
    routine_stats,
    set_body_profile,
    upsert_regular_task,
    weight_trend,
)

from db.repos.wellness_repo import (  # noqa: F401
    add_expense,
    category_expense_sum,
    delete_expense,
    expenses_last_days,
    get_wellness,
    household_monthly_expenses_summary,
    monthly_expense_sum,
    update_expense_category,
    upsert_wellness,
)

# Budget limits
async def get_budget(conn: aiosqlite.Connection, user_id: int) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute("SELECT * FROM budgets WHERE user_id = ?", (user_id,))
    return await cursor.fetchone()


async def upsert_budget(
    conn: aiosqlite.Connection, user_id: int, monthly_limit: float, payday_day: int | None = None, food_budget: float | None = None
) -> None:
    now = utc_now_str()
    existing = await get_budget(conn, user_id)
    payday_val = payday_day if payday_day is not None else None
    food_val = food_budget if food_budget is not None else None
    if existing:
        cols = ["monthly_limit = ?"]
        params = [monthly_limit]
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
    conn: aiosqlite.Connection, user_id: int, date_from: str, date_to: str, categories: list[str] | None = None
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


async def set_routine_sent(
    conn: aiosqlite.Connection, user_id: int, routine_id: int, local_date: str
) -> None:
    await conn.execute(
        """
        UPDATE user_routines
        SET last_sent_date = ?
        WHERE user_id = ? AND routine_id = ?
        """,
        (local_date, user_id, routine_id),
    )
    await conn.commit()


async def ensure_user_tasks_for_date(
    conn: aiosqlite.Connection, user_id: int, routine_date: str
) -> None:
    """Ensure pending tasks exist for all routines for a given date."""
    routines = await list_user_routines(conn, user_id)
    now = utc_now_str()
    for routine in routines:
        existing = await conn.execute_fetchall(
            """
            SELECT id FROM user_tasks
            WHERE user_id = ? AND routine_id = ? AND routine_date = ?
            """,
            (user_id, routine["routine_id"], routine_date),
        )
        if existing:
            continue
        await conn.execute(
            """
            INSERT INTO user_tasks
            (user_id, routine_id, routine_date, status, note, created_at, updated_at)
            VALUES (?, ?, ?, ?, '', ?, ?)
            """,
            (user_id, routine["routine_id"], routine_date, "pending", now, now),
        )
    await conn.commit()


async def upsert_user_task(
    conn: aiosqlite.Connection,
    user_id: int,
    routine_id: int,
    routine_date: str,
    status: str,
    note: str = "",
) -> None:
    now = utc_now_str()
    existing = await conn.execute_fetchall(
        """
        SELECT id FROM user_tasks
        WHERE user_id = ? AND routine_id = ? AND routine_date = ?
        """,
        (user_id, routine_id, routine_date),
    )
    if existing:
        await conn.execute(
            """
            UPDATE user_tasks
            SET status = ?, note = ?, updated_at = ?
            WHERE user_id = ? AND routine_id = ? AND routine_date = ?
            """,
            (status, note, now, user_id, routine_id, routine_date),
        )
    else:
        await conn.execute(
            """
            INSERT INTO user_tasks
            (user_id, routine_id, routine_date, status, note, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, routine_id, routine_date, status, note, now, now),
        )
    await conn.commit()


async def get_tasks_for_day(
    conn: aiosqlite.Connection, user_id: int, routine_date: str
) -> List[aiosqlite.Row]:
    cursor = await conn.execute(
        """
        SELECT ut.*, r.title
        FROM user_tasks ut
        JOIN routines r ON r.id = ut.routine_id
        WHERE ut.user_id = ? AND ut.routine_date = ?
        ORDER BY ut.routine_id
        """,
        (user_id, routine_date),
    )
    return await cursor.fetchall()


async def get_user_task(conn: aiosqlite.Connection, user_id: int, routine_id: int, routine_date: str) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute(
        """
        SELECT * FROM user_tasks
        WHERE user_id = ? AND routine_id = ? AND routine_date = ?
        """,
        (user_id, routine_id, routine_date),
    )
    return await cursor.fetchone()


async def update_task_note(conn: aiosqlite.Connection, user_id: int, routine_id: int, routine_date: str, note: str) -> None:
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE user_tasks
        SET note = ?, updated_at = ?
        WHERE user_id = ? AND routine_id = ? AND routine_date = ?
        """,
        (note, now, user_id, routine_id, routine_date),
    )
    await conn.commit()


async def list_articles_by_category(
    conn: aiosqlite.Connection, category: str
) -> List[aiosqlite.Row]:
    cursor = await conn.execute(
        """
        SELECT * FROM knowledge_articles
        WHERE category = ?
        ORDER BY id
        """,
        (category,),
    )
    return await cursor.fetchall()


async def list_articles_by_tag(
    conn: aiosqlite.Connection, tag: str
) -> List[aiosqlite.Row]:
    like = f"%{tag}%"
    cursor = await conn.execute(
        """
        SELECT * FROM knowledge_articles
        WHERE tags LIKE ?
        ORDER BY id
        """,
        (like,),
    )
    return await cursor.fetchall()


async def get_article(
    conn: aiosqlite.Connection, article_id: int
) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM knowledge_articles WHERE id = ?", (article_id,)
    )
    return await cursor.fetchone()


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
            # handle feb, etc.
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
            (new_qty, now, row["id"])
        )
        await conn.commit()
        return row["id"]
    else:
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
    household_id = await get_or_create_household(conn, user_id)
    scope_sql, scope_params = _shopping_scope_clause(scope, household_id, user_id)
    cursor = await conn.execute(
        f"SELECT * FROM shopping_list WHERE is_bought = 1 AND {scope_sql}",
        scope_params,
    )
    rows = await cursor.fetchall()
    supply_cats = {"бытовое", "химия", "supplies", "household_supply"}
    count = 0
    for row in rows:
        cat_norm = str(row["category"] or "").strip().casefold()
        item_name = str(row["item_name"] or "").strip()
        if cat_norm in supply_cats:
            sup_cur = await conn.execute(
                """
                SELECT id FROM supplies
                WHERE (household_id = ? OR user_id = ?) AND LOWER(name) = LOWER(?)
                LIMIT 1
                """,
                (household_id, user_id, item_name),
            )
            sup_row = await sup_cur.fetchone()
            if sup_row:
                await update_supply_status(conn, user_id, int(sup_row["id"]), "full")
            count += 1
            continue

        await upsert_pantry_item_merged(
            conn,
            user_id,
            item_name,
            float(row["quantity"] or 1.0),
            str(row["unit"] or "шт"),
            None,
            str(row["category"] or "прочее"),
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

# Cleaning Session Logic

async def create_cleaning_session(
    conn: aiosqlite.Connection, user_id: int, mode: str, zones_json: str, steps_json: str
) -> int:
    now = utc_now_str()
    # Close any existing active sessions
    await conn.execute(
        "UPDATE cleaning_sessions SET status = 'abandoned', updated_at = ? WHERE user_id = ? AND status = 'active'",
        (now, user_id)
    )
    cursor = await conn.execute(
        "INSERT INTO cleaning_sessions (user_id, status, mode, zones_json, steps_json, current_step_index, created_at, updated_at) VALUES (?, 'active', ?, ?, ?, 0, ?, ?)",
        (user_id, mode, zones_json, steps_json, now, now)
    )
    await conn.commit()
    return cursor.lastrowid

async def get_active_session(conn: aiosqlite.Connection, user_id: int) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM cleaning_sessions WHERE user_id = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
        (user_id,)
    )
    return await cursor.fetchone()


async def abandon_active_cleaning_sessions(conn: aiosqlite.Connection, user_id: int) -> None:
    """Закрыть активную сессию уборки пользователя как прерванную."""
    await conn.execute(
        "UPDATE cleaning_sessions SET status = 'abandoned', updated_at = ? WHERE user_id = ? AND status = 'active'",
        (utc_now_str(), user_id),
    )
    await conn.commit()

async def update_session_progress(
    conn: aiosqlite.Connection, session_id: int, current_step_index: int
) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE cleaning_sessions SET current_step_index = ?, updated_at = ? WHERE id = ?",
        (current_step_index, now, session_id)
    )
    await conn.commit()

async def complete_session(conn: aiosqlite.Connection, session_id: int) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE cleaning_sessions SET status = 'completed', updated_at = ? WHERE id = ?",
        (now, session_id)
    )
    await conn.commit()

async def delete_session(conn: aiosqlite.Connection, session_id: int) -> None:
    await conn.execute("DELETE FROM cleaning_sessions WHERE id = ?", (session_id,))
    await conn.commit()


from db.repos.inbox_repo import (  # noqa: F401
    _INBOX_ACTION_FIELDS,
    _INBOX_MESSAGE_FIELDS,
    _JOURNAL_ENTRY_FIELDS,
    _RU_ENDINGS,
    _haystack_matches_query,
    _ru_stem,
    create_inbox_action,
    create_inbox_message_if_new,
    create_journal_entry,
    delete_journal_entry,
    delete_user_personal_data,
    export_user_personal_data,
    get_inbox_action,
    get_inbox_message,
    get_journal_entry,
    list_inbox_actions,
    list_inbox_messages,
    list_journal_entries,
    search_journal_entries,
    search_user_notes,
    update_inbox_action,
    update_inbox_message,
    update_journal_entry,
)

_KARMA_STATE_FIELDS = {
    "score",
    "sleep_debt",
    "food_debt",
    "tasks_debt",
    "hygiene_debt",
    "sleep_streak",
    "food_streak",
    "tasks_streak",
    "hygiene_streak",
    "last_event_summary",
    "updated_at",
}

_PULSE_CHECKIN_FIELDS = {
    "domain",
    "status",
    "ping_count",
    "snooze_count",
    "scheduled_at_utc",
    "next_ping_at_utc",
    "last_ping_at_utc",
    "resolved_at_utc",
    "card_chat_id",
    "card_message_id",
    "meta_json",
    "updated_at",
}


async def get_or_create_karma_state(
    conn: aiosqlite.Connection, user_id: int
) -> Dict[str, Any]:
    """Вернуть состояние кармы пользователя, создав базовую запись при первом обращении."""
    cur = await conn.execute(
        "SELECT * FROM user_karma_state WHERE user_id = ?",
        (user_id,),
    )
    row = await cur.fetchone()
    if row:
        return dict(row)
    now = utc_now_str()
    await conn.execute(
        """
        INSERT OR IGNORE INTO user_karma_state (user_id, updated_at)
        VALUES (?, ?)
        """,
        (user_id, now),
    )
    await conn.commit()
    cur = await conn.execute(
        "SELECT * FROM user_karma_state WHERE user_id = ?",
        (user_id,),
    )
    row = await cur.fetchone()
    return dict(row) if row else {"user_id": user_id, "score": 70}


async def update_karma_state(
    conn: aiosqlite.Connection, user_id: int, **fields: Any
) -> None:
    """Обновить разрешённые поля состояния кармы."""
    await get_or_create_karma_state(conn, user_id)
    filtered = {k: v for k, v in fields.items() if k in _KARMA_STATE_FIELDS}
    if not filtered:
        return
    filtered.setdefault("updated_at", utc_now_str())
    cols = ", ".join(f"{k} = ?" for k in filtered)
    vals = list(filtered.values()) + [user_id]
    await conn.execute(
        f"UPDATE user_karma_state SET {cols} WHERE user_id = ?",
        vals,
    )
    await conn.commit()


async def insert_karma_event(
    conn: aiosqlite.Connection,
    user_id: int,
    local_date: str,
    domain: str,
    event_type: str,
    delta: int,
    score_after: int,
    reason: str,
    created_at: str | None = None,
) -> int:
    """Добавить событие изменения кармы."""
    ts = created_at or utc_now_str()
    cur = await conn.execute(
        """
        INSERT INTO karma_events
        (user_id, local_date, domain, event_type, delta, score_after, reason, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (user_id, local_date, domain, event_type, int(delta), int(score_after), reason, ts),
    )
    await conn.commit()
    return int(cur.lastrowid)


async def list_karma_events(
    conn: aiosqlite.Connection, user_id: int, limit: int = 10
) -> List[Dict[str, Any]]:
    """Вернуть последние события кармы (сначала новые)."""
    cur = await conn.execute(
        """
        SELECT * FROM karma_events
        WHERE user_id = ?
        ORDER BY id DESC
        LIMIT ?
        """,
        (user_id, max(1, int(limit))),
    )
    return rows_to_dicts(await cur.fetchall())


async def sum_karma_delta_for_date(
    conn: aiosqlite.Connection, user_id: int, local_date: str
) -> int:
    """Посчитать суммарную дельту кармы пользователя за локальную дату."""
    cur = await conn.execute(
        """
        SELECT COALESCE(SUM(delta), 0) AS total
        FROM karma_events
        WHERE user_id = ? AND local_date = ?
        """,
        (user_id, local_date),
    )
    row = await cur.fetchone()
    return int(row["total"] or 0) if row else 0


async def update_user_weekend_schedule(
    conn: aiosqlite.Connection,
    user_id: int,
    weekend_wake: str,
    weekend_sleep: str,
) -> None:
    """Обновить расписание подъёма и отбоя на выходные."""
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE users
        SET weekend_wake_up_time = ?, weekend_sleep_time = ?, updated_at = ?
        WHERE id = ?
        """,
        (weekend_wake, weekend_sleep, now, user_id),
    )
    await conn.commit()


async def update_user_pulse_flags(
    conn: aiosqlite.Connection,
    user_id: int,
    *,
    pulse_enabled: Optional[bool] = None,
    legacy_pings_enabled: Optional[bool] = None,
) -> None:
    """Обновить флаги Пульса дня и legacy-уведомлений."""
    updates: Dict[str, Any] = {}
    if pulse_enabled is not None:
        updates["pulse_enabled"] = 1 if pulse_enabled else 0
    if legacy_pings_enabled is not None:
        updates["legacy_pings_enabled"] = 1 if legacy_pings_enabled else 0
    if not updates:
        return
    updates["updated_at"] = utc_now_str()
    cols = ", ".join(f"{k} = ?" for k in updates)
    vals = list(updates.values()) + [user_id]
    await conn.execute(f"UPDATE users SET {cols} WHERE id = ?", vals)
    await conn.commit()


async def update_user_sick_freeze(
    conn: aiosqlite.Connection,
    user_id: int,
    sick_until_utc: Optional[str],
    sick_uses_month: str,
    sick_uses_count: int,
) -> None:
    """Сохранить заморозку «Болею / форс-мажор» и месячный счётчик."""
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE users
        SET sick_until_utc = ?, sick_uses_month = ?, sick_uses_count = ?, updated_at = ?
        WHERE id = ?
        """,
        (sick_until_utc, sick_uses_month, int(sick_uses_count), now, user_id),
    )
    await conn.commit()


async def update_user_sleep_confirmed(
    conn: aiosqlite.Connection,
    user_id: int,
    local_date: str,
    confirmed_at_utc: str,
) -> None:
    """Зафиксировать, что пользователь подтвердил отбой («убрал мобилу»)."""
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE users
        SET sleep_confirmed_date = ?, sleep_confirmed_at = ?, updated_at = ?
        WHERE id = ?
        """,
        (local_date, confirmed_at_utc, now, user_id),
    )
    await conn.commit()


async def clear_user_sleep_confirmed(conn: aiosqlite.Connection, user_id: int) -> None:
    """Сбросить активное состояние ночного отбоя при пробуждении."""
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE users
        SET sleep_confirmed_date = NULL, sleep_confirmed_at = NULL, updated_at = ?
        WHERE id = ?
        """,
        (now, user_id),
    )
    await conn.commit()


async def update_user_night_catch(
    conn: aiosqlite.Connection, user_id: int, caught_at_utc: str
) -> None:
    """Сохранить время последнего ночного предупреждения."""
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET night_catch_last_at = ?, updated_at = ? WHERE id = ?",
        (caught_at_utc, now, user_id),
    )
    await conn.commit()


async def get_pulse_checkin(
    conn: aiosqlite.Connection, user_id: int, local_date: str, slot_key: str
) -> Optional[Dict[str, Any]]:
    cur = await conn.execute(
        """
        SELECT * FROM pulse_checkins
        WHERE user_id = ? AND local_date = ? AND slot_key = ?
        """,
        (user_id, local_date, slot_key),
    )
    row = await cur.fetchone()
    return dict(row) if row else None


async def get_pulse_checkin_by_id(
    conn: aiosqlite.Connection, checkin_id: int
) -> Optional[Dict[str, Any]]:
    cur = await conn.execute(
        "SELECT * FROM pulse_checkins WHERE id = ?",
        (checkin_id,),
    )
    row = await cur.fetchone()
    return dict(row) if row else None


async def upsert_pulse_checkin(
    conn: aiosqlite.Connection,
    user_id: int,
    local_date: str,
    slot_key: str,
    domain: str,
    scheduled_at_utc: str,
    next_ping_at_utc: str,
    status: str = "pending",
    meta_json: str = "{}",
) -> Dict[str, Any]:
    """Создать чек-ин слота, если он ещё не создан (или вернуть существующий)."""
    now = utc_now_str()
    await conn.execute(
        """
        INSERT OR IGNORE INTO pulse_checkins
        (user_id, local_date, slot_key, domain, status, ping_count, snooze_count,
         scheduled_at_utc, next_ping_at_utc, meta_json, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?)
        """,
        (
            user_id,
            local_date,
            slot_key,
            domain,
            status,
            scheduled_at_utc,
            next_ping_at_utc,
            meta_json,
            now,
            now,
        ),
    )
    await conn.commit()
    row = await get_pulse_checkin(conn, user_id, local_date, slot_key)
    return row or {}


async def update_pulse_checkin(
    conn: aiosqlite.Connection, checkin_id: int, **fields: Any
) -> Optional[Dict[str, Any]]:
    filtered = {k: v for k, v in fields.items() if k in _PULSE_CHECKIN_FIELDS}
    if not filtered:
        return await get_pulse_checkin_by_id(conn, checkin_id)
    filtered.setdefault("updated_at", utc_now_str())
    cols = ", ".join(f"{k} = ?" for k in filtered)
    vals = list(filtered.values()) + [checkin_id]
    await conn.execute(
        f"UPDATE pulse_checkins SET {cols} WHERE id = ?",
        vals,
    )
    await conn.commit()
    return await get_pulse_checkin_by_id(conn, checkin_id)


async def transition_pulse_checkin(
    conn: aiosqlite.Connection,
    checkin_id: int,
    *,
    allowed_statuses,
    user_id: int | None = None,
    expected_fields: Dict[str, Any] | None = None,
    **fields: Any,
) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """Atomically transition a Pulse row if its current state still matches."""
    filtered = {key: value for key, value in fields.items() if key in _PULSE_CHECKIN_FIELDS}
    expected = dict(expected_fields or {})
    unknown_expected = set(expected) - _PULSE_CHECKIN_FIELDS
    if unknown_expected:
        raise ValueError(f"unsupported expected Pulse fields: {', '.join(sorted(unknown_expected))}")
    statuses = tuple(str(status) for status in allowed_statuses)
    if not statuses:
        row = await get_pulse_checkin_by_id(conn, checkin_id)
        if row and user_id is not None and int(row["user_id"]) != int(user_id):
            return False, None
        return False, row

    filtered.setdefault("updated_at", utc_now_str())
    assignments = ", ".join(f"{key} = ?" for key in filtered)
    conditions = ["id = ?", f"status IN ({','.join('?' for _ in statuses)})"]
    params: list[Any] = [*filtered.values(), int(checkin_id), *statuses]
    if user_id is not None:
        conditions.append("user_id = ?")
        params.append(int(user_id))
    for key, value in expected.items():
        conditions.append(f"{key} IS ?")
        params.append(value)

    updated_rows = await conn.execute_fetchall(
        f"UPDATE pulse_checkins SET {assignments} WHERE {' AND '.join(conditions)} RETURNING *",
        params,
    )
    await conn.commit()
    if len(updated_rows) == 1:
        return True, dict(updated_rows[0])
    row = await get_pulse_checkin_by_id(conn, checkin_id)
    if row and user_id is not None and int(row["user_id"]) != int(user_id):
        return False, None
    return False, row


async def list_pulse_checkins_for_date(
    conn: aiosqlite.Connection, user_id: int, local_date: str
) -> List[Dict[str, Any]]:
    cur = await conn.execute(
        """
        SELECT * FROM pulse_checkins
        WHERE user_id = ? AND local_date = ?
        ORDER BY scheduled_at_utc ASC, id ASC
        """,
        (user_id, local_date),
    )
    return rows_to_dicts(await cur.fetchall())


async def list_due_pulse_checkins(
    conn: aiosqlite.Connection, now_utc_iso: str
) -> List[Dict[str, Any]]:
    cur = await conn.execute(
        """
        SELECT * FROM pulse_checkins
        WHERE status IN ('pending', 'snoozed') AND next_ping_at_utc <= ?
        ORDER BY next_ping_at_utc ASC, id ASC
        """,
        (now_utc_iso,),
    )
    return rows_to_dicts(await cur.fetchall())


async def rollover_unfinished_day_plan_items(
    conn: aiosqlite.Connection, user_id: int, from_date: str, to_date: str
) -> int:
    """Перенести незавершённые дела дня с from_date на to_date без дублей."""
    src_cur = await conn.execute(
        """
        SELECT dpi.id, dpi.title, dpi.category, dpi.is_important
        FROM day_plans dp
        JOIN day_plan_items dpi ON dpi.plan_id = dp.id
        WHERE dp.user_id = ? AND dp.plan_date = ? AND COALESCE(dpi.done, 0) = 0
        ORDER BY dpi.is_important DESC, dpi.id ASC
        """,
        (user_id, from_date),
    )
    src_rows = rows_to_dicts(await src_cur.fetchall())
    if not src_rows:
        return 0

    now = utc_now_str()
    plan_cur = await conn.execute(
        "SELECT id FROM day_plans WHERE user_id = ? AND plan_date = ?",
        (user_id, to_date),
    )
    plan_row = await plan_cur.fetchone()
    if plan_row:
        target_plan_id = int(plan_row["id"])
        await conn.execute(
            "UPDATE day_plans SET updated_at = ? WHERE id = ?",
            (now, target_plan_id),
        )
    else:
        ins_cur = await conn.execute(
            """
            INSERT INTO day_plans (user_id, plan_date, created_at, updated_at)
            VALUES (?, ?, ?, ?)
            """,
            (user_id, to_date, now, now),
        )
        target_plan_id = int(ins_cur.lastrowid)

    existing_cur = await conn.execute(
        """
        SELECT dpi.title
        FROM day_plans dp
        JOIN day_plan_items dpi ON dpi.plan_id = dp.id
        WHERE dp.user_id = ? AND dp.plan_date = ?
        """,
        (user_id, to_date),
    )
    existing_titles = {
        str(r["title"] or "").strip().lower() for r in await existing_cur.fetchall()
    }

    moved_ids: list[int] = []
    inserted = 0
    for item in src_rows:
        title = str(item.get("title") or "").strip()
        norm = title.lower()
        moved_ids.append(int(item["id"]))
        if not title or norm in existing_titles:
            continue
        existing_titles.add(norm)
        await conn.execute(
            """
            INSERT INTO day_plan_items
            (plan_id, user_id, title, category, is_important, done, synced_to_today, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?)
            """,
            (
                target_plan_id,
                user_id,
                title,
                item.get("category") or "misc",
                1 if item.get("is_important") else 0,
                now,
                now,
            ),
        )
        inserted += 1

    if moved_ids:
        placeholders = ",".join("?" for _ in moved_ids)
        await conn.execute(
            f"DELETE FROM day_plan_items WHERE user_id = ? AND id IN ({placeholders})",
            (user_id, *moved_ids),
        )
    await conn.commit()
    return inserted


async def sync_overdue_day_plan_items(
    conn: aiosqlite.Connection,
    user_id: int,
    target_date: str,
    *,
    lookback_days: int = 7,
) -> int:
    """Автоматически подтянуть незакрытые дела за последние N дней в актуальный день target_date."""
    try:
        min_date = (
            datetime.date.fromisoformat(str(target_date))
            - datetime.timedelta(days=max(1, int(lookback_days)))
        ).isoformat()
    except Exception:
        return 0

    src_cur = await conn.execute(
        """
        SELECT dpi.id, dpi.title
        FROM day_plans dp
        JOIN day_plan_items dpi ON dpi.plan_id = dp.id
        WHERE dp.user_id = ? AND dp.plan_date >= ? AND dp.plan_date < ? AND COALESCE(dpi.done, 0) = 0
        ORDER BY dp.plan_date ASC, dpi.is_important DESC, dpi.id ASC
        """,
        (int(user_id), min_date, str(target_date)),
    )
    overdue_rows = rows_to_dicts(await src_cur.fetchall())
    if not overdue_rows:
        return 0

    now = utc_now_str()
    plan_cur = await conn.execute(
        "SELECT id FROM day_plans WHERE user_id = ? AND plan_date = ?",
        (int(user_id), str(target_date)),
    )
    plan_row = await plan_cur.fetchone()
    if plan_row:
        target_plan_id = int(plan_row["id"])
        await conn.execute(
            "UPDATE day_plans SET updated_at = ? WHERE id = ?",
            (now, target_plan_id),
        )
    else:
        ins_cur = await conn.execute(
            """
            INSERT INTO day_plans (user_id, plan_date, created_at, updated_at)
            VALUES (?, ?, ?, ?)
            """,
            (int(user_id), str(target_date), now, now),
        )
        target_plan_id = int(ins_cur.lastrowid)

    existing_cur = await conn.execute(
        """
        SELECT dpi.title
        FROM day_plans dp
        JOIN day_plan_items dpi ON dpi.plan_id = dp.id
        WHERE dp.user_id = ? AND dp.plan_date = ?
        """,
        (int(user_id), str(target_date)),
    )
    existing_titles = {
        str(r["title"] or "").strip().lower() for r in await existing_cur.fetchall()
    }

    moved = 0
    for item in overdue_rows:
        title = str(item.get("title") or "").strip()
        key = title.lower()
        if not title or key in existing_titles:
            continue
        await conn.execute(
            "UPDATE day_plan_items SET plan_id = ?, updated_at = ? WHERE id = ?",
            (target_plan_id, now, int(item["id"])),
        )
        existing_titles.add(key)
        moved += 1

    if moved:
        await conn.commit()
    return moved


async def get_or_create_profile_memory(
    conn: aiosqlite.Connection, user_id: int
) -> Dict[str, Any]:
    """Вернуть память/портрет привычек пользователя, создав строку при необходимости."""
    cur = await conn.execute(
        "SELECT * FROM user_profile_memory WHERE user_id = ?",
        (user_id,),
    )
    row = await cur.fetchone()
    if row:
        return dict(row)
    now = utc_now_str()
    await conn.execute(
        """
        INSERT OR IGNORE INTO user_profile_memory
        (user_id, portrait_text, patterns_json, last_refreshed_at, events_seen_count, updated_at)
        VALUES (?, '', '[]', NULL, 0, ?)
        """,
        (user_id, now),
    )
    await conn.commit()
    cur = await conn.execute(
        "SELECT * FROM user_profile_memory WHERE user_id = ?",
        (user_id,),
    )
    row = await cur.fetchone()
    return dict(row) if row else {
        "user_id": user_id,
        "portrait_text": "",
        "patterns_json": "[]",
        "last_refreshed_at": None,
        "events_seen_count": 0,
    }


async def update_profile_memory(
    conn: aiosqlite.Connection,
    user_id: int,
    *,
    portrait_text: str,
    patterns_json: str,
    last_refreshed_at: str,
    events_seen_count: int,
) -> None:
    """Обновить портрет привычек пользователя."""
    await get_or_create_profile_memory(conn, user_id)
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE user_profile_memory
        SET portrait_text = ?, patterns_json = ?, last_refreshed_at = ?,
            events_seen_count = ?, updated_at = ?
        WHERE user_id = ?
        """,
        (
            portrait_text,
            patterns_json,
            last_refreshed_at,
            int(events_seen_count),
            now,
            user_id,
        ),
    )
    await conn.commit()


async def count_karma_events(conn: aiosqlite.Connection, user_id: int) -> int:
    cur = await conn.execute(
        "SELECT COUNT(*) AS cnt FROM karma_events WHERE user_id = ?",
        (user_id,),
    )
    row = await cur.fetchone()
    return int(row["cnt"] or 0) if row else 0


async def list_karma_events_since(
    conn: aiosqlite.Connection, user_id: int, since_date: str
) -> List[Dict[str, Any]]:
    cur = await conn.execute(
        """
        SELECT * FROM karma_events
        WHERE user_id = ? AND local_date >= ?
        ORDER BY id DESC
        """,
        (user_id, since_date),
    )
    return rows_to_dicts(await cur.fetchall())


async def list_pulse_checkins_since(
    conn: aiosqlite.Connection, user_id: int, since_date: str
) -> List[Dict[str, Any]]:
    cur = await conn.execute(
        """
        SELECT * FROM pulse_checkins
        WHERE user_id = ? AND local_date >= ?
        ORDER BY local_date DESC, id DESC
        """,
        (user_id, since_date),
    )
    return rows_to_dicts(await cur.fetchall())



_TASK_FILLER_WORDS = {
    "задача",
    "задачу",
    "задачка",
    "дело",
    "выполнена",
    "выполнено",
    "выполнил",
    "выполнила",
    "сделано",
    "сделал",
    "сделала",
    "готово",
    "только",
    "что",
    "уже",
    "я",
    "все",
    "всё",
    "пункт",
}


def _normalize_task_tokens(text: str) -> tuple[str, list[str]]:
    """Нормализовать текст задачи и вернуть очищенную строку и основы слов."""
    norm = re.sub(r"[^a-zа-я0-9ё\s-]+", " ", (text or "").strip().casefold()).replace("ё", "е")
    words = [w.strip("-") for w in norm.split() if w.strip("-")]
    filtered: list[str] = []
    stems: list[str] = []
    for w in words:
        if w in _TASK_FILLER_WORDS:
            continue
        filtered.append(w)
        base = w
        for suffix in ("ться", "тся", "лся", "лась", "лись", "лось", "ся", "сь"):
            if base.endswith(suffix) and len(base) - len(suffix) >= 3:
                base = base[: -len(suffix)]
                break
        stem = _ru_stem(base) or base
        if len(stem) >= 2:
            stems.append(stem)
    return " ".join(filtered), stems


async def find_open_day_plan_item_by_title(
    conn: aiosqlite.Connection,
    user_id: int,
    query: str,
    local_date: str,
) -> Optional[Dict[str, Any]]:
    """Найти незакрытый пункт плана дня за сегодня (или вчера) по названию/основе."""
    q_clean, q_stems = _normalize_task_tokens(query)
    if not q_clean and not q_stems:
        return None

    dates_to_check = [local_date]
    try:
        prev_date = (datetime.date.fromisoformat(local_date) - datetime.timedelta(days=1)).isoformat()
        dates_to_check.append(prev_date)
    except Exception:
        pass

    q_stem_set = set(q_stems)
    for d in dates_to_check:
        rows = [row_to_dict(r) for r in await list_day_plan_items(conn, user_id, d) if not r["done"]]
        if not rows:
            continue
        # 1. Точное нормализованное совпадение
        for row in rows:
            t_clean, _ = _normalize_task_tokens(str(row.get("title") or ""))
            if t_clean and t_clean == q_clean:
                return row
        # 2. Подстрока / поиск по основам существующего хелпера
        for row in rows:
            title_raw = str(row.get("title") or "")
            t_clean, _ = _normalize_task_tokens(title_raw)
            if q_clean and t_clean and (q_clean in t_clean or t_clean in q_clean):
                return row
            if q_clean and _haystack_matches_query(title_raw, q_clean):
                return row
        # 3. Пересечение основ с учётом возвратных глаголов (Искупаться <-> искупался)
        if q_stem_set:
            for row in rows:
                _, t_stems = _normalize_task_tokens(str(row.get("title") or ""))
                t_stem_set = set(t_stems)
                if not t_stem_set:
                    continue
                if q_stem_set.issubset(t_stem_set) or t_stem_set.issubset(q_stem_set):
                    return row
    return None



from db.repos.recipes_repo import (  # noqa: F401
    _MEAL_SLOT_ORDER,
    _decode_meal_plan_row,
    _decode_recipe_json_list,
    _decode_recipe_nutrition,
    _user_recipe_row_to_dict,
    clear_meal_plans_range,
    delete_meal_plan_slot,
    delete_user_recipe_by_key,
    generate_user_recipe_key,
    get_meal_plan_by_id,
    get_meal_plan_for_date,
    get_recent_meal_recipe_ids,
    get_user_recipe_by_key,
    list_meal_plans_range,
    list_user_recipes,
    mark_meal_plan_status,
    update_user_recipe_fields,
    upsert_meal_plan_slot,
    upsert_user_recipe,
)
from db.repos.calendar_repo import (  # noqa: F401
    clear_calendar_event_alert_message,
    consume_gcal_oauth_state,
    create_gcal_oauth_state,
    delete_calendar_connections,
    list_all_enabled_calendar_connections,
    list_calendar_events_range,
    list_calendar_events_with_active_alert,
    list_schedule_events_range,
    list_user_calendar_connections,
    mark_calendar_event_alert_sent,
    mark_schedule_event_alert_sent,
    replace_calendar_events_window,
    update_calendar_connection_sync,
    update_user_early_wake_alert_date,
    upsert_calendar_connection,
    upsert_single_calendar_event,
)
from db.repos.nutrition_repo import (  # noqa: F401
    _decode_pending_meal,
    _norm_food_key,
    _user_food_product_row_to_dict,
    add_meal_log,
    add_workout_log,
    count_user_food_products,
    create_pending_meal_clarification,
    daily_nutrition_totals,
    delete_meal_log,
    delete_user_food_product,
    delete_weight_entry,
    delete_workout_log,
    find_user_food_product,
    get_active_pending_meal,
    get_latest_meal_check,
    get_meal_log,
    get_nutrition_cache,
    get_pending_meal_by_id,
    get_user_food_product_by_id,
    list_due_pending_meals,
    list_meal_logs,
    list_user_food_products,
    list_workout_logs,
    resolve_pending_meal,
    update_meal_log,
    update_user_food_product,
    update_workout_log_title,
    upsert_nutrition_cache,
    upsert_user_food_product,
    workout_stats_week,
)

from db.repos.household_repo import (  # noqa: F401
    _decode_dinner_poll,
    count_household_weekly_activity,
    create_dinner_poll,
    create_household_request,
    decide_dinner_poll,
    get_dinner_poll,
    get_household_request,
    get_latest_open_dinner_poll,
    list_due_snoozed_household_requests,
    list_household_requests,
    recent_household_nudge_exists,
    update_household_request_status,
    vote_dinner_poll,
)

from db.repos.mcp_auth_repo import (  # noqa: F401
    _MCP_CODE_ALPHABET,
    _hash_mcp_secret,
    _parse_mcp_utc_dt,
    consume_mcp_connect_code,
    create_mcp_connect_code,
    create_mcp_personal_token,
    list_user_mcp_connections,
    revoke_user_mcp_tokens,
)

from db.repos.wardrobe_repo import (  # noqa: F401
    WARDROBE_CATEGORIES,
    WARDROBE_STATUSES,
    _wardrobe_row_to_dict,
    count_wardrobe_summary,
    create_wardrobe_item,
    delete_wardrobe_item,
    get_wardrobe_item,
    list_wardrobe_items,
    mark_all_laundry_clean,
    mark_wardrobe_worn,
    set_wardrobe_status,
    update_wardrobe_item,
)
from db.repos.life_vault_repo import (  # noqa: F401
    LIFE_VAULT_HOUSEHOLD_DEFAULT_KINDS,
    LIFE_VAULT_KINDS,
    LIFE_VAULT_PRIVATE_ONLY_KINDS,
    _life_vault_row_to_dict,
    create_life_vault_item,
    delete_life_vault_item,
    get_life_vault_item,
    list_life_vault_items,
    list_upcoming_vault_alerts,
    mark_vault_alert_sent,
    search_life_vault_items,
    set_life_vault_status,
    toggle_life_vault_scope,
    update_life_vault_item,
)
from db.repos.day_agent_repo import (  # noqa: F401
    AGENT_BLOCK_KINDS,
    AGENT_BLOCK_STATUSES,
    AGENT_PACES,
    create_agent_block,
    delete_agent_block,
    get_agent_block,
    get_or_create_agent_profile,
    list_agent_blocks,
    list_proactive_agent_user_ids,
    mark_agent_block_notified,
    replace_planned_agent_blocks,
    set_agent_block_status,
    update_agent_block,
    update_agent_profile,
)

