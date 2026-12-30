"""Репозиторий интеграции с Fodder's Desk (токены привязки, события, outbox)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import aiosqlite


async def begin_immediate(conn: aiosqlite.Connection) -> None:
    """Открыть транзакцию BEGIN IMMEDIATE на переданном соединении."""
    await conn.execute("BEGIN IMMEDIATE")


async def insert_desk_link_token(
    conn: aiosqlite.Connection,
    *,
    token: str,
    desk_user_id: str,
    role: str,
    display_name: str,
    timezone: str,
    expires_at_utc: str,
    created_at: str,
) -> None:
    """Сохранить одноразовый токен привязки аккаунта Desk."""
    await conn.execute(
        "INSERT INTO desk_link_tokens(token, desk_user_id, role, display_name, timezone, expires_at_utc, created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (token, desk_user_id, role, display_name, timezone, expires_at_utc, created_at),
    )
    await conn.commit()


async def get_desk_link_token(
    conn: aiosqlite.Connection,
    token: str,
) -> Optional[Dict[str, Any]]:
    cur = await conn.execute("SELECT * FROM desk_link_tokens WHERE token=?", (token,))
    row = await cur.fetchone()
    return dict(row) if row else None


async def get_user_id_and_mode_by_telegram_id(
    conn: aiosqlite.Connection,
    telegram_id: int,
) -> Optional[Dict[str, Any]]:
    cur = await conn.execute(
        "SELECT id,profile_mode FROM users WHERE telegram_id=?",
        (int(telegram_id),),
    )
    row = await cur.fetchone()
    return dict(row) if row else None


async def insert_desk_user(
    conn: aiosqlite.Connection,
    *,
    telegram_id: int,
    name: str,
    timezone: str,
    profile_mode: str,
    now_iso: str,
) -> int:
    """Создать пользователя HiDL внутри текущей транзакции привязки Desk."""
    cur = await conn.execute(
        "INSERT INTO users(telegram_id,name,timezone,wake_up_time,sleep_time,profile_mode,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (int(telegram_id), name, timezone, "08:00", "23:00", profile_mode, now_iso, now_iso),
    )
    return int(cur.lastrowid)


async def list_desk_links_by_desk_or_user(
    conn: aiosqlite.Connection,
    desk_user_id: str,
    user_id: int,
) -> List[Dict[str, Any]]:
    cur = await conn.execute(
        "SELECT user_id,desk_user_id FROM desk_links WHERE desk_user_id=? OR user_id=?",
        (desk_user_id, int(user_id)),
    )
    rows = await cur.fetchall()
    return [dict(r) for r in rows]


async def update_desk_link(
    conn: aiosqlite.Connection,
    user_id: int,
    *,
    role: str,
    display_name: str,
    now_iso: str,
) -> None:
    await conn.execute(
        "UPDATE desk_links SET role=?,display_name=?,enabled=1,updated_at=? WHERE user_id=?",
        (role, display_name, now_iso, int(user_id)),
    )


async def insert_desk_link(
    conn: aiosqlite.Connection,
    *,
    user_id: int,
    desk_user_id: str,
    role: str,
    display_name: str,
    now_iso: str,
) -> None:
    await conn.execute(
        "INSERT INTO desk_links(user_id,desk_user_id,role,display_name,enabled,linked_at,updated_at) "
        "VALUES(?,?,?,?,1,?,?)",
        (int(user_id), desk_user_id, role, display_name, now_iso, now_iso),
    )


async def set_user_profile_mode_adult(
    conn: aiosqlite.Connection,
    user_id: int,
    now_iso: str,
) -> None:
    await conn.execute(
        "UPDATE users SET profile_mode='adult',updated_at=? WHERE id=?",
        (now_iso, int(user_id)),
    )


async def mark_desk_link_token_consumed(
    conn: aiosqlite.Connection,
    token: str,
    *,
    consumed_by_user_id: int,
    now_iso: str,
) -> None:
    await conn.execute(
        "UPDATE desk_link_tokens SET consumed_at_utc=?,consumed_by_user_id=? "
        "WHERE token=? AND consumed_at_utc IS NULL",
        (now_iso, int(consumed_by_user_id), token),
    )


async def get_desk_link_for_user(
    conn: aiosqlite.Connection,
    user_id: int,
) -> Optional[Dict[str, Any]]:
    cur = await conn.execute(
        "SELECT * FROM desk_links WHERE user_id=? AND enabled=1",
        (int(user_id),),
    )
    row = await cur.fetchone()
    return dict(row) if row else None


async def get_desk_link_for_desk_user(
    conn: aiosqlite.Connection,
    desk_user_id: str,
) -> Optional[Dict[str, Any]]:
    cur = await conn.execute(
        "SELECT * FROM desk_links WHERE desk_user_id=? AND enabled=1",
        (desk_user_id,),
    )
    row = await cur.fetchone()
    return dict(row) if row else None


async def get_desk_link_desk_user_id(
    conn: aiosqlite.Connection,
    user_id: int,
) -> Optional[str]:
    cur = await conn.execute(
        "SELECT desk_user_id FROM desk_links WHERE user_id=?",
        (int(user_id),),
    )
    row = await cur.fetchone()
    return str(row["desk_user_id"]) if row else None


async def get_desk_link_user_id(
    conn: aiosqlite.Connection,
    desk_user_id: str,
) -> Optional[int]:
    cur = await conn.execute(
        "SELECT user_id FROM desk_links WHERE desk_user_id=?",
        (desk_user_id,),
    )
    row = await cur.fetchone()
    return int(row["user_id"]) if row else None


async def consume_pending_desk_link_tokens_for_desk_user(
    conn: aiosqlite.Connection,
    desk_user_id: str,
    now_iso: str,
) -> None:
    await conn.execute(
        "UPDATE desk_link_tokens SET consumed_at_utc=? "
        "WHERE desk_user_id=? AND consumed_at_utc IS NULL",
        (now_iso, desk_user_id),
    )


async def suppress_desk_outbox_for_user(
    conn: aiosqlite.Connection,
    user_id: int,
) -> None:
    await conn.execute(
        "UPDATE desk_outbox SET status='suppressed_unlinked' "
        "WHERE user_id=? AND status IN ('pending','sending')",
        (int(user_id),),
    )


async def delete_desk_link_for_user(
    conn: aiosqlite.Connection,
    user_id: int,
) -> int:
    cur = await conn.execute("DELETE FROM desk_links WHERE user_id=?", (int(user_id),))
    return int(cur.rowcount or 0)


async def delete_desk_link_for_desk_user(
    conn: aiosqlite.Connection,
    desk_user_id: str,
) -> int:
    cur = await conn.execute("DELETE FROM desk_links WHERE desk_user_id=?", (desk_user_id,))
    return int(cur.rowcount or 0)


async def desk_event_exists(conn: aiosqlite.Connection, event_id: str) -> bool:
    cur = await conn.execute("SELECT 1 FROM desk_events WHERE event_id=?", (event_id,))
    return (await cur.fetchone()) is not None


async def get_enabled_desk_link_user_and_role(
    conn: aiosqlite.Connection,
    desk_user_id: str,
) -> Optional[Dict[str, Any]]:
    cur = await conn.execute(
        "SELECT user_id,role FROM desk_links WHERE desk_user_id=? AND enabled=1",
        (desk_user_id,),
    )
    row = await cur.fetchone()
    return dict(row) if row else None


async def insert_desk_event(
    conn: aiosqlite.Connection,
    *,
    event_id: str,
    desk_user_id: str,
    user_id: int,
    event_type: str,
    payload_json: str,
    received_at: str,
) -> None:
    await conn.execute(
        "INSERT INTO desk_events(event_id,desk_user_id,user_id,event_type,payload_json,received_at) "
        "VALUES(?,?,?,?,?,?)",
        (event_id, desk_user_id, int(user_id), event_type, payload_json, received_at),
    )


async def get_user_timezone_by_id(conn: aiosqlite.Connection, user_id: int) -> str:
    cur = await conn.execute("SELECT timezone FROM users WHERE id=?", (int(user_id),))
    row = await cur.fetchone()
    return str((row["timezone"] if row else "UTC") or "UTC")


async def get_day_plan_item_by_external_key(
    conn: aiosqlite.Connection,
    user_id: int,
    external_key: str,
) -> Optional[Dict[str, Any]]:
    cur = await conn.execute(
        "SELECT id,done,plan_id FROM day_plan_items WHERE user_id=? AND external_key=?",
        (int(user_id), external_key),
    )
    row = await cur.fetchone()
    return dict(row) if row else None


async def mark_day_plan_item_done_by_id(
    conn: aiosqlite.Connection,
    item_id: int,
    now_iso: str,
) -> None:
    await conn.execute(
        "UPDATE day_plan_items SET done=1,updated_at=? WHERE id=?",
        (now_iso, int(item_id)),
    )


async def update_desk_day_plan_item(
    conn: aiosqlite.Connection,
    item_id: int,
    *,
    plan_id: int,
    title: str,
    external_url: str,
    now_iso: str,
    category: Optional[str] = None,
    only_if_open: bool = False,
) -> None:
    if category is not None and only_if_open:
        await conn.execute(
            "UPDATE day_plan_items SET plan_id=?,title=?,category=?,external_url=?,updated_at=? "
            "WHERE id=? AND done=0",
            (int(plan_id), title, category, external_url, now_iso, int(item_id)),
        )
    elif only_if_open:
        await conn.execute(
            "UPDATE day_plan_items SET plan_id=?,title=?,external_url=?,updated_at=? "
            "WHERE id=? AND done=0",
            (int(plan_id), title, external_url, now_iso, int(item_id)),
        )
    else:
        await conn.execute(
            "UPDATE day_plan_items SET plan_id=?,title=?,external_url=?,updated_at=? WHERE id=?",
            (int(plan_id), title, external_url, now_iso, int(item_id)),
        )


async def insert_desk_day_plan_item(
    conn: aiosqlite.Connection,
    *,
    plan_id: int,
    user_id: int,
    title: str,
    external_key: str,
    external_url: str,
    now_iso: str,
    explicit_open_flags: bool = False,
) -> None:
    if explicit_open_flags:
        await conn.execute(
            "INSERT INTO day_plan_items("
            "plan_id,user_id,title,category,is_important,done,synced_to_today,external_key,external_url,created_at,updated_at"
            ") VALUES(?,?,?,'desk',1,0,0,?,?,?,?)",
            (int(plan_id), int(user_id), title, external_key, external_url, now_iso, now_iso),
        )
    else:
        await conn.execute(
            "INSERT INTO day_plan_items("
            "plan_id,user_id,title,category,is_important,external_key,external_url,created_at,updated_at"
            ") VALUES(?,?,?,'desk',1,?,?,?,?)",
            (int(plan_id), int(user_id), title, external_key, external_url, now_iso, now_iso),
        )


async def get_schedule_event_id_by_external_key(
    conn: aiosqlite.Connection,
    user_id: int,
    external_key: str,
) -> Optional[int]:
    cur = await conn.execute(
        "SELECT id FROM schedule_events WHERE user_id=? AND external_key=?",
        (int(user_id), external_key),
    )
    row = await cur.fetchone()
    return int(row["id"]) if row else None


async def update_desk_schedule_event(
    conn: aiosqlite.Connection,
    event_id: int,
    *,
    event_date: str,
    start_time: str,
    end_time: str,
    title: str,
    now_iso: str,
) -> None:
    await conn.execute(
        "UPDATE schedule_events SET event_date=?,start_time=?,end_time=?,title=?,source='desk',category='desk',updated_at=? "
        "WHERE id=?",
        (event_date, start_time, end_time, title, now_iso, int(event_id)),
    )


async def insert_desk_schedule_event(
    conn: aiosqlite.Connection,
    *,
    user_id: int,
    event_date: str,
    start_time: str,
    end_time: str,
    title: str,
    external_key: str,
    now_iso: str,
) -> None:
    await conn.execute(
        "INSERT INTO schedule_events("
        "user_id,event_date,start_time,end_time,title,category,source,external_key,created_at,updated_at"
        ") VALUES(?,?,?,?,?,'desk','desk',?,?,?)",
        (int(user_id), event_date, start_time, end_time, title, external_key, now_iso, now_iso),
    )


async def get_pending_desk_outbox_due(
    conn: aiosqlite.Connection,
    batch_key: str,
    now_iso: str,
) -> Optional[str]:
    cur = await conn.execute(
        "SELECT deliver_after_utc FROM desk_outbox "
        "WHERE batch_key=? AND status='pending' AND deliver_after_utc>? "
        "ORDER BY created_at,id LIMIT 1",
        (batch_key, now_iso),
    )
    row = await cur.fetchone()
    return str(row["deliver_after_utc"]) if row else None


async def get_or_create_desk_day_plan_id(
    conn: aiosqlite.Connection,
    user_id: int,
    plan_date: str,
    now_iso: str,
) -> int:
    await conn.execute(
        "INSERT OR IGNORE INTO day_plans(user_id,plan_date,created_at,updated_at) VALUES(?,?,?,?)",
        (int(user_id), plan_date, now_iso, now_iso),
    )
    cur = await conn.execute(
        "SELECT id FROM day_plans WHERE user_id=? AND plan_date=?",
        (int(user_id), plan_date),
    )
    row = await cur.fetchone()
    return int(row["id"])


async def enqueue_desk_outbox(
    conn: aiosqlite.Connection,
    *,
    user_id: int,
    event_id: str,
    event_type: str,
    priority: str,
    batch_key: str,
    text: str,
    url: str,
    button_label: str,
    deliver_after_utc: str,
    created_at: str,
) -> None:
    await conn.execute(
        "INSERT INTO desk_outbox("
        "user_id,event_id,event_type,priority,batch_key,text,url,button_label,deliver_after_utc,status,attempts,last_error,created_at"
        ") VALUES(?,?,?,?,?,?,?,?,?,'pending',0,'',?)",
        (
            int(user_id),
            event_id,
            event_type,
            priority,
            batch_key,
            text,
            url,
            button_label,
            deliver_after_utc,
            created_at,
        ),
    )
