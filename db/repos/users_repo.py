"""Репозиторий пользователей, общего дома, расходников, лекарств и настроек режима."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence

import aiosqlite

from db.repos.common import (
    DEFAULT_HOUSEHOLD_SETTINGS,
    _household_sharing_state,
    generate_household_invite_code,
    get_household,
    get_or_create_household,
    utc_now_str,
)
from utils.rows import row_to_dict, rows_to_dicts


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


async def list_users_by_ids(
    conn: aiosqlite.Connection, user_ids: Sequence[int]
) -> Dict[int, Dict[str, Any]]:
    """Батч-выборка пользователей по списку ID с чанкированием <= 500."""
    ids = list(dict.fromkeys(int(uid) for uid in user_ids if uid is not None))
    if not ids:
        return {}
    result: Dict[int, Dict[str, Any]] = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i : i + 500]
        placeholders = ",".join("?" for _ in chunk)
        rows = await conn.execute_fetchall(
            f"SELECT * FROM users WHERE id IN ({placeholders})",
            chunk,
        )
        for row in rows:
            d = dict(row)
            result[int(d["id"])] = d
    return result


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


async def update_user_modules(
    conn: aiosqlite.Connection, user_id: int, modules: Sequence[str]
) -> List[str]:
    """Сохранить включённые разделы HiDL пользователя (базовый 'day' всегда активен)."""
    from utils.profile import format_modules_list

    normalized = format_modules_list(modules)
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET enabled_modules_json = ?, updated_at = ? WHERE id = ?",
        (json.dumps(normalized, ensure_ascii=False), now, int(user_id)),
    )
    await conn.commit()
    return normalized


async def update_user_karma_enabled(
    conn: aiosqlite.Connection, user_id: int, enabled: bool
) -> None:
    """Включить или отключить систему кармы и строгий тон для пользователя."""
    now = utc_now_str()
    uid = int(user_id)
    if enabled:
        await conn.execute(
            "UPDATE users SET karma_enabled = 1, updated_at = ? WHERE id = ?",
            (now, uid),
        )
    else:
        await conn.execute(
            """
            UPDATE users
            SET karma_enabled = 0,
                strictness = CASE WHEN strictness IN ('mom', 'strict') THEN 'neutral' ELSE strictness END,
                updated_at = ?
            WHERE id = ?
            """,
            (now, uid),
        )
    await conn.commit()


async def mark_user_fresh_start(
    conn: aiosqlite.Connection, user_id: int, date_str: str
) -> None:
    """Зафиксировать дату мягкого перезапуска («С чистого листа»)."""
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET last_fresh_start_date = ?, updated_at = ? WHERE id = ?",
        (str(date_str or "").strip(), now, int(user_id)),
    )
    await conn.commit()


async def update_user_today_compact(
    conn: aiosqlite.Connection, user_id: int, compact: bool
) -> None:
    """Переключить компактный режим отображения /today для пользователя."""
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET today_compact = ?, updated_at = ? WHERE id = ?",
        (1 if compact else 0, now, int(user_id)),
    )
    await conn.commit()


async def update_user_disabled_pulse_slots(
    conn: aiosqlite.Connection, user_id: int, disabled_slots: Sequence[str]
) -> list[str]:
    """Сохранить список отключённых слотов пульса для пользователя."""
    allowed = {"wake", "breakfast", "lunch", "afternoon", "dinner", "winddown", "bedtime"}
    cleaned = sorted({str(s).strip().lower() for s in disabled_slots if str(s or "").strip().lower() in allowed})
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET disabled_pulse_slots_json = ?, updated_at = ? WHERE id = ?",
        (json.dumps(cleaned, ensure_ascii=False), now, int(user_id)),
    )
    await conn.commit()
    return cleaned


async def update_user_weekly_digest_enabled(
    conn: aiosqlite.Connection, user_id: int, enabled: bool
) -> None:
    """Включить или выключить автоматические воскресные итоги недели для пользователя."""
    now = utc_now_str()
    await conn.execute(
        "UPDATE users SET weekly_digest_enabled = ?, updated_at = ? WHERE id = ?",
        (1 if enabled else 0, now, int(user_id)),
    )
    await conn.commit()


async def get_user_last_activity_date(
    conn: aiosqlite.Connection, user_id: int
) -> Optional[str]:
    """Вернуть последнюю дату активности пользователя (YYYY-MM-DD) или None для новичка."""
    uid = int(user_id)
    queries = (
        ("SELECT MAX(substr(updated_at, 1, 10)) FROM day_plan_items WHERE user_id = ? AND done = 1", (uid,)),
        ("SELECT MAX(plan_date) FROM agent_day_blocks WHERE user_id = ? AND status = 'done'", (uid,)),
        ("SELECT MAX(local_date) FROM pulse_checkins WHERE user_id = ? AND status = 'done'", (uid,)),
        ("SELECT MAX(entry_date) FROM journal_entries WHERE user_id = ? AND is_deleted = 0", (uid,)),
        ("SELECT MAX(local_date) FROM meal_logs WHERE user_id = ?", (uid,)),
    )
    dates: List[str] = []
    for sql, params in queries:
        cur = await conn.execute(sql, params)
        row = await cur.fetchone()
        val = str(row[0] or "").strip()[:10] if row and row[0] else ""
        if len(val) == 10 and val[4] == "-" and val[7] == "-":
            dates.append(val)
    return max(dates) if dates else None


async def get_domain_freshness(
    conn: aiosqlite.Connection, user_id: int
) -> Dict[str, Optional[str]]:
    """Вернуть последние даты активности по холодильнику, КБЖУ и регулярке дома."""
    uid = int(user_id)
    cur_u = await conn.execute("SELECT household_id FROM users WHERE id = ?", (uid,))
    row_u = await cur_u.fetchone()
    hid = int(row_u["household_id"]) if row_u and row_u["household_id"] else None

    if hid:
        cur_p = await conn.execute(
            "SELECT MAX(substr(updated_at, 1, 10)) FROM pantry_items WHERE (user_id = ? OR household_id = ?) AND is_active = 1",
            (uid, hid),
        )
    else:
        cur_p = await conn.execute(
            "SELECT MAX(substr(updated_at, 1, 10)) FROM pantry_items WHERE user_id = ? AND is_active = 1",
            (uid,),
        )
    row_p = await cur_p.fetchone()
    pantry_d = str(row_p[0] or "").strip()[:10] if row_p and row_p[0] else None

    cur_m = await conn.execute(
        "SELECT MAX(substr(created_at, 1, 10)) FROM meal_logs WHERE user_id = ?",
        (uid,),
    )
    row_m = await cur_m.fetchone()
    meals_d = str(row_m[0] or "").strip()[:10] if row_m and row_m[0] else None

    cur_r = await conn.execute(
        "SELECT MAX(last_done_date) FROM regular_tasks WHERE user_id = ? AND COALESCE(last_done_date, '') != ''",
        (uid,),
    )
    row_r = await cur_r.fetchone()
    reg_d = str(row_r[0] or "").strip()[:10] if row_r and row_r[0] else None

    return {
        "pantry": pantry_d if pantry_d and len(pantry_d) == 10 else None,
        "meals": meals_d if meals_d and len(meals_d) == 10 else None,
        "regular_done": reg_d if reg_d and len(reg_d) == 10 else None,
    }
