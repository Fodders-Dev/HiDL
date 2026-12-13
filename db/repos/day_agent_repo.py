"""Репозиторий Личного Агента дня (`agent_profiles` и `agent_day_blocks`)."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import aiosqlite

from db.repos.common import _safe_json_dict, _safe_json_list, utc_now_str
from utils.rows import row_to_dict, rows_to_dicts

AGENT_BLOCK_KINDS = (
    "meal",
    "workout",
    "task",
    "chore",
    "event",
    "leisure",
    "rest",
    "culture",
    "routine",
)
AGENT_BLOCK_STATUSES = ("planned", "in_progress", "done", "skipped")
AGENT_PACES = ("calm", "balanced", "intense")
AGENT_SCHEDULE_STYLES = ("anchors", "timeline")

_DEFAULT_HOBBIES = ["чтение", "прогулка", "музыка"]
_DEFAULT_CULTURE = ["выставки", "кино", "театр", "концерты", "лекции"]

_TZ_DEFAULT_CITIES: Dict[str, str] = {
    "Europe/Moscow": "Москва",
    "Europe/Kaliningrad": "Калининград",
    "Europe/Volgograd": "Волгоград",
    "Europe/Samara": "Самара",
    "Europe/Saratov": "Саратов",
    "Europe/Ulyanovsk": "Ульяновск",
    "Europe/Astrakhan": "Астрахань",
    "Europe/Kirov": "Киров",
    "Asia/Yekaterinburg": "Екатеринбург",
    "Asia/Omsk": "Омск",
    "Asia/Novosibirsk": "Новосибирск",
    "Asia/Barnaul": "Барнаул",
    "Asia/Tomsk": "Томск",
    "Asia/Novokuznetsk": "Новокузнецк",
    "Asia/Krasnoyarsk": "Красноярск",
    "Asia/Irkutsk": "Иркутск",
    "Asia/Chita": "Чита",
    "Asia/Yakutsk": "Якутск",
    "Asia/Vladivostok": "Владивосток",
    "Asia/Magadan": "Магадан",
    "Asia/Sakhalin": "Южно-Сахалинск",
    "Asia/Kamchatka": "Петропавловск-Камчатский",
    "Asia/Anadyr": "Анадырь",
    "Asia/Almaty": "Алматы",
    "Asia/Qyzylorda": "Кызылорда",
    "Asia/Tashkent": "Ташкент",
    "Asia/Bishkek": "Бишкек",
    "Asia/Baku": "Баку",
    "Asia/Tbilisi": "Тбилиси",
    "Asia/Yerevan": "Ереван",
    "Europe/Minsk": "Минск",
    "Europe/Chisinau": "Кишинёв",
    "Europe/Kyiv": "Киев",
}


def default_city_for_timezone(tz_str: str) -> str:
    """Определить дефолтный город по IANA-таймзоне пользователя."""
    clean = str(tz_str or "").strip()
    return _TZ_DEFAULT_CITIES.get(clean, "Москва")


def _profile_row_to_dict(row: Any) -> Dict[str, Any]:
    d = row_to_dict(row)
    d["enabled"] = int(d.get("enabled") if d.get("enabled") is not None else 1)
    d["proactive_enabled"] = int(d.get("proactive_enabled") or 0)
    d["city"] = str(d.get("city") or "Москва").strip() or "Москва"
    d["city_is_custom"] = int(d.get("city_is_custom") or 0)
    d["hobbies"] = _safe_json_list(d.get("hobbies_json"), _DEFAULT_HOBBIES)
    d["culture_interests"] = _safe_json_list(d.get("culture_interests_json"), _DEFAULT_CULTURE)
    pace = str(d.get("pace") or "balanced").strip().lower()
    d["pace"] = pace if pace in AGENT_PACES else "balanced"
    style = str(d.get("schedule_style") or "timeline").strip().lower()
    d["schedule_style"] = style if style in AGENT_SCHEDULE_STYLES else "timeline"
    d["focus_block_min"] = max(20, min(90, int(d.get("focus_block_min") or 50)))
    d["rest_block_min"] = max(10, min(60, int(d.get("rest_block_min") or 20)))
    return d


def _block_row_to_dict(row: Any) -> Dict[str, Any]:
    d = row_to_dict(row)
    d["id"] = int(d["id"])
    d["user_id"] = int(d["user_id"])
    d["duration_min"] = int(d.get("duration_min") or 30)
    d["sort_order"] = int(d.get("sort_order") or 0)
    d["playbook"] = _safe_json_dict(d.get("playbook_json"))
    return d


async def get_or_create_agent_profile(
    conn: aiosqlite.Connection,
    user_id: int,
) -> Dict[str, Any]:
    """Вернуть или создать профиль Личного Агента дня пользователя."""
    uid = int(user_id)
    cur = await conn.execute("SELECT * FROM agent_profiles WHERE user_id = ?", (uid,))
    row = await cur.fetchone()
    if row:
        prof = _profile_row_to_dict(row)
        if prof["city"] == "Москва" and prof["city_is_custom"] == 0:
            tz_cur = await conn.execute("SELECT timezone FROM users WHERE id = ?", (uid,))
            tz_row = await tz_cur.fetchone()
            tz_name = str(tz_row["timezone"] or "") if tz_row else ""
            if tz_name and tz_name != "Europe/Moscow":
                mapped_city = default_city_for_timezone(tz_name)
                if mapped_city != "Москва":
                    await conn.execute(
                        """
                        UPDATE agent_profiles
                        SET city = ?, updated_at = ?
                        WHERE user_id = ? AND city = 'Москва' AND COALESCE(city_is_custom, 0) = 0
                        """,
                        (mapped_city, utc_now_str(), uid),
                    )
                    await conn.commit()
                    cur = await conn.execute("SELECT * FROM agent_profiles WHERE user_id = ?", (uid,))
                    row2 = await cur.fetchone()
                    if row2:
                        return _profile_row_to_dict(row2)
        return prof
    now = utc_now_str()
    tz_cur = await conn.execute("SELECT timezone FROM users WHERE id = ?", (uid,))
    tz_row = await tz_cur.fetchone()
    default_city = default_city_for_timezone(str(tz_row["timezone"] or "") if tz_row else "")
    await conn.execute(
        """
        INSERT INTO agent_profiles
        (user_id, enabled, proactive_enabled, city, city_is_custom, hobbies_json, culture_interests_json, pace, schedule_style, focus_block_min, rest_block_min, last_morning_brief_date, last_evening_review_date, last_weekly_review_week, created_at, updated_at)
        VALUES (?, 1, 0, ?, 0, ?, ?, 'balanced', 'timeline', 50, 20, '', '', '', ?, ?)
        """,
        (
            uid,
            default_city,
            json.dumps(_DEFAULT_HOBBIES, ensure_ascii=False),
            json.dumps(_DEFAULT_CULTURE, ensure_ascii=False),
            now,
            now,
        ),
    )
    await conn.commit()
    cur = await conn.execute("SELECT * FROM agent_profiles WHERE user_id = ?", (uid,))
    return _profile_row_to_dict(await cur.fetchone())


async def update_agent_profile(
    conn: aiosqlite.Connection,
    user_id: int,
    *,
    enabled: Optional[int] = None,
    proactive_enabled: Optional[int] = None,
    city: Optional[str] = None,
    city_is_custom: Optional[int] = None,
    hobbies: Optional[List[str]] = None,
    culture_interests: Optional[List[str]] = None,
    pace: Optional[str] = None,
    schedule_style: Optional[str] = None,
    focus_block_min: Optional[int] = None,
    rest_block_min: Optional[int] = None,
    last_morning_brief_date: Optional[str] = None,
    last_evening_review_date: Optional[str] = None,
    last_weekly_review_week: Optional[str] = None,
) -> Dict[str, Any]:
    """Обновить настройки Личного Агента дня (строго для владельца)."""
    uid = int(user_id)
    await get_or_create_agent_profile(conn, uid)
    fields: List[str] = []
    params: List[Any] = []
    if enabled is not None:
        fields.append("enabled = ?")
        params.append(1 if enabled else 0)
    if proactive_enabled is not None:
        fields.append("proactive_enabled = ?")
        params.append(1 if proactive_enabled else 0)
    if city is not None:
        clean_city = str(city or "").strip()[:64]
        if clean_city:
            fields.append("city = ?")
            params.append(clean_city)
            fields.append("city_is_custom = ?")
            params.append(1 if city_is_custom is None else (1 if city_is_custom else 0))
        else:
            tz_cur = await conn.execute("SELECT timezone FROM users WHERE id = ?", (uid,))
            tz_row = await tz_cur.fetchone()
            tz_name = str(tz_row["timezone"] or "") if tz_row else ""
            fields.append("city = ?")
            params.append(default_city_for_timezone(tz_name))
            fields.append("city_is_custom = ?")
            params.append(0)
    elif city_is_custom is not None:
        fields.append("city_is_custom = ?")
        params.append(1 if city_is_custom else 0)
    if hobbies is not None:
        clean_h = [str(x).strip()[:40] for x in hobbies if str(x or "").strip()][:10]
        fields.append("hobbies_json = ?")
        params.append(json.dumps(clean_h or _DEFAULT_HOBBIES, ensure_ascii=False))
    if culture_interests is not None:
        clean_c = [str(x).strip()[:40] for x in culture_interests if str(x or "").strip()][:10]
        fields.append("culture_interests_json = ?")
        params.append(json.dumps(clean_c or _DEFAULT_CULTURE, ensure_ascii=False))
    if pace is not None and str(pace).strip().lower() in AGENT_PACES:
        fields.append("pace = ?")
        params.append(str(pace).strip().lower())
    if schedule_style is not None and str(schedule_style).strip().lower() in AGENT_SCHEDULE_STYLES:
        fields.append("schedule_style = ?")
        params.append(str(schedule_style).strip().lower())
    if focus_block_min is not None:
        fields.append("focus_block_min = ?")
        params.append(max(20, min(90, int(focus_block_min))))
    if rest_block_min is not None:
        fields.append("rest_block_min = ?")
        params.append(max(10, min(60, int(rest_block_min))))
    if last_morning_brief_date is not None:
        fields.append("last_morning_brief_date = ?")
        params.append(str(last_morning_brief_date or "").strip())
    if last_evening_review_date is not None:
        fields.append("last_evening_review_date = ?")
        params.append(str(last_evening_review_date or "").strip())
    if last_weekly_review_week is not None:
        fields.append("last_weekly_review_week = ?")
        params.append(str(last_weekly_review_week or "").strip())
    if fields:
        fields.append("updated_at = ?")
        params.append(utc_now_str())
        params.append(uid)
        await conn.execute(
            f"UPDATE agent_profiles SET {', '.join(fields)} WHERE user_id = ?",
            tuple(params),
        )
        await conn.commit()
    return await get_or_create_agent_profile(conn, uid)


async def sync_agent_city_for_timezone(
    conn: aiosqlite.Connection,
    user_id: int,
    timezone_name: str,
) -> Optional[str]:
    """Синхронизировать город агента с таймзоной, если город не был задан вручную."""
    uid = int(user_id)
    target_city = default_city_for_timezone(timezone_name)
    cur = await conn.execute(
        "SELECT city, COALESCE(city_is_custom, 0) AS city_is_custom FROM agent_profiles WHERE user_id = ?",
        (uid,),
    )
    row = await cur.fetchone()
    if not row:
        return None
    cur_city = str(row["city"] or "").strip()
    is_custom = int(row["city_is_custom"] or 0)
    if is_custom != 0 and cur_city != "" and cur_city != "Москва":
        return None
    if is_custom != 0 and cur_city == "Москва":
        return None
    if cur_city != target_city:
        await conn.execute(
            """
            UPDATE agent_profiles
            SET city = ?, city_is_custom = 0, updated_at = ?
            WHERE user_id = ?
            """,
            (target_city, utc_now_str(), uid),
        )
        await conn.commit()
    return target_city


async def list_proactive_agent_user_ids(conn: aiosqlite.Connection) -> List[int]:
    """Вернуть ID пользователей с включёнными авто-пинками Личного Агента дня."""
    cur = await conn.execute(
        "SELECT user_id FROM agent_profiles WHERE enabled = 1 AND proactive_enabled = 1 ORDER BY user_id"
    )
    return [int(r["user_id"]) for r in await cur.fetchall()]


async def list_agent_blocks(
    conn: aiosqlite.Connection,
    user_id: int,
    plan_date: str,
) -> List[Dict[str, Any]]:
    """Вернуть тайм-блоки Личного Агента на дату в хронологическом порядке."""
    cur = await conn.execute(
        """
        SELECT * FROM agent_day_blocks
        WHERE user_id = ? AND plan_date = ?
        ORDER BY start_time ASC, sort_order ASC, id ASC
        """,
        (int(user_id), str(plan_date)),
    )
    return [_block_row_to_dict(r) for r in rows_to_dicts(await cur.fetchall())]


async def get_agent_block(
    conn: aiosqlite.Connection,
    user_id: int,
    block_id: int,
) -> Optional[Dict[str, Any]]:
    """Получить один тайм-блок строго при совпадении user_id == owner_id."""
    cur = await conn.execute(
        "SELECT * FROM agent_day_blocks WHERE id = ? AND user_id = ?",
        (int(block_id), int(user_id)),
    )
    row = await cur.fetchone()
    return _block_row_to_dict(row) if row else None


async def create_agent_block(
    conn: aiosqlite.Connection,
    user_id: int,
    plan_date: str,
    *,
    start_time: str,
    end_time: str,
    duration_min: int,
    block_kind: str,
    title: str,
    status: str = "planned",
    source_type: str = "",
    source_id: str = "",
    playbook: Optional[Dict[str, Any]] = None,
    sort_order: int = 0,
) -> Dict[str, Any]:
    """Создать один тайм-блок Личного Агента дня."""
    uid = int(user_id)
    now = utc_now_str()
    kind = str(block_kind or "task").strip().lower()
    if kind not in AGENT_BLOCK_KINDS:
        kind = "task"
    st = str(status or "planned").strip().lower()
    if st not in AGENT_BLOCK_STATUSES:
        st = "planned"
    pb_json = json.dumps(playbook or {}, ensure_ascii=False)
    cur = await conn.execute(
        """
        INSERT INTO agent_day_blocks
        (user_id, plan_date, start_time, end_time, duration_min, block_kind, title, status,
         source_type, source_id, playbook_json, notified_at, sort_order, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?)
        """,
        (
            uid,
            str(plan_date),
            str(start_time),
            str(end_time),
            max(5, int(duration_min)),
            kind,
            str(title or "Дело").strip()[:160],
            st,
            str(source_type or "").strip()[:48],
            str(source_id or "").strip()[:64],
            pb_json,
            int(sort_order),
            now,
            now,
        ),
    )
    await conn.commit()
    return await get_agent_block(conn, uid, int(cur.lastrowid))


async def update_agent_block(
    conn: aiosqlite.Connection,
    user_id: int,
    block_id: int,
    *,
    title: Optional[str] = None,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    duration_min: Optional[int] = None,
    block_kind: Optional[str] = None,
    playbook: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Обновить поля тайм-блока (owner-scoped)."""
    uid = int(user_id)
    bid = int(block_id)
    fields: List[str] = []
    params: List[Any] = []
    if title is not None and str(title).strip():
        fields.append("title = ?")
        params.append(str(title).strip()[:160])
    if start_time is not None:
        fields.append("start_time = ?")
        params.append(str(start_time).strip())
    if end_time is not None:
        fields.append("end_time = ?")
        params.append(str(end_time).strip())
    if duration_min is not None:
        fields.append("duration_min = ?")
        params.append(max(5, int(duration_min)))
    if block_kind is not None and str(block_kind).strip().lower() in AGENT_BLOCK_KINDS:
        fields.append("block_kind = ?")
        params.append(str(block_kind).strip().lower())
    if playbook is not None:
        fields.append("playbook_json = ?")
        params.append(json.dumps(playbook, ensure_ascii=False))
    if not fields:
        return await get_agent_block(conn, uid, bid)
    fields.append("updated_at = ?")
    params.extend([utc_now_str(), bid, uid])
    cur = await conn.execute(
        f"UPDATE agent_day_blocks SET {', '.join(fields)} WHERE id = ? AND user_id = ?",
        tuple(params),
    )
    await conn.commit()
    if int(cur.rowcount or 0) == 0:
        return None
    return await get_agent_block(conn, uid, bid)


async def set_agent_block_status(
    conn: aiosqlite.Connection,
    user_id: int,
    block_id: int,
    status: str,
) -> Optional[Dict[str, Any]]:
    """Изменить статус тайм-блока (`planned|in_progress|done|skipped`) с проверкой владельца."""
    st = str(status or "").strip().lower()
    if st not in AGENT_BLOCK_STATUSES:
        return None
    uid = int(user_id)
    bid = int(block_id)
    cur = await conn.execute(
        "UPDATE agent_day_blocks SET status = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (st, utc_now_str(), bid, uid),
    )
    await conn.commit()
    if int(cur.rowcount or 0) == 0:
        return None
    return await get_agent_block(conn, uid, bid)


async def mark_agent_block_notified(
    conn: aiosqlite.Connection,
    user_id: int,
    block_id: int,
) -> None:
    """Отметить блок как получивший старт-уведомление (идемпотентность планировщика)."""
    now = utc_now_str()
    await conn.execute(
        "UPDATE agent_day_blocks SET notified_at = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (now, now, int(block_id), int(user_id)),
    )
    await conn.commit()


async def delete_agent_block(
    conn: aiosqlite.Connection,
    user_id: int,
    block_id: int,
) -> bool:
    """Удалить тайм-блок (owner-scoped)."""
    cur = await conn.execute(
        "DELETE FROM agent_day_blocks WHERE id = ? AND user_id = ?",
        (int(block_id), int(user_id)),
    )
    await conn.commit()
    return int(cur.rowcount or 0) > 0


async def replace_planned_agent_blocks(
    conn: aiosqlite.Connection,
    user_id: int,
    plan_date: str,
    blocks: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Перезаписать только незакрытые `planned`-блоки на дату, сохраняя `done` и `in_progress`,
    затем вставить новый список запланированных блоков в одной транзакции.
    """
    uid = int(user_id)
    pdate = str(plan_date)
    now = utc_now_str()
    await conn.execute(
        "DELETE FROM agent_day_blocks WHERE user_id = ? AND plan_date = ? AND status IN ('planned', 'skipped')",
        (uid, pdate),
    )
    for idx, b in enumerate(blocks):
        kind = str(b.get("block_kind") or "task").strip().lower()
        if kind not in AGENT_BLOCK_KINDS:
            kind = "task"
        pb_json = json.dumps(b.get("playbook") or {}, ensure_ascii=False)
        await conn.execute(
            """
            INSERT INTO agent_day_blocks
            (user_id, plan_date, start_time, end_time, duration_min, block_kind, title, status,
             source_type, source_id, playbook_json, notified_at, sort_order, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'planned', ?, ?, ?, '', ?, ?, ?)
            """,
            (
                uid,
                pdate,
                str(b.get("start_time") or "09:00"),
                str(b.get("end_time") or "09:30"),
                max(5, int(b.get("duration_min") or 30)),
                kind,
                str(b.get("title") or "Дело").strip()[:160],
                str(b.get("source_type") or "").strip()[:48],
                str(b.get("source_id") or "").strip()[:64],
                pb_json,
                int(b.get("sort_order") if b.get("sort_order") is not None else idx),
                now,
                now,
            ),
        )
    await conn.commit()
    return await list_agent_blocks(conn, uid, pdate)


async def delete_planned_agent_blocks(
    conn: aiosqlite.Connection,
    user_id: int,
    plan_date: str,
) -> int:
    """Удалить незакрытые (`planned`/`skipped`) блоки на дату, сохраняя `done`/`in_progress`."""
    cur = await conn.execute(
        "DELETE FROM agent_day_blocks WHERE user_id = ? AND plan_date = ? AND status IN ('planned', 'skipped')",
        (int(user_id), str(plan_date)),
    )
    await conn.commit()
    return int(cur.rowcount or 0)


async def delete_planned_agent_blocks_by_source(
    conn: aiosqlite.Connection,
    user_id: int,
    plan_date: str,
    source_type: str,
    source_id: str,
) -> int:
    """Удалить незакрытые блоки конкретного источника (напр. `day_plan_item`) на дату."""
    cur = await conn.execute(
        """
        DELETE FROM agent_day_blocks
        WHERE user_id = ? AND plan_date = ? AND source_type = ? AND source_id = ?
          AND status IN ('planned', 'skipped')
        """,
        (int(user_id), str(plan_date), str(source_type or ""), str(source_id or "")),
    )
    await conn.commit()
    return int(cur.rowcount or 0)
