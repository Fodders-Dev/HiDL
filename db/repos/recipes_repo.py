"""Репозиторий рецептов (user_recipes) и меню питания (meal_plans)."""

from __future__ import annotations

import datetime
import json
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

import aiosqlite

from db.repos.common import get_household, get_or_create_household, utc_now_str
from utils.rows import row_to_dict, rows_to_dicts


# --- Меню на несколько дней (meal_plans) ---


_MEAL_SLOT_ORDER = {"breakfast": 1, "lunch": 2, "dinner": 3}


def _decode_meal_plan_row(row: aiosqlite.Row) -> Dict[str, Any]:
    d = row_to_dict(row)
    try:
        ings = json.loads(d.get("ingredients_json") or "[]")
        d["ingredients"] = ings if isinstance(ings, list) else []
    except Exception:
        d["ingredients"] = []
    return d


async def upsert_meal_plan_slot(
    conn: aiosqlite.Connection,
    user_id: int,
    plan_date: str,
    meal_slot: str,
    *,
    title: str,
    recipe_id: str = "",
    time_minutes: int = 20,
    ingredients: Optional[List[Dict[str, Any]]] = None,
    status: str = "planned",
) -> Dict[str, Any]:
    """Создать или обновить слот питания (breakfast/lunch/dinner) на дату."""
    now = utc_now_str()
    hid = await get_or_create_household(conn, user_id)
    ing_json = json.dumps(list(ingredients or []), ensure_ascii=False)
    await conn.execute(
        """
        INSERT INTO meal_plans
        (user_id, household_id, plan_date, meal_slot, title, recipe_id, time_minutes, ingredients_json, status, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, plan_date, meal_slot) DO UPDATE SET
            household_id = excluded.household_id,
            title = excluded.title,
            recipe_id = excluded.recipe_id,
            time_minutes = excluded.time_minutes,
            ingredients_json = excluded.ingredients_json,
            status = excluded.status,
            updated_at = excluded.updated_at
        """,
        (
            user_id,
            hid,
            plan_date,
            meal_slot,
            title.strip(),
            str(recipe_id or ""),
            int(time_minutes or 20),
            ing_json,
            status,
            now,
            now,
        ),
    )
    await conn.commit()
    cur = await conn.execute(
        "SELECT * FROM meal_plans WHERE user_id = ? AND plan_date = ? AND meal_slot = ?",
        (user_id, plan_date, meal_slot),
    )
    row = await cur.fetchone()
    return _decode_meal_plan_row(row) if row else {}


async def archive_stale_meal_plans(
    conn: aiosqlite.Connection,
    user_id: int,
    before_date: str,
    *,
    household_id: Optional[int] = None,
) -> int:
    """Перевести просроченные незакрытые слоты меню (plan_date < before_date) в status='expired'."""
    eff_before = str(before_date or "").strip()[:10]
    if not eff_before:
        return 0
    now = utc_now_str()
    eff_hid = int(household_id) if household_id is not None else await get_or_create_household(conn, user_id)
    house = await get_household(conn, eff_hid)
    share_plan = bool((house or {}).get("settings", {}).get("share_meal_plan", True))
    if share_plan or household_id is not None:
        cur = await conn.execute(
            """
            UPDATE meal_plans
            SET status = 'expired', updated_at = ?
            WHERE (household_id = ? OR user_id = ?)
              AND plan_date < ?
              AND status = 'planned'
            """,
            (now, eff_hid, int(user_id), eff_before),
        )
    else:
        cur = await conn.execute(
            """
            UPDATE meal_plans
            SET status = 'expired', updated_at = ?
            WHERE user_id = ?
              AND plan_date < ?
              AND status = 'planned'
            """,
            (now, int(user_id), eff_before),
        )
    await conn.commit()
    return int(cur.rowcount or 0)


async def list_meal_plans_range(
    conn: aiosqlite.Connection,
    user_id: int,
    start_date: str,
    end_date: str,
) -> List[Dict[str, Any]]:
    """Получить расписание блюд в диапазоне дат, отсортированное по дате и слоту."""
    hid = await get_or_create_household(conn, user_id)
    house = await get_household(conn, hid)
    share_plan = bool((house or {}).get("settings", {}).get("share_meal_plan", True))
    if share_plan:
        cur = await conn.execute(
            """
            SELECT mp.*, COALESCE(NULLIF(TRIM(ws.meal_profile), ''), 'omnivore') AS owner_meal_profile
            FROM meal_plans mp
            LEFT JOIN wellness_settings ws ON ws.user_id = mp.user_id
            WHERE (mp.household_id = ? OR mp.user_id = ?)
              AND mp.plan_date >= ? AND mp.plan_date <= ?
              AND mp.status != 'expired'
            ORDER BY mp.updated_at ASC, mp.id ASC
            """,
            (hid, user_id, start_date, end_date),
        )
    else:
        cur = await conn.execute(
            """
            SELECT mp.*, COALESCE(NULLIF(TRIM(ws.meal_profile), ''), 'omnivore') AS owner_meal_profile
            FROM meal_plans mp
            LEFT JOIN wellness_settings ws ON ws.user_id = mp.user_id
            WHERE mp.user_id = ?
              AND mp.plan_date >= ? AND mp.plan_date <= ?
              AND mp.status != 'expired'
            ORDER BY mp.updated_at ASC, mp.id ASC
            """,
            (user_id, start_date, end_date),
        )
    by_slot: Dict[Tuple[str, str], Dict[str, Any]] = {}
    req_uid = int(user_id)
    for r in await cur.fetchall():
        d = _decode_meal_plan_row(r)
        key = (str(d.get("plan_date") or ""), str(d.get("meal_slot") or ""))
        existing = by_slot.get(key)
        if existing is None:
            by_slot[key] = d
        else:
            cur_is_mine = int(d.get("user_id") or 0) == req_uid
            prev_is_mine = int(existing.get("user_id") or 0) == req_uid
            if cur_is_mine or not prev_is_mine:
                by_slot[key] = d
    items = list(by_slot.values())
    items.sort(key=lambda r: (str(r.get("plan_date") or ""), _MEAL_SLOT_ORDER.get(str(r.get("meal_slot") or ""), 9)))
    return items


async def get_meal_plan_for_date(
    conn: aiosqlite.Connection,
    user_id: int,
    plan_date: str,
) -> List[Dict[str, Any]]:
    """Получить меню на конкретную дату."""
    return await list_meal_plans_range(conn, user_id, plan_date, plan_date)


async def get_meal_plan_by_id(
    conn: aiosqlite.Connection,
    user_id: int,
    plan_id: int,
) -> Optional[Dict[str, Any]]:
    """Получить слот меню по ID с проверкой принадлежности пользователю/домохозяйству."""
    hid = await get_or_create_household(conn, user_id)
    house = await get_household(conn, hid)
    share_plan = bool((house or {}).get("settings", {}).get("share_meal_plan", True))
    if share_plan:
        cur = await conn.execute(
            "SELECT * FROM meal_plans WHERE id = ? AND (household_id = ? OR user_id = ?)",
            (int(plan_id), hid, int(user_id)),
        )
    else:
        cur = await conn.execute(
            "SELECT * FROM meal_plans WHERE id = ? AND user_id = ?",
            (int(plan_id), int(user_id)),
        )
    row = await cur.fetchone()
    return _decode_meal_plan_row(row) if row else None


async def delete_meal_plan_slot(
    conn: aiosqlite.Connection,
    user_id: int,
    plan_id: int,
) -> bool:
    """Удалить слот меню по ID с проверкой принадлежности пользователю/домохозяйству."""
    hid = await get_or_create_household(conn, user_id)
    house = await get_household(conn, hid)
    share_plan = bool((house or {}).get("settings", {}).get("share_meal_plan", True))
    if share_plan:
        cur = await conn.execute(
            "DELETE FROM meal_plans WHERE id = ? AND (household_id = ? OR user_id = ?)",
            (int(plan_id), hid, int(user_id)),
        )
    else:
        cur = await conn.execute(
            "DELETE FROM meal_plans WHERE id = ? AND user_id = ?",
            (int(plan_id), int(user_id)),
        )
    await conn.commit()
    return (cur.rowcount or 0) > 0


async def mark_meal_plan_status(
    conn: aiosqlite.Connection,
    user_id: int,
    plan_date: str,
    meal_slot: str,
    status: str,
) -> bool:
    """Обновить статус блюда в меню (planned/cooked/skipped)."""
    now = utc_now_str()
    hid = await get_or_create_household(conn, user_id)
    house = await get_household(conn, hid)
    share_plan = bool((house or {}).get("settings", {}).get("share_meal_plan", True))
    if share_plan:
        cur = await conn.execute(
            """
            UPDATE meal_plans
            SET status = ?, updated_at = ?
            WHERE (household_id = ? OR user_id = ?) AND plan_date = ? AND meal_slot = ?
            """,
            (status, now, hid, user_id, plan_date, meal_slot),
        )
    else:
        cur = await conn.execute(
            """
            UPDATE meal_plans
            SET status = ?, updated_at = ?
            WHERE user_id = ? AND plan_date = ? AND meal_slot = ?
            """,
            (status, now, user_id, plan_date, meal_slot),
        )
    await conn.commit()
    return (cur.rowcount or 0) > 0


async def get_recent_meal_recipe_ids(
    conn: aiosqlite.Connection,
    user_id: int,
    since_date: str,
) -> List[str]:
    """Вернуть список ID рецептов из недавнего/текущего меню с даты since_date."""
    hid = await get_or_create_household(conn, user_id)
    house = await get_household(conn, hid)
    share_plan = bool((house or {}).get("settings", {}).get("share_meal_plan", True))
    if share_plan:
        cur = await conn.execute(
            """
            SELECT DISTINCT recipe_id FROM meal_plans
            WHERE (household_id = ? OR user_id = ?) AND plan_date >= ? AND recipe_id != '' AND status != 'expired'
            """,
            (hid, user_id, since_date),
        )
    else:
        cur = await conn.execute(
            """
            SELECT DISTINCT recipe_id FROM meal_plans
            WHERE user_id = ? AND plan_date >= ? AND recipe_id != '' AND status != 'expired'
            """,
            (user_id, since_date),
        )
    return [str(r["recipe_id"]) for r in await cur.fetchall() if r["recipe_id"]]


async def clear_meal_plans_range(
    conn: aiosqlite.Connection,
    user_id: int,
    start_date: str,
    end_date: str,
) -> int:
    """Удалить слоты меню в диапазоне дат (например, при пересборке)."""
    hid = await get_or_create_household(conn, user_id)
    house = await get_household(conn, hid)
    share_plan = bool((house or {}).get("settings", {}).get("share_meal_plan", True))
    if share_plan:
        cur = await conn.execute(
            "DELETE FROM meal_plans WHERE (household_id = ? OR user_id = ?) AND plan_date >= ? AND plan_date <= ?",
            (hid, user_id, start_date, end_date),
        )
    else:
        cur = await conn.execute(
            "DELETE FROM meal_plans WHERE user_id = ? AND plan_date >= ? AND plan_date <= ?",
            (user_id, start_date, end_date),
        )
    await conn.commit()
    return int(cur.rowcount or 0)


def _decode_recipe_json_list(raw: Any) -> List[Any]:
    if isinstance(raw, list):
        return raw
    try:
        parsed = json.loads(raw or "[]")
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def _decode_recipe_nutrition(raw: Any) -> Optional[Dict[str, Any]]:
    if isinstance(raw, dict):
        return raw if raw else None
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) and parsed else None
    except Exception:
        return None


def _user_recipe_row_to_dict(row: Any) -> Dict[str, Any]:
    d = row_to_dict(row)
    out = {
        "id": str(d.get("recipe_key") or ""),
        "db_id": int(d["id"]) if d.get("id") is not None else None,
        "owner_id": int(d["user_id"]) if d.get("user_id") is not None else None,
        "household_id": int(d["household_id"]) if d.get("household_id") is not None else None,
        "title": str(d.get("title") or ""),
        "desc": str(d.get("desc") or ""),
        "tags": [str(t) for t in _decode_recipe_json_list(d.get("tags_json")) if str(t).strip()],
        "base_servings": max(1, int(d.get("base_servings") or 2)),
        "time_minutes": max(1, int(d.get("time_minutes") or 20)),
        "ingredients": [
            i for i in _decode_recipe_json_list(d.get("ingredients_json"))
            if isinstance(i, dict) and str(i.get("name") or "").strip()
        ],
        "steps": [str(s) for s in _decode_recipe_json_list(d.get("steps_json")) if str(s).strip()],
        "source": str(d.get("source") or "ai_chef"),
        "source_label": str(d.get("source_label") or ""),
        "is_user_recipe": True,
        "created_at": d.get("created_at"),
        "updated_at": d.get("updated_at"),
    }
    nutr = _decode_recipe_nutrition(d.get("nutrition_json"))
    if nutr is not None:
        out["nutrition"] = nutr
    return out


def generate_user_recipe_key() -> str:
    """Сгенерировать короткий ключ рецепта, умещающийся в callback_data Telegram."""
    return f"ur_{uuid.uuid4().hex[:10]}"


async def upsert_user_recipe(
    conn: aiosqlite.Connection,
    user_id: int,
    *,
    recipe_key: Optional[str] = None,
    title: str,
    desc: str = "",
    tags: Optional[List[str]] = None,
    base_servings: int = 2,
    time_minutes: int = 20,
    ingredients: Optional[List[Dict[str, Any]]] = None,
    steps: Optional[List[str]] = None,
    nutrition: Optional[Dict[str, Any]] = None,
    source: str = "ai_chef",
    source_label: str = "",
) -> Dict[str, Any]:
    """Сохранить или обновить личный рецепт пользователя в таблице user_recipes."""
    now = utc_now_str()
    hid = await get_or_create_household(conn, user_id)
    clean_key = (recipe_key or "").strip() or generate_user_recipe_key()
    clean_title = str(title or "Рецепт").strip()
    clean_desc = str(desc or "").strip()
    tags_list = [str(t).strip() for t in (tags or []) if str(t).strip()]
    ing_list = [i for i in (ingredients or []) if isinstance(i, dict) and str(i.get("name") or "").strip()]
    steps_list = [str(s).strip() for s in (steps or []) if str(s).strip()]
    nutr_json = json.dumps(nutrition, ensure_ascii=False) if isinstance(nutrition, dict) and nutrition else ""
    serv = max(1, int(base_servings or 2))
    t_min = max(1, int(time_minutes or 20))
    await conn.execute(
        """
        INSERT INTO user_recipes (
            user_id, household_id, recipe_key, title, desc, tags_json, base_servings, time_minutes,
            ingredients_json, steps_json, nutrition_json, source, source_label, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, recipe_key) DO UPDATE SET
            household_id = excluded.household_id,
            title = excluded.title,
            desc = excluded.desc,
            tags_json = excluded.tags_json,
            base_servings = excluded.base_servings,
            time_minutes = excluded.time_minutes,
            ingredients_json = excluded.ingredients_json,
            steps_json = excluded.steps_json,
            nutrition_json = CASE
                WHEN excluded.nutrition_json <> '' THEN excluded.nutrition_json
                ELSE user_recipes.nutrition_json
            END,
            source = excluded.source,
            source_label = excluded.source_label,
            updated_at = excluded.updated_at
        """,
        (
            user_id,
            hid,
            clean_key,
            clean_title,
            clean_desc,
            json.dumps(tags_list, ensure_ascii=False),
            serv,
            t_min,
            json.dumps(ing_list, ensure_ascii=False),
            json.dumps(steps_list, ensure_ascii=False),
            nutr_json,
            str(source or "ai_chef").strip(),
            str(source_label or "").strip(),
            now,
            now,
        ),
    )
    await conn.commit()
    return await get_user_recipe_by_key(conn, user_id, clean_key) or {}


async def list_user_recipes(
    conn: aiosqlite.Connection,
    user_id: int,
    *,
    limit: int = 300,
) -> List[Dict[str, Any]]:
    """Вернуть рецепты пользователя (и общего дома при включённом share_recipes)."""
    hid = await get_or_create_household(conn, user_id)
    house = await get_household(conn, hid)
    share_recipes = bool((house or {}).get("settings", {}).get("share_recipes", True))
    eff_limit = max(1, int(limit or 300))
    if share_recipes:
        cur = await conn.execute(
            """
            SELECT * FROM user_recipes
            WHERE user_id = ? OR household_id = ?
            ORDER BY updated_at DESC, id DESC
            LIMIT ?
            """,
            (user_id, hid, eff_limit),
        )
    else:
        cur = await conn.execute(
            """
            SELECT * FROM user_recipes
            WHERE user_id = ?
            ORDER BY updated_at DESC, id DESC
            LIMIT ?
            """,
            (user_id, eff_limit),
        )
    seen_keys: set[str] = set()
    out: List[Dict[str, Any]] = []
    for row in await cur.fetchall():
        item = _user_recipe_row_to_dict(row)
        k = item["id"]
        if k in seen_keys:
            continue
        seen_keys.add(k)
        out.append(item)
    return out


async def get_user_recipe_by_key(
    conn: aiosqlite.Connection,
    user_id: int,
    recipe_key: str,
) -> Optional[Dict[str, Any]]:
    """Получить рецепт пользователя (или дома) по ключу recipe_key."""
    key = str(recipe_key or "").strip()
    if not key:
        return None
    hid = await get_or_create_household(conn, user_id)
    house = await get_household(conn, hid)
    share_recipes = bool((house or {}).get("settings", {}).get("share_recipes", True))
    if share_recipes:
        cur = await conn.execute(
            """
            SELECT * FROM user_recipes
            WHERE (user_id = ? OR household_id = ?) AND recipe_key = ?
            ORDER BY updated_at DESC, id DESC
            LIMIT 1
            """,
            (user_id, hid, key),
        )
    else:
        cur = await conn.execute(
            "SELECT * FROM user_recipes WHERE user_id = ? AND recipe_key = ?",
            (user_id, key),
        )
    row = await cur.fetchone()
    return _user_recipe_row_to_dict(row) if row else None


async def update_user_recipe_fields(
    conn: aiosqlite.Connection,
    user_id: int,
    recipe_key: str,
    *,
    title: Optional[str] = None,
    desc: Optional[str] = None,
    time_minutes: Optional[int] = None,
    base_servings: Optional[int] = None,
    tags: Optional[List[str]] = None,
    ingredients: Optional[List[Dict[str, Any]]] = None,
    steps: Optional[List[str]] = None,
    nutrition: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Обновить поля личного рецепта (строго для автора user_id) и синхронизировать meal_plans."""
    key = str(recipe_key or "").strip()
    if not key:
        return None
    cur = await conn.execute(
        "SELECT * FROM user_recipes WHERE user_id = ? AND recipe_key = ?",
        (int(user_id), key),
    )
    existing_row = await cur.fetchone()
    if not existing_row:
        return None
    existing = row_to_dict(existing_row)
    now = utc_now_str()

    new_title = (
        str(title).strip()[:80]
        if title is not None and str(title).strip()
        else str(existing.get("title") or "Рецепт")
    )
    new_desc = str(desc).strip() if desc is not None else str(existing.get("desc") or "")
    new_time = (
        max(1, min(360, int(time_minutes)))
        if time_minutes is not None
        else max(1, int(existing.get("time_minutes") or 20))
    )
    new_serv = (
        max(1, min(12, int(base_servings)))
        if base_servings is not None
        else max(1, int(existing.get("base_servings") or 2))
    )
    new_tags_json = (
        json.dumps([str(t).strip() for t in tags if str(t).strip()], ensure_ascii=False)
        if tags is not None
        else str(existing.get("tags_json") or "[]")
    )
    new_ing_json = (
        json.dumps(
            [i for i in ingredients if isinstance(i, dict) and str(i.get("name") or "").strip()],
            ensure_ascii=False,
        )
        if ingredients is not None
        else str(existing.get("ingredients_json") or "[]")
    )
    new_steps_json = (
        json.dumps([str(s).strip() for s in steps if str(s).strip()], ensure_ascii=False)
        if steps is not None
        else str(existing.get("steps_json") or "[]")
    )
    if nutrition is not None:
        new_nutr_json = json.dumps(nutrition, ensure_ascii=False) if isinstance(nutrition, dict) and nutrition else ""
    elif ingredients is not None or base_servings is not None:
        # Сброс кешированного КБЖУ при изменении состава или базовых порций
        new_nutr_json = ""
    else:
        new_nutr_json = str(existing.get("nutrition_json") or "")

    await conn.execute(
        """
        UPDATE user_recipes
        SET title = ?, desc = ?, tags_json = ?, time_minutes = ?, base_servings = ?,
            ingredients_json = ?, steps_json = ?, nutrition_json = ?, updated_at = ?
        WHERE user_id = ? AND recipe_key = ?
        """,
        (
            new_title,
            new_desc,
            new_tags_json,
            new_time,
            new_serv,
            new_ing_json,
            new_steps_json,
            new_nutr_json,
            now,
            int(user_id),
            key,
        ),
    )
    hid = existing.get("household_id")
    await conn.execute(
        """
        UPDATE meal_plans
        SET title = ?, time_minutes = ?, updated_at = ?
        WHERE recipe_id = ? AND status = 'planned'
          AND (user_id = ? OR (? IS NOT NULL AND household_id = ?))
        """,
        (new_title, new_time, now, key, int(user_id), hid, hid),
    )
    await conn.commit()
    return await get_user_recipe_by_key(conn, int(user_id), key)


async def delete_user_recipe_by_key(
    conn: aiosqlite.Connection,
    user_id: int,
    recipe_key: str,
) -> bool:
    """Удалить личный рецепт автора и очистить незакрытые запланированные слоты meal_plans."""
    key = str(recipe_key or "").strip()
    if not key:
        return False
    cur_meta = await conn.execute(
        "SELECT household_id FROM user_recipes WHERE user_id = ? AND recipe_key = ?",
        (int(user_id), key),
    )
    meta = await cur_meta.fetchone()
    hid = meta["household_id"] if meta else None
    cur = await conn.execute(
        "DELETE FROM user_recipes WHERE user_id = ? AND recipe_key = ?",
        (int(user_id), key),
    )
    deleted = (cur.rowcount or 0) > 0
    if deleted:
        await conn.execute(
            """
            DELETE FROM meal_plans
            WHERE recipe_id = ? AND status = 'planned'
              AND (user_id = ? OR (? IS NOT NULL AND household_id = ?))
            """,
            (key, int(user_id), hid, hid),
        )
    await conn.commit()
    return deleted

