"""Репозиторий Inbox, дневника/заметок, заметок пользователей и персональных данных."""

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

# --- Inbox messages, Journal / Diary & Personal Data ---

_INBOX_MESSAGE_FIELDS = {
    "source",
    "telegram_file_id",
    "telegram_file_unique_id",
    "duration_sec",
    "raw_text",
    "stt_provider",
    "stt_error",
    "llm_provider",
    "llm_model",
    "llm_raw_json",
    "llm_error",
    "status",
    "local_date",
}

_JOURNAL_ENTRY_FIELDS = {
    "entry_type",
    "entry_date",
    "source",
    "user_text",
    "title",
    "model_note",
    "tags_json",
    "is_deleted",
}

_INBOX_ACTION_FIELDS = {
    "item_kind",
    "target_table",
    "target_id",
    "title",
    "source_quote",
    "payload_json",
    "status",
}


async def create_inbox_message_if_new(
    conn: aiosqlite.Connection,
    *,
    user_id: int,
    chat_id: int,
    telegram_message_id: Optional[int],
    source: str,
    local_date: str,
    raw_text: Optional[str] = None,
    telegram_file_id: Optional[str] = None,
    telegram_file_unique_id: Optional[str] = None,
    duration_sec: Optional[int] = None,
    status: str = "received",
) -> Tuple[Dict[str, Any], bool]:
    """Сохранить входящее сообщение до обращения к STT/LLM, идемпотентно по Telegram message_id."""
    now = utc_now_str()
    if telegram_message_id is not None:
        cursor = await conn.execute(
            """
            INSERT OR IGNORE INTO inbox_messages
            (user_id, chat_id, telegram_message_id, source, telegram_file_id, telegram_file_unique_id,
             duration_sec, raw_text, status, local_date, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                chat_id,
                telegram_message_id,
                source,
                telegram_file_id,
                telegram_file_unique_id,
                duration_sec,
                raw_text,
                status,
                local_date,
                now,
                now,
            ),
        )
        await conn.commit()
        created = cursor.rowcount == 1
        if created:
            row = await get_inbox_message(conn, user_id, int(cursor.lastrowid))
            return row or {}, True
        existing_cur = await conn.execute(
            """
            SELECT * FROM inbox_messages
            WHERE user_id = ? AND chat_id = ? AND telegram_message_id = ?
            """,
            (user_id, chat_id, telegram_message_id),
        )
        existing_row = await existing_cur.fetchone()
        return (row_to_dict(existing_row) if existing_row else {}), False

    cursor = await conn.execute(
        """
        INSERT INTO inbox_messages
        (user_id, chat_id, telegram_message_id, source, telegram_file_id, telegram_file_unique_id,
         duration_sec, raw_text, status, local_date, created_at, updated_at)
        VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_id,
            chat_id,
            source,
            telegram_file_id,
            telegram_file_unique_id,
            duration_sec,
            raw_text,
            status,
            local_date,
            now,
            now,
        ),
    )
    await conn.commit()
    row = await get_inbox_message(conn, user_id, int(cursor.lastrowid))
    return row or {}, True


async def get_inbox_message(
    conn: aiosqlite.Connection, user_id: int, inbox_id: int
) -> Optional[Dict[str, Any]]:
    cursor = await conn.execute(
        "SELECT * FROM inbox_messages WHERE id = ? AND user_id = ?",
        (inbox_id, user_id),
    )
    row = await cursor.fetchone()
    return row_to_dict(row) if row else None


async def update_inbox_message(
    conn: aiosqlite.Connection, inbox_id: int, **fields: Any
) -> None:
    filtered = {k: v for k, v in fields.items() if k in _INBOX_MESSAGE_FIELDS}
    if not filtered:
        return
    filtered["updated_at"] = utc_now_str()
    cols = ", ".join(f"{k} = ?" for k in filtered)
    vals = list(filtered.values()) + [inbox_id]
    await conn.execute(f"UPDATE inbox_messages SET {cols} WHERE id = ?", vals)
    await conn.commit()


async def mark_inbox_message_failed(
    conn: aiosqlite.Connection,
    message_id: int,
    error_text: str = "",
    *,
    user_id: Optional[int] = None,
) -> None:
    """Пометить входящее сообщение статусом 'failed' с текстом ошибки."""
    now = utc_now_str()
    err = str(error_text or "").strip()[:500]
    where = "id = ? AND user_id = ?" if user_id is not None else "id = ?"
    params: Tuple[Any, ...] = (
        (int(message_id), int(user_id)) if user_id is not None else (int(message_id),)
    )
    if err:
        await conn.execute(
            f"UPDATE inbox_messages SET status = 'failed', llm_error = ?, updated_at = ? WHERE {where}",
            (err, now, *params),
        )
    else:
        await conn.execute(
            f"UPDATE inbox_messages SET status = 'failed', updated_at = ? WHERE {where}",
            (now, *params),
        )
    await conn.commit()


async def recover_stuck_inbox_messages(
    conn: aiosqlite.Connection,
    *,
    older_than_sec: int = 120,
    limit: int = 20,
    now_utc: Optional[datetime.datetime] = None,
) -> List[Dict[str, Any]]:
    """Найти и перевести в 'failed' зависшие inbox_messages в статусе 'received' старше older_than_sec."""
    now_dt = now_utc or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    if now_dt.tzinfo is not None:
        now_dt = now_dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    cutoff_iso = (now_dt - datetime.timedelta(seconds=max(1, int(older_than_sec)))).isoformat()
    cur = await conn.execute(
        """
        SELECT * FROM inbox_messages
        WHERE status = 'received'
          AND COALESCE(NULLIF(updated_at, ''), created_at) <= ?
        ORDER BY id ASC
        LIMIT ?
        """,
        (cutoff_iso, max(1, int(limit))),
    )
    rows = rows_to_dicts(await cur.fetchall())
    if not rows:
        return []
    now_iso = now_dt.isoformat()
    ids = [int(r["id"]) for r in rows]
    marks = ",".join("?" for _ in ids)
    await conn.execute(
        f"""
        UPDATE inbox_messages
        SET status = 'failed',
            llm_error = CASE WHEN COALESCE(llm_error, '') = '' THEN 'recovered_stuck_received' ELSE llm_error END,
            updated_at = ?
        WHERE id IN ({marks}) AND status = 'received'
        """,
        (now_iso, *ids),
    )
    await conn.commit()
    for r in rows:
        r["status"] = "failed"
        if not r.get("llm_error"):
            r["llm_error"] = "recovered_stuck_received"
        r["updated_at"] = now_iso
    return rows


async def list_inbox_messages(
    conn: aiosqlite.Connection, user_id: int, limit: int = 20
) -> List[Dict[str, Any]]:
    cursor = await conn.execute(
        "SELECT * FROM inbox_messages WHERE user_id = ? ORDER BY id DESC LIMIT ?",
        (user_id, limit),
    )
    return rows_to_dicts(await cursor.fetchall())


async def create_journal_entry(
    conn: aiosqlite.Connection,
    *,
    user_id: int,
    entry_type: str,
    entry_date: str,
    source: str,
    user_text: str,
    title: str,
    model_note: str = "",
    tags: Optional[List[str]] = None,
    inbox_message_id: Optional[int] = None,
) -> int:
    now = utc_now_str()
    tags_json = json.dumps(tags or [], ensure_ascii=False)
    cursor = await conn.execute(
        """
        INSERT INTO journal_entries
        (user_id, inbox_message_id, entry_type, entry_date, source, user_text, title, model_note, tags_json, is_deleted, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
        """,
        (
            user_id,
            inbox_message_id,
            entry_type,
            entry_date,
            source,
            user_text.strip(),
            title.strip(),
            (model_note or "").strip(),
            tags_json,
            now,
            now,
        ),
    )
    await conn.commit()
    return int(cursor.lastrowid)


async def get_journal_entry(
    conn: aiosqlite.Connection, user_id: int, entry_id: int
) -> Optional[Dict[str, Any]]:
    cursor = await conn.execute(
        "SELECT * FROM journal_entries WHERE id = ? AND user_id = ? AND is_deleted = 0",
        (entry_id, user_id),
    )
    row = await cursor.fetchone()
    return row_to_dict(row) if row else None


async def list_journal_entries(
    conn: aiosqlite.Connection,
    user_id: int,
    entry_type: Optional[str] = None,
    limit: int = 15,
) -> List[Dict[str, Any]]:
    if entry_type:
        cursor = await conn.execute(
            """
            SELECT * FROM journal_entries
            WHERE user_id = ? AND is_deleted = 0 AND entry_type = ?
            ORDER BY id DESC LIMIT ?
            """,
            (user_id, entry_type, limit),
        )
    else:
        cursor = await conn.execute(
            """
            SELECT * FROM journal_entries
            WHERE user_id = ? AND is_deleted = 0
            ORDER BY id DESC LIMIT ?
            """,
            (user_id, limit),
        )
    return rows_to_dicts(await cursor.fetchall())


async def search_journal_entries(
    conn: aiosqlite.Connection,
    user_id: int,
    query: str,
    limit: int = 15,
) -> List[Dict[str, Any]]:
    needle = (query or "").strip().casefold()
    if not needle:
        return await list_journal_entries(conn, user_id, limit=limit)
    cursor = await conn.execute(
        "SELECT * FROM journal_entries WHERE user_id = ? AND is_deleted = 0 ORDER BY id DESC",
        (user_id,),
    )
    all_rows = rows_to_dicts(await cursor.fetchall())
    matches: List[Dict[str, Any]] = []
    for row in all_rows:
        haystack = " ".join(
            [
                str(row.get("user_text") or ""),
                str(row.get("title") or ""),
                str(row.get("model_note") or ""),
                str(row.get("tags_json") or ""),
            ]
        )
        if _haystack_matches_query(haystack, needle):
            matches.append(row)
            if len(matches) >= limit:
                break
    return matches


async def search_user_notes(
    conn: aiosqlite.Connection,
    user_id: int,
    query: str,
    limit: int = 10,
) -> List[Dict[str, Any]]:
    """Поиск по дневнику, активным действиям входящих и сырым входящим сообщениям."""
    needle = (query or "").strip()
    if not needle:
        rows = await list_journal_entries(conn, user_id, limit=limit)
        return [
            {
                "entry_date": r.get("entry_date") or "",
                "source": r.get("source") or "text",
                "title": r.get("title") or "",
                "user_text": r.get("user_text") or "",
                "kind": r.get("entry_type") or "diary",
            }
            for r in rows
        ]

    results: List[Dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    matched_inbox_ids: set[int] = set()

    def _add_result(entry_date: str, source: str, title: str, user_text: str, kind: str) -> bool:
        norm = re.sub(
            r"\s+",
            " ",
            re.sub(r"[^\w\s]+", " ", (user_text or title).casefold().replace("ё", "е")),
        ).strip()
        key = (entry_date, norm)
        if key in seen_keys:
            return False
        seen_keys.add(key)
        results.append(
            {
                "entry_date": entry_date,
                "source": source,
                "title": title,
                "user_text": user_text,
                "kind": kind,
            }
        )
        return len(results) >= limit

    # 1. journal_entries (не удалённые)
    j_cur = await conn.execute(
        "SELECT * FROM journal_entries WHERE user_id = ? AND is_deleted = 0 ORDER BY id DESC",
        (user_id,),
    )
    for row in rows_to_dicts(await j_cur.fetchall()):
        hay = " ".join(
            [
                str(row.get("user_text") or ""),
                str(row.get("title") or ""),
                str(row.get("model_note") or ""),
                str(row.get("tags_json") or ""),
            ]
        )
        if _haystack_matches_query(hay, needle):
            if row.get("inbox_message_id"):
                matched_inbox_ids.add(int(row["inbox_message_id"]))
            if _add_result(
                str(row.get("entry_date") or ""),
                str(row.get("source") or "text"),
                str(row.get("title") or ""),
                str(row.get("user_text") or ""),
                str(row.get("entry_type") or "diary"),
            ):
                return results

    # 2. Активные inbox_actions
    a_cur = await conn.execute(
        """
        SELECT a.*, m.local_date, m.source AS msg_source
        FROM inbox_actions a
        LEFT JOIN inbox_messages m ON m.id = a.inbox_message_id
        WHERE a.user_id = ? AND a.status IN ('active', 'clarifying')
        ORDER BY a.id DESC
        """,
        (user_id,),
    )
    for row in rows_to_dicts(await a_cur.fetchall()):
        hay = f"{row.get('title') or ''} {row.get('source_quote') or ''}"
        if _haystack_matches_query(hay, needle):
            if row.get("inbox_message_id"):
                matched_inbox_ids.add(int(row["inbox_message_id"]))
            edate = str(row.get("local_date") or str(row.get("created_at") or "")[:10])
            if _add_result(
                edate,
                str(row.get("msg_source") or "text"),
                str(row.get("title") or ""),
                str(row.get("source_quote") or row.get("title") or ""),
                str(row.get("item_kind") or "diary"),
            ):
                return results

    # 3. Сырые inbox_messages (исключаем отменённые и служебные ответы/вопросы)
    m_cur = await conn.execute(
        """
        SELECT * FROM inbox_messages
        WHERE user_id = ?
          AND raw_text IS NOT NULL
          AND TRIM(raw_text) != ''
          AND status NOT IN ('undone', 'answered', 'replied')
        ORDER BY id DESC
        """,
        (user_id,),
    )
    for row in rows_to_dicts(await m_cur.fetchall()):
        mid = row.get("id")
        if mid and int(mid) in matched_inbox_ids:
            continue
        raw = str(row.get("raw_text") or "").strip()
        if _haystack_matches_query(raw, needle):
            edate = str(row.get("local_date") or str(row.get("created_at") or "")[:10])
            if _add_result(
                edate,
                str(row.get("source") or "text"),
                raw[:80],
                raw,
                "raw",
            ):
                return results

    return results


async def update_journal_entry(
    conn: aiosqlite.Connection, user_id: int, entry_id: int, **fields: Any
) -> None:
    filtered = {k: v for k, v in fields.items() if k in _JOURNAL_ENTRY_FIELDS}
    if not filtered:
        return
    filtered["updated_at"] = utc_now_str()
    cols = ", ".join(f"{k} = ?" for k in filtered)
    vals = list(filtered.values()) + [entry_id, user_id]
    await conn.execute(
        f"UPDATE journal_entries SET {cols} WHERE id = ? AND user_id = ?",
        vals,
    )
    await conn.commit()


async def delete_journal_entry(
    conn: aiosqlite.Connection, user_id: int, entry_id: int, hard: bool = False
) -> None:
    if hard:
        await conn.execute(
            "DELETE FROM journal_entries WHERE id = ? AND user_id = ?",
            (entry_id, user_id),
        )
    else:
        await conn.execute(
            "UPDATE journal_entries SET is_deleted = 1, updated_at = ? WHERE id = ? AND user_id = ?",
            (utc_now_str(), entry_id, user_id),
        )
    await conn.commit()


async def create_inbox_action(
    conn: aiosqlite.Connection,
    *,
    user_id: int,
    inbox_message_id: int,
    item_kind: str,
    target_table: str,
    target_id: Optional[int],
    title: str,
    source_quote: str,
    payload: Optional[Dict[str, Any]] = None,
    status: str = "active",
) -> int:
    now = utc_now_str()
    payload_json = json.dumps(payload or {}, ensure_ascii=False)
    cursor = await conn.execute(
        """
        INSERT INTO inbox_actions
        (user_id, inbox_message_id, item_kind, target_table, target_id, title, source_quote, payload_json, status, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_id,
            inbox_message_id,
            item_kind,
            target_table,
            target_id,
            title.strip(),
            source_quote.strip(),
            payload_json,
            status,
            now,
            now,
        ),
    )
    await conn.commit()
    return int(cursor.lastrowid)


async def get_inbox_action(
    conn: aiosqlite.Connection, user_id: int, action_id: int
) -> Optional[Dict[str, Any]]:
    cursor = await conn.execute(
        "SELECT * FROM inbox_actions WHERE id = ? AND user_id = ?",
        (action_id, user_id),
    )
    row = await cursor.fetchone()
    return row_to_dict(row) if row else None


async def list_inbox_actions(
    conn: aiosqlite.Connection,
    user_id: int,
    inbox_message_id: int,
    include_undone: bool = False,
) -> List[Dict[str, Any]]:
    if include_undone:
        cursor = await conn.execute(
            "SELECT * FROM inbox_actions WHERE user_id = ? AND inbox_message_id = ? ORDER BY id ASC",
            (user_id, inbox_message_id),
        )
    else:
        cursor = await conn.execute(
            """
            SELECT * FROM inbox_actions
            WHERE user_id = ? AND inbox_message_id = ? AND status != 'undone'
            ORDER BY id ASC
            """,
            (user_id, inbox_message_id),
        )
    return rows_to_dicts(await cursor.fetchall())


async def update_inbox_action(
    conn: aiosqlite.Connection, user_id: int, action_id: int, **fields: Any
) -> None:
    filtered = {k: v for k, v in fields.items() if k in _INBOX_ACTION_FIELDS}
    if not filtered:
        return
    filtered["updated_at"] = utc_now_str()
    cols = ", ".join(f"{k} = ?" for k in filtered)
    vals = list(filtered.values()) + [action_id, user_id]
    await conn.execute(
        f"UPDATE inbox_actions SET {cols} WHERE id = ? AND user_id = ?",
        vals,
    )
    await conn.commit()


async def export_user_personal_data(
    conn: aiosqlite.Connection, user_id: int
) -> Dict[str, Any]:
    """Экспорт личных записей пользователя (без токенов и данных других пользователей)."""
    inbox_cur = await conn.execute(
        "SELECT * FROM inbox_messages WHERE user_id = ? ORDER BY id ASC",
        (user_id,),
    )
    journal_cur = await conn.execute(
        "SELECT * FROM journal_entries WHERE user_id = ? AND is_deleted = 0 ORDER BY id ASC",
        (user_id,),
    )
    actions_cur = await conn.execute(
        "SELECT * FROM inbox_actions WHERE user_id = ? ORDER BY id ASC",
        (user_id,),
    )
    return {
        "exported_at": utc_now_str(),
        "inbox_messages": rows_to_dicts(await inbox_cur.fetchall()),
        "journal_entries": rows_to_dicts(await journal_cur.fetchall()),
        "inbox_actions": rows_to_dicts(await actions_cur.fetchall()),
    }


async def delete_user_personal_data(
    conn: aiosqlite.Connection, user_id: int
) -> Dict[str, int]:
    """Удалить все личные дневниковые записи, действия и сырые входящие сообщения пользователя."""
    c1 = await conn.execute("DELETE FROM inbox_actions WHERE user_id = ?", (user_id,))
    c2 = await conn.execute("DELETE FROM journal_entries WHERE user_id = ?", (user_id,))
    c3 = await conn.execute("DELETE FROM inbox_messages WHERE user_id = ?", (user_id,))
    await conn.commit()
    return {
        "inbox_actions": int(c1.rowcount or 0),
        "journal_entries": int(c2.rowcount or 0),
        "inbox_messages": int(c3.rowcount or 0),
    }
