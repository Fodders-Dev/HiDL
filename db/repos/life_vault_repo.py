"""Репозиторий «Памяти жизни» (life_vault_items) и алертов."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

import aiosqlite

from db.repos.common import _safe_json_dict, _safe_json_list, get_or_create_household, utc_now_str
from utils.rows import row_to_dict


# --- Life Vault Items (Wave 3: Where / Medkit / Health / Gifts / Warranties / Couple) ---

LIFE_VAULT_KINDS = ("place", "medkit", "health_doc", "person_gift", "warranty_sub", "couple_wish")
LIFE_VAULT_HOUSEHOLD_DEFAULT_KINDS = {"place", "medkit", "couple_wish"}
LIFE_VAULT_PRIVATE_ONLY_KINDS = {"health_doc"}


def _life_vault_row_to_dict(row: Any) -> Dict[str, Any]:
    d = row_to_dict(row)
    kind = str(d.get("kind") or "place")
    scope = "personal" if kind in LIFE_VAULT_PRIVATE_ONLY_KINDS else str(d.get("scope") or "personal")
    return {
        "id": int(d["id"]),
        "user_id": int(d["user_id"]),
        "owner_id": int(d["user_id"]),
        "household_id": int(d["household_id"]) if d.get("household_id") is not None else None,
        "kind": kind,
        "scope": scope,
        "title": str(d.get("title") or ""),
        "subject": str(d.get("subject") or ""),
        "details": str(d.get("details") or ""),
        "tags": _safe_json_list(d.get("tags_json"), []),
        "meta": _safe_json_dict(d.get("meta_json")),
        "telegram_file_id": str(d.get("telegram_file_id") or ""),
        "event_date": str(d.get("event_date") or ""),
        "status": str(d.get("status") or "active"),
        "created_at": str(d.get("created_at") or ""),
        "updated_at": str(d.get("updated_at") or ""),
    }


async def create_life_vault_item(
    conn: aiosqlite.Connection,
    user_id: int,
    *,
    kind: str,
    title: str,
    scope: Optional[str] = None,
    subject: str = "",
    details: str = "",
    tags: Optional[List[str]] = None,
    meta: Optional[Dict[str, Any]] = None,
    telegram_file_id: str = "",
    event_date: str = "",
    status: str = "active",
) -> Dict[str, Any]:
    uid = int(user_id)
    eff_kind = kind if kind in LIFE_VAULT_KINDS else "place"
    if eff_kind in LIFE_VAULT_PRIVATE_ONLY_KINDS:
        eff_scope = "personal"
    elif scope in {"personal", "household"}:
        eff_scope = scope
    else:
        eff_scope = "household" if eff_kind in LIFE_VAULT_HOUSEHOLD_DEFAULT_KINDS else "personal"
    hid = await get_or_create_household(conn, uid)
    now = utc_now_str()
    clean_title = (str(title or "Запись").strip() or "Запись")[:100]
    eff_status = status if status in {"active", "archived"} else "active"
    cur = await conn.execute(
        """
        INSERT INTO life_vault_items (
            user_id, household_id, kind, scope, title, subject, details,
            tags_json, meta_json, telegram_file_id, event_date, status, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            uid,
            hid,
            eff_kind,
            eff_scope,
            clean_title,
            str(subject or "").strip()[:80],
            str(details or "").strip()[:600],
            json.dumps(_safe_json_list(tags, []), ensure_ascii=False),
            json.dumps(meta if isinstance(meta, dict) else {}, ensure_ascii=False),
            str(telegram_file_id or "").strip(),
            str(event_date or "").strip()[:20],
            eff_status,
            now,
            now,
        ),
    )
    await conn.commit()
    return await get_life_vault_item(conn, uid, int(cur.lastrowid)) or {}


async def list_life_vault_items(
    conn: aiosqlite.Connection,
    user_id: int,
    *,
    kind: Optional[str] = None,
    status: str = "active",
    include_household: bool = True,
    limit: int = 100,
    offset: int = 0,
) -> List[Dict[str, Any]]:
    uid = int(user_id)
    hid = await get_or_create_household(conn, uid) if include_household else None
    if include_household and hid is not None:
        access_clause = "(user_id = ? OR (household_id = ? AND scope = 'household' AND kind <> 'health_doc'))"
        params: List[Any] = [uid, int(hid)]
    else:
        access_clause = "user_id = ?"
        params = [uid]
    clauses = [access_clause, "status = ?"]
    params.append(status if status in {"active", "archived"} else "active")
    if kind and kind in LIFE_VAULT_KINDS:
        clauses.append("kind = ?")
        params.append(kind)
    where = " AND ".join(clauses)
    params.extend([max(1, int(limit or 100)), max(0, int(offset or 0))])
    cur = await conn.execute(
        f"SELECT * FROM life_vault_items WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?",
        tuple(params),
    )
    return [_life_vault_row_to_dict(r) for r in await cur.fetchall()]


async def get_life_vault_item(
    conn: aiosqlite.Connection,
    user_id: int,
    item_id: int,
) -> Optional[Dict[str, Any]]:
    uid = int(user_id)
    hid = await get_or_create_household(conn, uid)
    cur = await conn.execute(
        """
        SELECT * FROM life_vault_items
        WHERE id = ?
          AND (user_id = ? OR (household_id = ? AND scope = 'household' AND kind <> 'health_doc'))
        """,
        (int(item_id), uid, int(hid)),
    )
    row = await cur.fetchone()
    return _life_vault_row_to_dict(row) if row else None


async def search_life_vault_items(
    conn: aiosqlite.Connection,
    user_id: int,
    query: str,
    *,
    kind: Optional[str] = None,
    limit: int = 15,
) -> List[Dict[str, Any]]:
    rows = await list_life_vault_items(conn, user_id, kind=kind, status="active", include_household=True, limit=150)
    q = str(query or "").strip().casefold().replace("ё", "е")
    if not q:
        return rows[:limit]
    tokens = [w for w in re.findall(r"[a-zа-я0-9]+", q) if len(w) >= 2]
    scored: List[Tuple[int, Dict[str, Any]]] = []
    for item in rows:
        blob = " ".join([
            item.get("title") or "",
            item.get("subject") or "",
            item.get("details") or "",
            " ".join(item.get("tags") or []),
        ]).casefold().replace("ё", "е")
        if q in blob:
            score = 100 + len(q)
        else:
            score = sum(12 for t in tokens if t in blob or (len(t) >= 4 and t[:-1] in blob))
        if score > 0:
            scored.append((score, item))
    scored.sort(key=lambda pair: (-pair[0], -int(pair[1]["id"])))
    return [it for _, it in scored[:limit]]


async def update_life_vault_item(
    conn: aiosqlite.Connection,
    user_id: int,
    item_id: int,
    *,
    title: Optional[str] = None,
    subject: Optional[str] = None,
    details: Optional[str] = None,
    event_date: Optional[str] = None,
    tags: Optional[List[str]] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    uid = int(user_id)
    iid = int(item_id)
    cur = await conn.execute(
        "SELECT * FROM life_vault_items WHERE user_id = ? AND id = ?",
        (uid, iid),
    )
    row = await cur.fetchone()
    if not row:
        return None
    existing = _life_vault_row_to_dict(row)
    new_title = (str(title).strip()[:100] if title is not None and str(title).strip() else existing["title"])
    new_subject = str(subject).strip()[:80] if subject is not None else existing["subject"]
    new_details = str(details).strip()[:600] if details is not None else existing["details"]
    new_date = str(event_date).strip()[:20] if event_date is not None else existing["event_date"]
    new_tags = _safe_json_list(tags, existing["tags"]) if tags is not None else existing["tags"]
    new_meta = meta if isinstance(meta, dict) else existing["meta"]
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE life_vault_items
        SET title = ?, subject = ?, details = ?, event_date = ?, tags_json = ?, meta_json = ?, updated_at = ?
        WHERE user_id = ? AND id = ?
        """,
        (
            new_title,
            new_subject,
            new_details,
            new_date,
            json.dumps(new_tags, ensure_ascii=False),
            json.dumps(new_meta, ensure_ascii=False),
            now,
            uid,
            iid,
        ),
    )
    await conn.commit()
    return await get_life_vault_item(conn, uid, iid)


async def toggle_life_vault_scope(
    conn: aiosqlite.Connection,
    user_id: int,
    item_id: int,
) -> Dict[str, Any]:
    uid = int(user_id)
    iid = int(item_id)
    cur = await conn.execute(
        "SELECT * FROM life_vault_items WHERE user_id = ? AND id = ?",
        (uid, iid),
    )
    row = await cur.fetchone()
    if not row:
        return {"ok": False, "error": "not_owner_or_missing"}
    item = _life_vault_row_to_dict(row)
    if item["kind"] in LIFE_VAULT_PRIVATE_ONLY_KINDS:
        return {"ok": False, "error": "private_kind"}
    new_scope = "personal" if item["scope"] == "household" else "household"
    now = utc_now_str()
    await conn.execute(
        "UPDATE life_vault_items SET scope = ?, updated_at = ? WHERE user_id = ? AND id = ?",
        (new_scope, now, uid, iid),
    )
    await conn.commit()
    updated = await get_life_vault_item(conn, uid, iid)
    return {"ok": True, "item": updated}


async def set_life_vault_status(
    conn: aiosqlite.Connection,
    user_id: int,
    item_id: int,
    status: str,
) -> Optional[Dict[str, Any]]:
    if status not in {"active", "archived"}:
        return None
    uid = int(user_id)
    iid = int(item_id)
    now = utc_now_str()
    cur = await conn.execute(
        "UPDATE life_vault_items SET status = ?, updated_at = ? WHERE user_id = ? AND id = ?",
        (status, now, uid, iid),
    )
    await conn.commit()
    if (cur.rowcount or 0) <= 0:
        return None
    return await get_life_vault_item(conn, uid, iid)


async def delete_life_vault_item(conn: aiosqlite.Connection, user_id: int, item_id: int) -> bool:
    cur = await conn.execute(
        "DELETE FROM life_vault_items WHERE user_id = ? AND id = ?",
        (int(user_id), int(item_id)),
    )
    await conn.commit()
    return (cur.rowcount or 0) > 0


async def list_upcoming_vault_alerts(
    conn: aiosqlite.Connection,
    *,
    today_str: str,
    until_str: str,
    limit: int = 50,
) -> List[Dict[str, Any]]:
    cur = await conn.execute(
        """
        SELECT v.*, u.telegram_id, u.timezone, u.pause_until, u.quiet_mode
        FROM life_vault_items v
        JOIN users u ON u.id = v.user_id
        WHERE v.status = 'active'
          AND v.event_date <> ''
          AND v.event_date >= ?
          AND v.event_date <= ?
        ORDER BY v.event_date ASC, v.id ASC
        LIMIT ?
        """,
        (today_str, until_str, max(1, int(limit or 50))),
    )
    out: List[Dict[str, Any]] = []
    for row in await cur.fetchall():
        d = _life_vault_row_to_dict(row)
        d["telegram_id"] = int(row["telegram_id"])
        d["timezone"] = str(row["timezone"] or "UTC")
        d["pause_until"] = str(row["pause_until"] or "")
        d["quiet_mode"] = int(row["quiet_mode"] or 0)
        out.append(d)
    return out


async def mark_vault_alert_sent(conn: aiosqlite.Connection, item_id: int, alert_key: str) -> None:
    cur = await conn.execute(
        "SELECT meta_json FROM life_vault_items WHERE id = ?",
        (int(item_id),),
    )
    row = await cur.fetchone()
    if not row:
        return
    meta = _safe_json_dict(row["meta_json"])
    meta["alert_sent_key"] = str(alert_key)
    await conn.execute(
        "UPDATE life_vault_items SET meta_json = ?, updated_at = ? WHERE id = ?",
        (json.dumps(meta, ensure_ascii=False), utc_now_str(), int(item_id)),
    )
    await conn.commit()

