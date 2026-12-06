"""Общие хелперы для доменных репозиториев HiDL."""

from __future__ import annotations

import datetime
import json
import re
import secrets
from typing import Any, Dict, List, Optional, Tuple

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


_USER_COLS: Tuple[str, ...] = (
    "id",
    "telegram_id",
    "name",
    "timezone",
    "wake_up_time",
    "sleep_time",
    "strictness",
    "goals",
    "pause_until",
    "quiet_mode",
    "sleep_mode_enabled",
    "sleep_target_sleep",
    "sleep_target_wake",
    "sleep_shift_step",
    "sleep_shift_every",
    "sleep_last_shift_date",
    "sleep_last_evening_date",
    "sleep_last_morning_date",
    "daily_brief_last_date",
    "focus_strikes",
    "focus_cooldown_until",
    "weekend_wake_up_time",
    "weekend_sleep_time",
    "pulse_enabled",
    "legacy_pings_enabled",
    "sick_until_utc",
    "sick_uses_month",
    "sick_uses_count",
    "sleep_confirmed_date",
    "sleep_confirmed_at",
    "night_catch_last_at",
    "early_wake_alert_date",
    "day_off_date",
    "wake_override_date",
    "wake_override_time",
    "sleep_override_date",
    "sleep_override_time",
    "weight_skip_until",
    "profile_mode",
    "gender",
    "household_id",
    "points_total",
    "points_month",
    "last_points_reset",
    "height_cm",
    "weight_goal",
    "weight_target",
    "adhd_mode",
    "last_weight_prompt",
    "last_care_dentist",
    "last_care_vision",
    "last_care_firstaid",
    "last_care_brush",
    "age_years",
    "sex",
    "activity_level",
    "equipment_json",
    "custom_kcal_target",
    "coach_mode",
    "nutrition_checkin_enabled",
    "nutrition_checkin_last_date",
    "created_at",
    "updated_at",
)
