"""Общие хелперы для доменных репозиториев HiDL."""

from __future__ import annotations

import datetime
import json
import re
import secrets
from typing import Any, Dict, List, Optional

import aiosqlite

from utils.rows import row_to_dict


def utc_now_str() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat()


def _safe_json_list(raw: Any, default: Optional[List[str]] = None) -> List[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x or '').strip()]
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x or '').strip()]
        except Exception:
            pass
    return list(default) if default is not None else []


def _safe_json_dict(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {}


# --- Households / общий дом ---

DEFAULT_HOUSEHOLD_SETTINGS: Dict[str, bool] = {
    "share_recipes": True,
    "share_meal_plan": True,
    "share_bills": True,
    "notify_partner": True,
    "share_home_tasks": True,
    "share_supplies": True,
}


async def _household_sharing_state(
    conn: aiosqlite.Connection, user_id: int, setting_key: str
) -> tuple[int, bool]:
    hid = await get_or_create_household(conn, int(user_id))
    house = await get_household(conn, hid)
    enabled = bool((house or {}).get("settings", {}).get(setting_key, True))
    return hid, enabled


def generate_household_invite_code() -> str:
    """Сгенерировать случайный неугадываемый код приглашения в дом."""
    return f"H-{secrets.token_hex(4).upper()}"


def _decode_household_settings(raw: Any) -> Dict[str, bool]:
    merged = dict(DEFAULT_HOUSEHOLD_SETTINGS)
    if raw:
        try:
            parsed = json.loads(raw) if isinstance(raw, str) else raw
            if isinstance(parsed, dict):
                for key in merged:
                    if key in parsed:
                        merged[key] = bool(parsed[key])
        except Exception:
            pass
    return merged


async def get_household(conn: aiosqlite.Connection, household_id: int) -> Optional[Dict[str, Any]]:
    """Получить данные дома и его декодированные настройки."""
    cursor = await conn.execute("SELECT * FROM households WHERE id = ?", (int(household_id),))
    row = await cursor.fetchone()
    if not row:
        return None
    d = row_to_dict(row)
    d["settings"] = _decode_household_settings(d.get("settings_json"))
    return d


async def get_or_create_household(conn: aiosqlite.Connection, user_id: int) -> int:
    """
    Вернуть household_id пользователя, при необходимости создав личный дом.
    """
    cursor = await conn.execute(
        "SELECT household_id, name FROM users WHERE id = ?", (user_id,)
    )
    row = await cursor.fetchone()
    if row and row["household_id"]:
        return int(row["household_id"])
    name = row["name"] if row else ""
    now = utc_now_str()
    invite_code = generate_household_invite_code()
    cur = await conn.execute(
        "INSERT INTO households (name, invite_code, settings_json, created_at) VALUES (?, ?, ?, ?)",
        (name or "Дом", invite_code, json.dumps(DEFAULT_HOUSEHOLD_SETTINGS), now),
    )
    household_id = int(cur.lastrowid)
    await conn.execute(
        "UPDATE users SET household_id = ? WHERE id = ?",
        (household_id, user_id),
    )
    await conn.commit()
    return household_id


_RU_ENDINGS = (
    "иями", "ями", "ами", "ого", "ему", "ыми", "ими", "ться", "тся",
    "ее", "ие", "ые", "ое", "ей", "ой", "ий", "ый",
    "ам", "ям", "ах", "ях", "ом", "ем", "ым", "им",
    "ую", "юю", "ая", "яя", "ою", "ею",
    "ть", "ти", "ов", "ев", "ия", "ья", "ье",
    "ла", "ло", "ли",
    "а", "я", "у", "ю", "е", "о", "ы", "и", "ь", "й",
)


def _ru_stem(word: str) -> str:
    """Упрощённый стеммер для русских слов (оставляет не менее 3 символов)."""
    w = (word or "").strip().casefold().replace("ё", "е")
    if len(w) < 4:
        return w
    for end in _RU_ENDINGS:
        if w.endswith(end) and len(w) - len(end) >= 3:
            return w[: -len(end)]
    return w


def _haystack_matches_query(haystack: str, query: str) -> bool:
    """Проверить, что основы всех токенов запроса встречаются в тексте."""
    needle = (query or "").strip().casefold().replace("ё", "е")
    if not needle:
        return True
    hay_norm = (haystack or "").casefold().replace("ё", "е")
    if needle in hay_norm:
        return True
    tokens = re.findall(r"[a-zа-я0-9]+", needle)
    if not tokens:
        return False
    hay_words = re.findall(r"[a-zа-я0-9]+", hay_norm)
    for tok in tokens:
        if len(tok) <= 3:
            if tok not in hay_norm:
                return False
        else:
            stem = _ru_stem(tok)
            if tok not in hay_norm and not any(w.startswith(stem) for w in hay_words):
                return False
    return True
