"""Репозиторий кармы, Пульса дня, памяти профиля и переноса задач плана дня."""

from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional, Tuple

import aiosqlite

from db.repos.common import _haystack_matches_query, _normalize_task_tokens, utc_now_str
from db.repos.day_plan_repo import list_day_plan_items
from utils.rows import row_to_dict, rows_to_dicts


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
    existing = await get_pulse_checkin(conn, user_id, local_date, slot_key)
    if existing:
        return existing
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


async def list_pulse_checkins_range(
    conn: aiosqlite.Connection, user_id: int, date_from: str, date_to: str
) -> List[Dict[str, Any]]:
    """Вернуть чек-ины Пульса пользователя за диапазон локальных дат [date_from, date_to]."""
    rows = await conn.execute_fetchall(
        """
        SELECT * FROM pulse_checkins
        WHERE user_id = ? AND local_date >= ? AND local_date <= ?
        ORDER BY local_date ASC, scheduled_at_utc ASC, id ASC
        """,
        (int(user_id), str(date_from), str(date_to)),
    )
    return rows_to_dicts(rows)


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

    uid = int(user_id)
    tgt = str(target_date)
    src_cur = await conn.execute(
        """
        SELECT dpi.id, dpi.title
        FROM day_plans dp
        JOIN day_plan_items dpi ON dpi.plan_id = dp.id
        WHERE dp.user_id = ? AND dp.plan_date >= ? AND dp.plan_date < ? AND COALESCE(dpi.done, 0) = 0
        ORDER BY dp.plan_date ASC, dpi.is_important DESC, dpi.id ASC
        """,
        (uid, min_date, tgt),
    )
    overdue_rows = rows_to_dicts(await src_cur.fetchall())
    if not overdue_rows:
        return 0

    plan_cur = await conn.execute(
        "SELECT id FROM day_plans WHERE user_id = ? AND plan_date = ?",
        (uid, tgt),
    )
    plan_row = await plan_cur.fetchone()
    existing_titles: set[str] = set()
    if plan_row:
        existing_cur = await conn.execute(
            "SELECT title FROM day_plan_items WHERE plan_id = ?",
            (int(plan_row["id"]),),
        )
        existing_titles = {
            str(r["title"] or "").strip().lower() for r in await existing_cur.fetchall()
        }

    ids_to_move: list[int] = []
    for item in overdue_rows:
        title = str(item.get("title") or "").strip()
        key = title.lower()
        if not title or key in existing_titles:
            continue
        existing_titles.add(key)
        ids_to_move.append(int(item["id"]))

    if not ids_to_move:
        return 0

    now = utc_now_str()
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
            (uid, tgt, now, now),
        )
        target_plan_id = int(ins_cur.lastrowid)

    for i in range(0, len(ids_to_move), 500):
        chunk = ids_to_move[i : i + 500]
        placeholders = ",".join("?" for _ in chunk)
        await conn.execute(
            f"UPDATE day_plan_items SET plan_id = ?, updated_at = ? WHERE id IN ({placeholders})",
            (target_plan_id, now, *chunk),
        )
    await conn.commit()
    return len(ids_to_move)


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


async def find_open_day_plan_item_by_title(
    conn: aiosqlite.Connection,
    user_id: int,
    query: str,
    local_date: str,
) -> Optional[Dict[str, Any]]:
    """Найти незакрытый пункт плана дня за сегодня, завтра или последние 7 дней по названию/основам."""
    q_clean, q_stems = _normalize_task_tokens(query)
    if not q_clean and not q_stems:
        return None

    dates_to_check: List[str] = [local_date]
    try:
        base_d = datetime.date.fromisoformat(local_date)
        dates_to_check.append((base_d + datetime.timedelta(days=1)).isoformat())
        for delta in range(1, 8):
            dates_to_check.append((base_d - datetime.timedelta(days=delta)).isoformat())
    except Exception:
        pass

    q_stem_set = set(q_stems)
    strong_q_stems = {s for s in q_stems if len(s) >= 3}
    best_partial: Optional[Tuple[int, Dict[str, Any]]] = None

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
        # 3. Пересечение основ (subset или сильное частичное совпадение)
        if q_stem_set:
            for row in rows:
                _, t_stems = _normalize_task_tokens(str(row.get("title") or ""))
                t_stem_set = set(t_stems)
                if not t_stem_set:
                    continue
                if q_stem_set.issubset(t_stem_set) or t_stem_set.issubset(q_stem_set):
                    return row
                overlap = len(strong_q_stems & t_stem_set)
                if overlap >= 1 and (best_partial is None or overlap > best_partial[0]):
                    best_partial = (overlap, row)
    return best_partial[1] if best_partial else None
