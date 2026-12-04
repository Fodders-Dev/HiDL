"""Репозиторий семейных опросов ужина, запросов, заботливых пинков и сводок."""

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

# --- Household Stage 2: dinner polls, requests, care nudges, weekly stats ---


def _decode_dinner_poll(row: Optional[aiosqlite.Row | Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not row:
        return None
    d = row_to_dict(row)
    try:
        d["options"] = json.loads(d.get("options_json") or "[]")
    except Exception:
        d["options"] = []
    try:
        votes_raw = json.loads(d.get("votes_json") or "{}")
        d["votes"] = {str(k): int(v) for k, v in votes_raw.items()} if isinstance(votes_raw, dict) else {}
    except Exception:
        d["votes"] = {}
    return d


async def create_dinner_poll(
    conn: aiosqlite.Connection,
    household_id: int,
    created_by_user_id: int,
    local_date: str,
    options: List[Dict[str, Any]],
) -> Dict[str, Any]:
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE household_dinner_polls
        SET status = 'closed', updated_at = ?
        WHERE household_id = ? AND local_date = ? AND status = 'open'
        """,
        (now, int(household_id), str(local_date)),
    )
    cur = await conn.execute(
        """
        INSERT INTO household_dinner_polls (
            household_id, created_by_user_id, local_date, options_json,
            votes_json, status, winner_recipe_id, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, '{}', 'open', '', ?, ?)
        """,
        (
            int(household_id),
            int(created_by_user_id),
            str(local_date),
            json.dumps(options, ensure_ascii=False),
            now,
            now,
        ),
    )
    await conn.commit()
    return await get_dinner_poll(conn, int(cur.lastrowid))  # type: ignore[return-value]


async def get_dinner_poll(
    conn: aiosqlite.Connection, poll_id: int
) -> Optional[Dict[str, Any]]:
    cur = await conn.execute("SELECT * FROM household_dinner_polls WHERE id = ?", (int(poll_id),))
    return _decode_dinner_poll(await cur.fetchone())


async def get_latest_open_dinner_poll(
    conn: aiosqlite.Connection, household_id: int, local_date: str
) -> Optional[Dict[str, Any]]:
    cur = await conn.execute(
        """
        SELECT * FROM household_dinner_polls
        WHERE household_id = ? AND local_date = ? AND status = 'open'
        ORDER BY id DESC LIMIT 1
        """,
        (int(household_id), str(local_date)),
    )
    return _decode_dinner_poll(await cur.fetchone())


async def vote_dinner_poll(
    conn: aiosqlite.Connection, poll_id: int, user_id: int, option_idx: int
) -> Optional[Dict[str, Any]]:
    poll = await get_dinner_poll(conn, poll_id)
    if not poll:
        return None
    options = poll.get("options") or []
    if option_idx < 0 or option_idx >= len(options):
        return poll
    votes = dict(poll.get("votes") or {})
    votes[str(int(user_id))] = int(option_idx)
    now = utc_now_str()
    await conn.execute(
        "UPDATE household_dinner_polls SET votes_json = ?, updated_at = ? WHERE id = ?",
        (json.dumps(votes, ensure_ascii=False), now, int(poll_id)),
    )
    await conn.commit()
    return await get_dinner_poll(conn, poll_id)


async def decide_dinner_poll(
    conn: aiosqlite.Connection, poll_id: int, option_idx: int
) -> Optional[Dict[str, Any]]:
    poll = await get_dinner_poll(conn, poll_id)
    if not poll:
        return None
    options = poll.get("options") or []
    if option_idx < 0 or option_idx >= len(options):
        return poll
    winner_id = str(options[option_idx].get("id") or "")
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE household_dinner_polls
        SET status = 'decided', winner_recipe_id = ?, updated_at = ?
        WHERE id = ?
        """,
        (winner_id, now, int(poll_id)),
    )
    await conn.commit()
    return await get_dinner_poll(conn, poll_id)


async def create_household_request(
    conn: aiosqlite.Connection,
    household_id: int,
    from_user_id: int,
    from_name: str,
    text: str,
    *,
    kind: str = "request",
    to_user_id: Optional[int] = None,
    status: str = "open",
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    now = (
        now_utc.astimezone(datetime.timezone.utc).replace(tzinfo=None).isoformat()
        if (now_utc and now_utc.tzinfo is not None)
        else (now_utc.isoformat() if now_utc else utc_now_str())
    )
    cur = await conn.execute(
        """
        INSERT INTO household_requests (
            household_id, from_user_id, from_name, to_user_id, kind,
            text, status, response_note, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, ?)
        """,
        (
            int(household_id),
            int(from_user_id),
            str(from_name or "").strip(),
            int(to_user_id) if to_user_id is not None else None,
            str(kind or "request").strip(),
            str(text or "").strip(),
            str(status or "open").strip(),
            now,
            now,
        ),
    )
    await conn.commit()
    return await get_household_request(conn, int(cur.lastrowid))  # type: ignore[return-value]


async def get_household_request(
    conn: aiosqlite.Connection, req_id: int
) -> Optional[Dict[str, Any]]:
    cur = await conn.execute("SELECT * FROM household_requests WHERE id = ?", (int(req_id),))
    row = await cur.fetchone()
    return row_to_dict(row) if row else None


async def list_household_requests(
    conn: aiosqlite.Connection,
    household_id: int,
    *,
    kind: Optional[str] = "request",
    statuses: Optional[tuple[str, ...]] = ("open", "accepted", "snoozed"),
    limit: int = 20,
) -> List[Dict[str, Any]]:
    conds = ["household_id = ?"]
    params: list[Any] = [int(household_id)]
    if kind:
        conds.append("kind = ?")
        params.append(kind)
    if statuses:
        placeholders = ",".join("?" for _ in statuses)
        conds.append(f"status IN ({placeholders})")
        params.extend(statuses)
    params.append(int(limit))
    rows = await conn.execute_fetchall(
        f"""
        SELECT * FROM household_requests
        WHERE {' AND '.join(conds)}
        ORDER BY id DESC LIMIT ?
        """,
        params,
    )
    return rows_to_dicts(rows)


async def update_household_request_status(
    conn: aiosqlite.Connection,
    household_id: int,
    req_id: int,
    status: str,
    *,
    response_note: str = "",
    snooze_until_utc: Optional[str] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Optional[Dict[str, Any]]:
    now_dt = now_utc or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    if now_dt.tzinfo is not None:
        now_dt = now_dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    now = now_dt.isoformat()
    if str(status) == "snoozed":
        eff_snooze = snooze_until_utc or (now_dt + datetime.timedelta(minutes=30)).isoformat()
    else:
        eff_snooze = ""
    await conn.execute(
        """
        UPDATE household_requests
        SET status = ?, response_note = ?, snooze_until_utc = ?, updated_at = ?
        WHERE id = ? AND household_id = ?
        """,
        (str(status), str(response_note or ""), eff_snooze, now, int(req_id), int(household_id)),
    )
    await conn.commit()
    return await get_household_request(conn, req_id)


async def list_due_snoozed_household_requests(
    conn: aiosqlite.Connection,
    now_utc: Optional[datetime.datetime] = None,
) -> List[Dict[str, Any]]:
    """Вернуть отложенные просьбы дома, чей 30-минутный таймер уже истёк."""
    now_dt = now_utc or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    if now_dt.tzinfo is not None:
        now_dt = now_dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    now_iso = now_dt.isoformat()
    cur = await conn.execute(
        """
        SELECT * FROM household_requests
        WHERE status = 'snoozed'
          AND snooze_until_utc IS NOT NULL
          AND snooze_until_utc != ''
          AND datetime(snooze_until_utc) <= datetime(?)
        ORDER BY id ASC
        """,
        (now_iso,),
    )
    return rows_to_dicts(await cur.fetchall())


async def recent_household_nudge_exists(
    conn: aiosqlite.Connection,
    household_id: int,
    from_user_id: int,
    kind: str,
    *,
    within_hours: int = 2,
    now_utc: Optional[datetime.datetime] = None,
) -> bool:
    now = now_utc or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    if now.tzinfo is not None:
        now = now.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    cutoff = (now - datetime.timedelta(hours=max(1, int(within_hours)))).isoformat()
    cur = await conn.execute(
        """
        SELECT 1 FROM household_requests
        WHERE household_id = ? AND from_user_id = ? AND kind = ?
          AND datetime(created_at) >= datetime(?)
        LIMIT 1
        """,
        (int(household_id), int(from_user_id), str(kind), cutoff),
    )
    return (await cur.fetchone()) is not None


async def count_household_weekly_activity(
    conn: aiosqlite.Connection,
    household_id: int,
    *,
    since_date: str,
    since_utc_iso: str,
) -> Dict[str, Any]:
    hid = int(household_id)
    task_rows = rows_to_dicts(
        await conn.execute_fetchall(
            """
            SELECT last_done_by_user_id, COALESCE(NULLIF(last_done_by_name, ''), 'Участник') AS actor_name,
                   COUNT(*) AS cnt
            FROM regular_tasks
            WHERE household_id = ? AND last_done_date >= ? AND (is_active IS NULL OR is_active=1)
            GROUP BY last_done_by_user_id, actor_name
            """,
            (hid, since_date),
        )
    )
    done_tasks_total = sum(int(r.get("cnt") or 0) for r in task_rows)
    by_actor = {str(r["actor_name"]): int(r["cnt"]) for r in task_rows if int(r.get("cnt") or 0) > 0}

    cur_req_done = await conn.execute(
        """
        SELECT COUNT(*) FROM household_requests
        WHERE household_id = ? AND kind = 'request' AND status = 'done'
          AND datetime(updated_at) >= datetime(?)
        """,
        (hid, since_utc_iso),
    )
    done_requests = int((await cur_req_done.fetchone())[0])

    cur_req_open = await conn.execute(
        """
        SELECT COUNT(*) FROM household_requests
        WHERE household_id = ? AND kind = 'request' AND status IN ('open', 'accepted', 'snoozed')
        """,
        (hid,),
    )
    open_requests = int((await cur_req_open.fetchone())[0])

    cur_thanks = await conn.execute(
        """
        SELECT COUNT(*) FROM household_requests
        WHERE household_id = ? AND kind = 'nudge_thanks' AND datetime(created_at) >= datetime(?)
        """,
        (hid, since_utc_iso),
    )
    thanks_count = int((await cur_thanks.fetchone())[0])

    cur_nudges = await conn.execute(
        """
        SELECT COUNT(*) FROM household_requests
        WHERE household_id = ? AND kind LIKE 'nudge_%' AND datetime(created_at) >= datetime(?)
        """,
        (hid, since_utc_iso),
    )
    nudges_count = int((await cur_nudges.fetchone())[0])

    cur_exp = await conn.execute(
        """
        SELECT COALESCE(SUM(amount), 0) FROM expenses
        WHERE household_id = ? AND scope = 'household' AND datetime(created_at) >= datetime(?)
        """,
        (hid, since_utc_iso),
    )
    expenses_7d = float((await cur_exp.fetchone())[0] or 0.0)

    return {
        "done_tasks_total": done_tasks_total,
        "done_tasks_by_actor": by_actor,
        "done_requests": done_requests,
        "open_requests": open_requests,
        "thanks_count": thanks_count,
        "nudges_count": nudges_count,
        "expenses_7d": round(expenses_7d, 2),
    }
