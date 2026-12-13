"""Репозиторий продуктов на кухне (холодильник/кладовая и быстрый поиск)."""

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
from utils.time import local_date_str

# --- Продукты на кухне (pantry) ---


async def create_pantry_item(
    conn: aiosqlite.Connection,
    user_id: int,
    name: str,
    amount: float,
    unit: str,
    expires_at: Optional[str],
    category: str,
    low_threshold: Optional[float] = None,
) -> int:
    """Создать запись о продукте на кухне."""
    now = utc_now_str()
    household_id = await get_or_create_household(conn, user_id)
    low_value = float(low_threshold) if low_threshold is not None else None
    cursor = await conn.execute(
        """
        INSERT INTO pantry_items (user_id, household_id, name, amount, unit, expires_at, category, low_threshold, is_active, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
        """,
        (user_id, household_id, name.strip(), float(amount or 0), unit.strip(), expires_at, category.strip(), low_value, now, now),
    )
    await conn.commit()
    return cursor.lastrowid


def _pantry_unit_base(amount: float, unit: str) -> Tuple[float, str, str]:
    """Преобразовать вес/объём в базовые граммы/мл; вернуть (value, kind, canonical_unit)."""
    u = (unit or "шт").strip().lower().rstrip(".")
    val = float(amount or 0)
    if u in {"кг", "kg", "килограмм", "килограмма", "килограммов", "кило"}:
        return val * 1000.0, "weight", "kg"
    if u in {"г", "гр", "g", "грамм", "грамма", "граммов", "грам"}:
        return val, "weight", "g"
    if u in {"л", "l", "литр", "литра", "литров"}:
        return val * 1000.0, "volume", "l"
    if u in {"мл", "ml", "миллилитр", "миллилитра", "миллилитров"}:
        return val, "volume", "ml"
    if u in {"шт", "штука", "штуки", "штук", "штучки", "штучек", "piece", "pieces", "pcs"}:
        return val, "count", "шт"
    if u in {"уп", "упак", "упаковка", "упаковки", "упаковок", "пачка", "пачки", "пачек"}:
        return val, "other", "уп"
    if u in {"банка", "банки", "банок", "бан"}:
        return val, "other", "банка"
    return val, "other", u or "шт"


def _pantry_from_base(amount_base: float, target_unit: str) -> float:
    u = (target_unit or "").strip().lower().rstrip(".")
    if u in {"кг", "kg", "килограмм", "килограмма", "килограммов", "кило", "л", "l", "литр", "литра", "литров"}:
        return round(amount_base / 1000.0, 2)
    return round(amount_base, 2)


_OAT_MILK_EXCLUDE_WORDS = ("йогурт", "десерт", "сливк", "коктейл", "кисел", "каш", "хлоп")
_OAT_MILK_INCLUDE_WORDS = (
    "овсяное молоко",
    "молоко овсяное",
    "напиток овсяный",
    "овсяный напиток",
    "nemoloko",
    "немолоко",
)
_PANTRY_EXACT_SYNONYMS = {
    "carrot": {"морковь", "морковка", "морковь свежая", "морковь мытая"},
    "potato": {"картофель", "картошка", "картофель молодой", "картофель мытый"},
    "cucumber": {"огурец", "огурцы", "огурцы свежие", "огурчик", "огурчики"},
    "tomato_fresh": {"помидор", "помидоры", "томаты", "томаты красные", "помидоры красные"},
    "onion_yellow": {"лук", "лук репчатый", "репчатый лук"},
}


def _pantry_token_signature(name: str) -> Optional[Tuple[str, ...]]:
    norm = re.sub(r"\s+", " ", (name or "").strip()).casefold().replace("ё", "е")
    tokens = [w for w in re.findall(r"[a-zа-я0-9]+", norm) if w]
    if len(tokens) < 2:
        return None
    return tuple(sorted(tokens))


def _pantry_canonical_merge_group(name: str) -> Optional[str]:
    low = re.sub(r"\s+", " ", (name or "").strip()).casefold().replace("ё", "е")
    if not low:
        return None
    if not any(w in low for w in _OAT_MILK_EXCLUDE_WORDS) and any(
        w in low for w in _OAT_MILK_INCLUDE_WORDS
    ):
        return "milk_oat"
    for group_key, forms in _PANTRY_EXACT_SYNONYMS.items():
        if low in forms:
            return group_key
    return None


async def upsert_pantry_item_with_meta(
    conn: aiosqlite.Connection,
    user_id: int,
    name: str,
    amount: float,
    unit: str,
    expires_at: Optional[str] = None,
    category: str = "прочее",
    low_threshold: Optional[float] = None,
) -> Dict[str, Any]:
    """Добавить или объединить продукт в холодильнике без дублей и вернуть метаданные операции."""
    clean_name = re.sub(r"\s+", " ", (name or "").strip())
    if not clean_name:
        return {
            "id": 0,
            "merged": False,
            "prev_amount": None,
            "prev_unit": None,
            "new_amount": 0.0,
            "new_unit": "шт",
            "name": "",
            "category": "прочее",
        }
    norm_key = clean_name.casefold().replace("ё", "е")
    add_amt = float(amount or 0)
    _, add_kind, canon_u = _pantry_unit_base(add_amt, unit or "шт")
    store_unit = canon_u or (unit or "шт").strip() or "шт"
    store_cat = (category or "").strip() or "прочее"
    if store_cat.lower() in {"misc", "food"}:
        store_cat = "прочее"

    household_id = await get_or_create_household(conn, user_id)
    cursor = await conn.execute(
        """
        SELECT * FROM pantry_items
        WHERE household_id = ? AND (is_active IS NULL OR is_active = 1)
        ORDER BY id ASC
        """,
        (household_id,),
    )
    existing_rows = await cursor.fetchall()
    match_row = next(
        (
            r for r in existing_rows
            if re.sub(r"\s+", " ", str(r["name"] or "").strip()).casefold().replace("ё", "е") == norm_key
        ),
        None,
    )
    if match_row is None:
        cand_sig = _pantry_token_signature(clean_name)
        if cand_sig is not None:
            match_row = next(
                (
                    r for r in existing_rows
                    if _pantry_token_signature(str(r["name"] or "")) == cand_sig
                ),
                None,
            )
    if match_row is None:
        cand_group = _pantry_canonical_merge_group(clean_name)
        if cand_group is not None:
            match_row = next(
                (
                    r for r in existing_rows
                    if _pantry_canonical_merge_group(str(r["name"] or "")) == cand_group
                ),
                None,
            )
    now = utc_now_str()
    if match_row:
        cur_amt = float(match_row["amount"] or 0)
        cur_unit = str(match_row["unit"] or "шт")
        cur_base, cur_kind, _ = _pantry_unit_base(cur_amt, cur_unit)
        add_base, _, _ = _pantry_unit_base(add_amt, store_unit)
        if cur_kind == add_kind and cur_kind != "other":
            new_amt = _pantry_from_base(cur_base + add_base, cur_unit)
            new_unit = cur_unit
        elif cur_unit.strip().lower() == store_unit.strip().lower():
            new_amt = round(cur_amt + add_amt, 2)
            new_unit = cur_unit
        else:
            new_amt = round(cur_amt + add_amt, 2)
            new_unit = cur_unit

        next_exp = expires_at or match_row["expires_at"]
        cur_cat = str(match_row["category"] or "прочее")
        next_cat = (
            store_cat
            if (cur_cat in {"", "прочее", "продукты", "misc"} and store_cat not in {"", "прочее", "продукты"})
            else cur_cat
        )
        await conn.execute(
            """
            UPDATE pantry_items
            SET amount = ?, unit = ?, expires_at = ?, category = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_amt, new_unit, next_exp, next_cat, now, int(match_row["id"])),
        )
        await conn.commit()
        return {
            "id": int(match_row["id"]),
            "merged": True,
            "prev_amount": cur_amt,
            "prev_unit": cur_unit,
            "new_amount": new_amt,
            "new_unit": new_unit,
            "name": str(match_row["name"] or clean_name),
            "category": next_cat,
        }

    new_id = await create_pantry_item(
        conn,
        user_id,
        clean_name,
        add_amt,
        store_unit,
        expires_at,
        store_cat,
        low_threshold=low_threshold,
    )
    return {
        "id": int(new_id),
        "merged": False,
        "prev_amount": None,
        "prev_unit": None,
        "new_amount": round(add_amt, 2),
        "new_unit": store_unit,
        "name": clean_name,
        "category": store_cat,
    }


async def upsert_pantry_item_merged(
    conn: aiosqlite.Connection,
    user_id: int,
    name: str,
    amount: float,
    unit: str,
    expires_at: Optional[str] = None,
    category: str = "прочее",
    low_threshold: Optional[float] = None,
) -> int:
    """Добавить или объединить продукт в холодильнике без дублей (с конвертацией g↔kg, ml↔l)."""
    res = await upsert_pantry_item_with_meta(
        conn,
        user_id,
        name,
        amount,
        unit,
        expires_at=expires_at,
        category=category,
        low_threshold=low_threshold,
    )
    return int(res["id"])


async def list_pantry_items(conn: aiosqlite.Connection, user_id: int) -> List[aiosqlite.Row]:
    """Получить все продукты пользователя, отсортированные по категории и названию."""
    household_id = await get_or_create_household(conn, user_id)
    cursor = await conn.execute(
        """
        SELECT * FROM pantry_items
        WHERE household_id = ? AND (is_active IS NULL OR is_active = 1)
        ORDER BY category, name
        """,
        (household_id,),
    )
    return await cursor.fetchall()


async def list_active_fresh_pantry_items(
    conn: aiosqlite.Connection,
    user_id: int,
    local_today: Optional[str] = None,
    *,
    household_id: Optional[int] = None,
) -> List[aiosqlite.Row]:
    """Получить активные непросроченные продукты (без expires_at < local_today)."""
    eff_hid = int(household_id) if household_id is not None else await get_or_create_household(conn, user_id)
    eff_today = str(local_today or "").strip()[:10]
    if not eff_today:
        cur_tz = await conn.execute("SELECT timezone FROM users WHERE id = ?", (int(user_id),))
        row_tz = await cur_tz.fetchone()
        tz = str(row_tz["timezone"] or "UTC") if row_tz else "UTC"
        now_utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        eff_today = local_date_str(now_utc, tz)
    cursor = await conn.execute(
        """
        SELECT * FROM pantry_items
        WHERE household_id = ?
          AND (is_active IS NULL OR is_active = 1)
          AND (expires_at IS NULL OR TRIM(expires_at) = '' OR SUBSTR(TRIM(expires_at), 1, 10) >= ?)
        ORDER BY category, name
        """,
        (eff_hid, eff_today),
    )
    return await cursor.fetchall()


async def update_pantry_item(
    conn: aiosqlite.Connection,
    user_id: int,
    item_id: int,
    amount: Optional[float] = None,
    expires_at: Optional[str] = None,
    low_threshold: Optional[float] = None,
    is_active: Optional[bool] = None,
    unit: Optional[str] = None,
    clear_expires: bool = False,
) -> None:
    """Обновить количество, единицу, срок годности и дополнительные поля продукта."""
    fields: List[str] = []
    params: List[Any] = []
    if amount is not None:
        fields.append("amount = ?")
        params.append(float(amount))
    if unit is not None:
        fields.append("unit = ?")
        params.append(str(unit).strip())
    if clear_expires:
        fields.append("expires_at = NULL")
    elif expires_at is not None:
        fields.append("expires_at = ?")
        params.append(expires_at)
    if low_threshold is not None:
        fields.append("low_threshold = ?")
        params.append(float(low_threshold))
    if is_active is not None:
        fields.append("is_active = ?")
        params.append(1 if is_active else 0)
    if not fields:
        return
    now = utc_now_str()
    household_id = await get_or_create_household(conn, user_id)
    fields.append("updated_at = ?")
    params.append(now)
    params.extend([household_id, item_id])
    sql = f"UPDATE pantry_items SET {', '.join(fields)} WHERE household_id = ? AND id = ?"
    await conn.execute(sql, tuple(params))
    await conn.commit()


async def update_pantry_item_name(
    conn: aiosqlite.Connection, user_id: int, item_id: int, name: str
) -> None:
    """Переименовать продукт в холодильнике."""
    clean = str(name or "").strip()
    if not clean:
        return
    now = utc_now_str()
    household_id = await get_or_create_household(conn, user_id)
    await conn.execute(
        "UPDATE pantry_items SET name = ?, updated_at = ? WHERE household_id = ? AND id = ?",
        (clean, now, household_id, int(item_id)),
    )
    await conn.commit()


async def delete_pantry_item(
    conn: aiosqlite.Connection, user_id: int, item_id: int
) -> None:
    """Мягко удалить продукт из кладовки (отметить как неактивный)."""
    now = utc_now_str()
    household_id = await get_or_create_household(conn, user_id)
    await conn.execute(
        "UPDATE pantry_items SET is_active = 0, updated_at = ? WHERE household_id = ? AND id = ?",
        (now, household_id, item_id),
    )
    await conn.commit()


async def pantry_expiring(
    conn: aiosqlite.Connection,
    user_id: int,
    local_date: str,
    window_days: int = 5,
) -> Tuple[List[aiosqlite.Row], List[aiosqlite.Row]]:
    """
    Вернуть продукты, у которых скоро истекает срок, и уже просроченные.

    :returns: (soon, expired)
    """
    household_id = await get_or_create_household(conn, user_id)
    cursor = await conn.execute(
        """
        SELECT * FROM pantry_items
        WHERE household_id = ? AND expires_at IS NOT NULL AND (is_active IS NULL OR is_active = 1)
        """,
        (household_id,),
    )
    rows = await cursor.fetchall()
    if not rows:
        return [], []
    today = datetime.date.fromisoformat(local_date)
    soon: List[aiosqlite.Row] = []
    expired: List[aiosqlite.Row] = []
    for row in rows:
        try:
            exp_dt = datetime.date.fromisoformat(row["expires_at"])
        except Exception:
            continue
        delta = (exp_dt - today).days
        if delta < 0:
            expired.append(row)
        elif delta <= window_days:
            soon.append(row)
    return soon, expired


async def find_pantry_item_by_name(
    conn: aiosqlite.Connection,
    user_id: int,
    query: str,
) -> Optional[Dict[str, Any]]:
    """Найти активный продукт в холодильнике по названию/основе без удаления."""
    raw = (query or "").strip().casefold().replace("ё", "е")
    if not raw:
        return None
    stripped = re.sub(
        r"^(?:один|одно|одна|одну|два|две|три|четыре|пять|шесть|пол|половину|половинку|\d+(?:[.,]\d+)?)\s*(?:шт\.?|штук[аи]?|г|гр|грамм\w*|кг|мл|л|ст\.?\s*л\.?|ч\.?\s*л\.?|лож\w*)?\s+",
        "",
        raw,
    ).strip()
    needles = [raw] + ([stripped] if stripped and stripped != raw else [])
    rows = [row_to_dict(r) for r in await list_pantry_items(conn, user_id)]
    if not rows:
        return None

    for needle in needles:
        for row in rows:
            name_norm = str(row.get("name") or "").strip().casefold().replace("ё", "е")
            if name_norm == needle:
                return row

    for needle in needles:
        needle_tokens = re.findall(r"[a-zа-я0-9]+", needle)
        for row in rows:
            name_norm = str(row.get("name") or "").strip().casefold().replace("ё", "е")
            if _haystack_matches_query(name_norm, needle):
                return row
            if needle_tokens:
                name_stems = {_ru_stem(w) for w in re.findall(r"[a-zа-я0-9]+", name_norm)}
                if all(_ru_stem(tok) in name_stems for tok in needle_tokens):
                    return row
    return None


async def find_and_delete_pantry_item_by_name(
    conn: aiosqlite.Connection,
    user_id: int,
    query: str,
) -> Optional[Dict[str, Any]]:
    """Найти активный продукт в холодильнике по названию/основе, мягко удалить и вернуть данные."""
    row = await find_pantry_item_by_name(conn, user_id, query)
    if not row:
        return None
    await delete_pantry_item(conn, user_id, int(row["id"]))
    return row


async def restore_pantry_item(
    conn: aiosqlite.Connection,
    user_id: int,
    item_data: Dict[str, Any],
) -> int:
    """Восстановить ранее удалённый продукт в холодильник (для Undo)."""
    now = utc_now_str()
    household_id = await get_or_create_household(conn, user_id)
    item_id = item_data.get("id")
    if item_id:
        cur = await conn.execute(
            "SELECT id FROM pantry_items WHERE id = ? AND household_id = ?",
            (int(item_id), household_id),
        )
        if await cur.fetchone():
            if item_data.get("amount") is not None:
                await conn.execute(
                    "UPDATE pantry_items SET is_active = 1, amount = ?, updated_at = ? WHERE id = ? AND household_id = ?",
                    (float(item_data["amount"]), now, int(item_id), household_id),
                )
            else:
                await conn.execute(
                    "UPDATE pantry_items SET is_active = 1, updated_at = ? WHERE id = ? AND household_id = ?",
                    (now, int(item_id), household_id),
                )
            await conn.commit()
            return int(item_id)
    return await create_pantry_item(
        conn,
        user_id,
        str(item_data.get("name") or "Продукт"),
        float(item_data.get("amount") or 1.0),
        str(item_data.get("unit") or "шт"),
        item_data.get("expires_at"),
        str(item_data.get("category") or "продукты"),
        item_data.get("low_threshold"),
    )


async def touch_pantry_item(
    conn: aiosqlite.Connection,
    user_id: int,
    item_id: int,
) -> bool:
    """Подтвердить наличие продукта при ревизии (обновить updated_at в рамках владельца/дома)."""
    now = utc_now_str()
    uid = int(user_id)
    hid = await get_or_create_household(conn, uid)
    cur = await conn.execute(
        """
        UPDATE pantry_items
        SET updated_at = ?
        WHERE id = ? AND is_active = 1 AND (user_id = ? OR household_id = ?)
        """,
        (now, int(item_id), uid, int(hid)),
    )
    await conn.commit()
    return (cur.rowcount or 0) > 0


async def touch_all_pantry_items(
    conn: aiosqlite.Connection,
    user_id: int,
) -> int:
    """Подтвердить актуальность всех активных продуктов в холодильнике пользователя/дома."""
    now = utc_now_str()
    uid = int(user_id)
    hid = await get_or_create_household(conn, uid)
    cur = await conn.execute(
        """
        UPDATE pantry_items
        SET updated_at = ?
        WHERE is_active = 1 AND (user_id = ? OR household_id = ?)
        """,
        (now, uid, int(hid)),
    )
    await conn.commit()
    return int(cur.rowcount or 0)
