"""Репозиторий умного гардероба (wardrobe_items)."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import aiosqlite

from db.repos.common import _safe_json_dict, _safe_json_list, utc_now_str
from utils.rows import row_to_dict


# --- Wardrobe Items (Wave 2, strictly personal user_id ownership) ---

WARDROBE_CATEGORIES = ("top", "bottom", "outerwear", "shoes", "dress", "accessory")
WARDROBE_STATUSES = ("clean", "laundry", "archived")



def _wardrobe_row_to_dict(row: Any) -> Dict[str, Any]:
    d = row_to_dict(row)
    return {
        "id": int(d["id"]),
        "user_id": int(d["user_id"]),
        "owner_id": int(d["user_id"]),
        "title": str(d.get("title") or "Вещь"),
        "category": str(d.get("category") or "top"),
        "color": str(d.get("color") or ""),
        "seasons": _safe_json_list(d.get("seasons_json"), ["all"]),
        "styles": _safe_json_list(d.get("styles_json"), ["casual"]),
        "warmth": max(1, min(4, int(d.get("warmth") or 2))),
        "telegram_file_id": str(d.get("telegram_file_id") or ""),
        "notes": str(d.get("notes") or ""),
        "status": str(d.get("status") or "clean"),
        "wear_count": int(d.get("wear_count") or 0),
        "last_worn_at": str(d.get("last_worn_at") or ""),
        "created_at": str(d.get("created_at") or ""),
        "updated_at": str(d.get("updated_at") or ""),
    }


async def create_wardrobe_item(
    conn: aiosqlite.Connection,
    user_id: int,
    *,
    title: str,
    category: str = "top",
    color: str = "",
    seasons: Optional[List[str]] = None,
    styles: Optional[List[str]] = None,
    warmth: int = 2,
    telegram_file_id: str = "",
    notes: str = "",
    status: str = "clean",
) -> Dict[str, Any]:
    """Добавить вещь в личный гардероб пользователя."""
    uid = int(user_id)
    now = utc_now_str()
    cat = category if category in WARDROBE_CATEGORIES else "top"
    st = status if status in WARDROBE_STATUSES else "clean"
    s_list = _safe_json_list(seasons, ["all"]) or ["all"]
    st_list = _safe_json_list(styles, ["casual"]) or ["casual"]
    clean_title = (str(title or "Вещь").strip() or "Вещь")[:80]
    w_val = max(1, min(4, int(warmth or 2)))
    cur = await conn.execute(
        """
        INSERT INTO wardrobe_items (
            user_id, title, category, color, seasons_json, styles_json, warmth,
            telegram_file_id, notes, status, wear_count, last_worn_at, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '', ?, ?)
        """,
        (
            uid,
            clean_title,
            cat,
            str(color or "").strip()[:40],
            json.dumps(s_list, ensure_ascii=False),
            json.dumps(st_list, ensure_ascii=False),
            w_val,
            str(telegram_file_id or "").strip(),
            str(notes or "").strip()[:240],
            st,
            now,
            now,
        ),
    )
    await conn.commit()
    return await get_wardrobe_item(conn, uid, int(cur.lastrowid)) or {}


async def list_wardrobe_items(
    conn: aiosqlite.Connection,
    user_id: int,
    *,
    category: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 120,
    offset: int = 0,
) -> List[Dict[str, Any]]:
    """Список вещей гардероба пользователя с опциональным фильтром по категории и статусу."""
    uid = int(user_id)
    clauses = ["user_id = ?"]
    params: List[Any] = [uid]
    if category and category in WARDROBE_CATEGORIES:
        clauses.append("category = ?")
        params.append(category)
    if status and status in WARDROBE_STATUSES:
        clauses.append("status = ?")
        params.append(status)
    else:
        clauses.append("status <> 'archived'")
    where = " AND ".join(clauses)
    params.extend([max(1, int(limit or 120)), max(0, int(offset or 0))])
    cur = await conn.execute(
        f"SELECT * FROM wardrobe_items WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?",
        tuple(params),
    )
    return [_wardrobe_row_to_dict(r) for r in await cur.fetchall()]


async def get_wardrobe_item(
    conn: aiosqlite.Connection,
    user_id: int,
    item_id: int,
) -> Optional[Dict[str, Any]]:
    cur = await conn.execute(
        "SELECT * FROM wardrobe_items WHERE user_id = ? AND id = ?",
        (int(user_id), int(item_id)),
    )
    row = await cur.fetchone()
    return _wardrobe_row_to_dict(row) if row else None


async def update_wardrobe_item(
    conn: aiosqlite.Connection,
    user_id: int,
    item_id: int,
    *,
    title: Optional[str] = None,
    category: Optional[str] = None,
    color: Optional[str] = None,
    warmth: Optional[int] = None,
    seasons: Optional[List[str]] = None,
    styles: Optional[List[str]] = None,
    notes: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    uid = int(user_id)
    iid = int(item_id)
    existing = await get_wardrobe_item(conn, uid, iid)
    if not existing:
        return None
    new_title = (str(title).strip()[:80] if title is not None and str(title).strip() else existing["title"])
    new_cat = category if (category in WARDROBE_CATEGORIES) else existing["category"]
    new_color = str(color).strip()[:40] if color is not None else existing["color"]
    new_warmth = max(1, min(4, int(warmth))) if warmth is not None else existing["warmth"]
    new_seasons = _safe_json_list(seasons, existing["seasons"]) if seasons is not None else existing["seasons"]
    new_styles = _safe_json_list(styles, existing["styles"]) if styles is not None else existing["styles"]
    new_notes = str(notes).strip()[:240] if notes is not None else existing["notes"]
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE wardrobe_items
        SET title = ?, category = ?, color = ?, warmth = ?, seasons_json = ?, styles_json = ?, notes = ?, updated_at = ?
        WHERE user_id = ? AND id = ?
        """,
        (
            new_title,
            new_cat,
            new_color,
            new_warmth,
            json.dumps(new_seasons or ["all"], ensure_ascii=False),
            json.dumps(new_styles or ["casual"], ensure_ascii=False),
            new_notes,
            now,
            uid,
            iid,
        ),
    )
    await conn.commit()
    return await get_wardrobe_item(conn, uid, iid)


async def set_wardrobe_status(
    conn: aiosqlite.Connection,
    user_id: int,
    item_id: int,
    status: str,
) -> Optional[Dict[str, Any]]:
    if status not in WARDROBE_STATUSES:
        return None
    uid = int(user_id)
    iid = int(item_id)
    now = utc_now_str()
    cur = await conn.execute(
        "UPDATE wardrobe_items SET status = ?, updated_at = ? WHERE user_id = ? AND id = ?",
        (status, now, uid, iid),
    )
    await conn.commit()
    if (cur.rowcount or 0) <= 0:
        return None
    return await get_wardrobe_item(conn, uid, iid)


async def mark_wardrobe_worn(
    conn: aiosqlite.Connection,
    user_id: int,
    item_ids: List[int],
    *,
    now_iso: Optional[str] = None,
) -> int:
    clean_ids = [int(i) for i in item_ids if int(i) > 0]
    if not clean_ids:
        return 0
    uid = int(user_id)
    now = now_iso or utc_now_str()
    placeholders = ",".join("?" for _ in clean_ids)
    cur = await conn.execute(
        f"""
        UPDATE wardrobe_items
        SET wear_count = wear_count + 1, last_worn_at = ?, updated_at = ?
        WHERE user_id = ? AND id IN ({placeholders})
        """,
        (now, now, uid, *clean_ids),
    )
    await conn.commit()
    return int(cur.rowcount or 0)


async def mark_all_laundry_clean(conn: aiosqlite.Connection, user_id: int) -> int:
    uid = int(user_id)
    now = utc_now_str()
    cur = await conn.execute(
        "UPDATE wardrobe_items SET status = 'clean', updated_at = ? WHERE user_id = ? AND status = 'laundry'",
        (now, uid),
    )
    await conn.commit()
    return int(cur.rowcount or 0)


async def delete_wardrobe_item(conn: aiosqlite.Connection, user_id: int, item_id: int) -> bool:
    cur = await conn.execute(
        "DELETE FROM wardrobe_items WHERE user_id = ? AND id = ?",
        (int(user_id), int(item_id)),
    )
    await conn.commit()
    return (cur.rowcount or 0) > 0


async def count_wardrobe_summary(conn: aiosqlite.Connection, user_id: int) -> Dict[str, int]:
    cur = await conn.execute(
        "SELECT status, COUNT(*) AS cnt FROM wardrobe_items WHERE user_id = ? GROUP BY status",
        (int(user_id),),
    )
    summary = {"clean": 0, "laundry": 0, "archived": 0, "total": 0}
    for row in await cur.fetchall():
        st = str(row["status"] or "clean")
        cnt = int(row["cnt"] or 0)
        if st in summary:
            summary[st] = cnt
        if st != "archived":
            summary["total"] += cnt
    return summary

