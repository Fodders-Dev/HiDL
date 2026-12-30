"""Загрузка/кэширование рецептов, подбор блюд из холодильника, готовка и списание продуктов HiDL."""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from services.kitchen_matching import (
    MEAL_SLOT_LABELS,
    _canonical_key,
    _estimate_recipe_qty_in_base,
    _merge_missing_items,
    _pantry_covers_item,
    _recipe_matches_excluded_terms,
    from_base,
    infer_meal_slot,
    ingredients_match,
    is_staple_ingredient,
    match_recipe_to_pantry,
    parse_bulk_pantry_text,
    recipe_allowed_for_profile,
    scale_qty,
    to_base,
)
from utils.rows import rows_to_dicts


def _hub():
    import services.kitchen_ai as _mod
    return _mod


_RECIPES_CACHE: Optional[
    Tuple[Tuple[str, int, int], List[Dict[str, Any]], Dict[str, Dict[str, Any]]]
] = None


def _clone_recipe(recipe: Dict[str, Any]) -> Dict[str, Any]:
    """Быстрый 2-уровневый структурный клон рецепта для защиты кэша от мутаций."""
    cloned = dict(recipe)
    ings = cloned.get("ingredients")
    if isinstance(ings, list):
        cloned["ingredients"] = [dict(i) if isinstance(i, dict) else i for i in ings]
    tags = cloned.get("tags")
    if isinstance(tags, list):
        cloned["tags"] = list(tags)
    steps = cloned.get("steps")
    if isinstance(steps, list):
        cloned["steps"] = list(steps)
    nutr = cloned.get("nutrition")
    if isinstance(nutr, dict):
        cloned["nutrition"] = dict(nutr)
    return cloned


def _get_cached_recipes_data() -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """Прочитать и закэшировать каталог рецептов по (путь, st_mtime_ns, st_size)."""
    global _RECIPES_CACHE
    hub = _hub()
    path = Path(hub.RECIPES_FILE)
    try:
        st = path.stat()
    except OSError:
        _RECIPES_CACHE = None
        hub._RECIPES_CACHE = None
        return [], {}
    cache_key = (str(path), int(st.st_mtime_ns), int(st.st_size))
    cache = getattr(hub, "_RECIPES_CACHE", None)
    if cache is not None and cache[0] == cache_key:
        if _RECIPES_CACHE is not cache:
            _RECIPES_CACHE = cache
        return cache[1], cache[2]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return [], {}
    if not isinstance(data, list):
        return [], {}
    items = [item for item in data if isinstance(item, dict)]
    by_id: Dict[str, Dict[str, Any]] = {}
    for item in items:
        rid = str(item.get("id") or "")
        if rid and rid not in by_id:
            by_id[rid] = item
    cache = (cache_key, items, by_id)
    _RECIPES_CACHE = cache
    hub._RECIPES_CACHE = cache
    return items, by_id


def get_recipe_index() -> Dict[str, Dict[str, Any]]:
    """Вернуть O(1)-индекс базовых рецептов (id -> структурный клон рецепта)."""
    _, by_id = _get_cached_recipes_data()
    return {rid: _clone_recipe(item) for rid, item in by_id.items()}


def load_recipes() -> List[Dict[str, Any]]:
    """Загрузить каталог рецептов из JSON (с кэшем и изоляцией от мутаций)."""
    items, _ = _get_cached_recipes_data()
    return [_clone_recipe(item) for item in items]


def get_recipe(recipe_id: str) -> Optional[Dict[str, Any]]:
    """Найти рецепт по ID в базовом каталоге за O(1)."""
    rid = str(recipe_id or "").strip()
    if not rid:
        return None
    _, by_id = _get_cached_recipes_data()
    item = by_id.get(rid)
    return _clone_recipe(item) if item is not None else None


async def load_recipes_for_user(db, user_id: int) -> List[Dict[str, Any]]:
    """Загрузить личные рецепты пользователя и базовый каталог."""
    personal = await _hub().repo.list_user_recipes(db, int(user_id))
    return list(personal) + _hub().load_recipes()


async def get_recipe_for_user(db, user_id: int, recipe_id: str) -> Optional[Dict[str, Any]]:
    """Найти рецепт по ID сначала среди личных рецептов пользователя, затем в базовом каталоге."""
    rid = str(recipe_id or "").strip()
    if not rid:
        return None
    personal = await _hub().repo.get_user_recipe_by_key(db, int(user_id), rid)
    if personal is not None:
        return personal
    return _hub().get_recipe(rid)


def get_quick_recipes(
    profile: str, limit: int = 3, max_minutes: int = 30
) -> List[Dict[str, Any]]:
    """Вернуть до `limit` быстрых рецептов под профиль питания пользователя."""
    allowed = [r for r in _hub().load_recipes() if recipe_allowed_for_profile(r, profile)]
    quick = [r for r in allowed if int(r.get("time_minutes") or 999) <= max_minutes]
    quick.sort(key=lambda r: int(r.get("time_minutes") or 999))
    return (quick or allowed)[:limit]


async def get_user_meal_profile(db, user_id: int) -> str:
    """Получить профиль питания пользователя ('omnivore'/'vegetarian'/'vegan')."""
    wellness = await _hub().repo.get_wellness(db, user_id)
    profile = (dict(wellness) if wellness else {}).get("meal_profile", "omnivore")
    return profile if profile in {"omnivore", "vegetarian", "vegan"} else "omnivore"


async def suggest_meals_now(
    db,
    user: Dict[str, Any],
    *,
    energy: str = "normal",
    meal_slot: Optional[str] = None,
    exclude_ids: Optional[Iterable[str]] = None,
    excluded_terms: Optional[Iterable[str]] = None,
    limit: int = 3,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Подобрать лучшие блюда прямо сейчас с учётом холодильника, времени, энергии и диеты."""
    mod = _hub()
    now = now_utc or mod.utc_now()
    user_id = int(user["id"])
    tz = user.get("timezone") or "UTC"
    local_hhmm = mod.format_time_local(now, tz)
    try:
        local_hour = int(local_hhmm.split(":")[0])
    except Exception:
        local_hour = 13

    eff_slot = meal_slot if meal_slot in {"breakfast", "lunch", "dinner"} else infer_meal_slot(local_hour)
    eff_energy = energy if energy in {"low", "normal", "shop"} else "normal"
    profile = await mod.get_user_meal_profile(db, user_id)
    local_today = mod.local_date_str(now, tz)
    pantry = rows_to_dicts(await mod.repo.list_active_fresh_pantry_items(db, user_id, local_today))
    recent_since = (datetime.date.fromisoformat(local_today) - datetime.timedelta(days=4)).isoformat()
    recent_ids = set(await mod.repo.get_recent_meal_recipe_ids(db, user_id, recent_since))
    advice = await mod.fitness_nutrition.get_daily_nutrition_advice(db, user, now_utc=now)
    excl_id_set = {str(x) for x in (exclude_ids or []) if x}
    excl_terms = list(excluded_terms or [])

    all_user_recipes = await mod.load_recipes_for_user(db, user_id)
    allowed = [
        r for r in all_user_recipes
        if recipe_allowed_for_profile(r, profile)
        and str(r.get("id") or "") not in excl_id_set
        and not _recipe_matches_excluded_terms(r, excl_terms)
    ]

    scored: List[Dict[str, Any]] = []
    for recipe in allowed:
        rid = str(recipe.get("id") or "")
        tags = set(recipe.get("tags") or [])
        t_min = int(recipe.get("time_minutes") or 25)
        match = match_recipe_to_pantry(recipe, pantry, servings=2, local_today=local_today)
        cov = float(match["coverage"])
        miss_cnt = len(match["missing"])

        score = cov * 45.0
        if eff_slot in tags:
            score += 20.0
        elif eff_slot == "breakfast" and "snack" in tags:
            score += 8.0
        elif eff_slot in {"lunch", "dinner"} and tags.intersection({"lunch", "dinner"}):
            score += 10.0

        if eff_energy == "low":
            if t_min <= 15:
                score += 26.0
            elif t_min <= 20:
                score += 10.0
            else:
                score -= 22.0
        elif eff_energy == "normal":
            if t_min <= 30:
                score += 12.0
            elif t_min > 40:
                score -= 10.0
        elif eff_energy == "shop":
            if 1 <= miss_cnt <= 2 and t_min <= 45:
                score += 18.0
            elif miss_cnt == 0:
                score += 8.0

        if miss_cnt == 0 and pantry:
            score += 15.0
        if rid in recent_ids:
            score -= 18.0

        nutrition = mod.fitness_nutrition.estimate_recipe_nutrition(recipe)
        score += mod.fitness_nutrition.score_recipe_for_macros(nutrition, advice)

        scored.append(
            {
                "recipe": recipe,
                "have": match["have"],
                "missing": match["missing"],
                "coverage": cov,
                "nutrition": nutrition,
                "score": round(score, 2),
            }
        )

    scored.sort(
        key=lambda item: (
            -item["score"],
            len(item["missing"]),
            int(item["recipe"].get("time_minutes") or 999),
        )
    )

    return {
        "meal_slot": eff_slot,
        "meal_slot_label": MEAL_SLOT_LABELS.get(eff_slot, "приём пищи"),
        "energy": eff_energy,
        "meal_profile": profile,
        "pantry_count": len(pantry),
        "daily_advice": advice,
        "suggestions": scored[:limit],
    }


async def suggest_almost_ready_recipes(
    db,
    user: Dict[str, Any],
    *,
    max_missing: int = 2,
    meal_slot: Optional[str] = None,
    exclude_ids: Optional[Iterable[str]] = None,
    limit: int = 30,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Подобрать рецепты, к которым не хватает строго от 1 до `max_missing` продуктов."""
    mod = _hub()
    now = now_utc or mod.utc_now()
    user_id = int(user["id"])
    tz = user.get("timezone") or "UTC"
    local_hhmm = mod.format_time_local(now, tz)
    try:
        local_hour = int(local_hhmm.split(":")[0])
    except Exception:
        local_hour = 13

    eff_slot = meal_slot if meal_slot in {"breakfast", "lunch", "dinner"} else infer_meal_slot(local_hour)
    eff_max = max(1, min(3, int(max_missing or 2)))
    profile = await mod.get_user_meal_profile(db, user_id)
    local_today = mod.local_date_str(now, tz)
    pantry = rows_to_dicts(await mod.repo.list_active_fresh_pantry_items(db, user_id, local_today))
    soon_rows, _ = await mod.repo.pantry_expiring(db, user_id, local_today, window_days=3)
    expiring_names = [str(r.get("name") or "") for r in rows_to_dicts(soon_rows) if r.get("name")]

    recent_since = (datetime.date.fromisoformat(local_today) - datetime.timedelta(days=4)).isoformat()
    recent_ids = set(await mod.repo.get_recent_meal_recipe_ids(db, user_id, recent_since))
    advice = await mod.fitness_nutrition.get_daily_nutrition_advice(db, user, now_utc=now)
    excl_id_set = {str(x) for x in (exclude_ids or []) if x}

    all_user_recipes = await mod.load_recipes_for_user(db, user_id)
    allowed = [
        r for r in all_user_recipes
        if recipe_allowed_for_profile(r, profile) and str(r.get("id") or "") not in excl_id_set
    ]

    with_have: List[Dict[str, Any]] = []
    any_missing: List[Dict[str, Any]] = []
    for recipe in allowed:
        rid = str(recipe.get("id") or "")
        tags = set(recipe.get("tags") or [])
        t_min = int(recipe.get("time_minutes") or 25)
        match = match_recipe_to_pantry(recipe, pantry, servings=2, local_today=local_today)
        miss_cnt = len(match["missing"])
        if not (1 <= miss_cnt <= eff_max):
            continue

        cov = float(match["coverage"])
        used_expiring: List[str] = []
        if expiring_names and match["have"]:
            for exp_name in expiring_names:
                if any(ingredients_match(exp_name, str(h.get("name") or "")) for h in match["have"]):
                    used_expiring.append(exp_name)

        score = cov * 50.0 + (14.0 if miss_cnt == 1 else 6.0)
        if used_expiring:
            score += 12.0
        if eff_slot in tags:
            score += 10.0
        if t_min <= 25:
            score += 6.0
        if rid in recent_ids:
            score -= 16.0

        nutrition = mod.fitness_nutrition.estimate_recipe_nutrition(recipe)
        score += mod.fitness_nutrition.score_recipe_for_macros(nutrition, advice)

        entry = {
            "recipe": recipe,
            "have": match["have"],
            "missing": match["missing"],
            "coverage": cov,
            "nutrition": nutrition,
            "uses_expiring": used_expiring,
            "score": round(score, 2),
        }
        any_missing.append(entry)
        if match["have"]:
            with_have.append(entry)

    candidates = with_have if (pantry and with_have) else any_missing
    candidates.sort(
        key=lambda item: (
            -item["score"],
            len(item["missing"]),
            int(item["recipe"].get("time_minutes") or 999),
        )
    )
    eff_limit = max(1, int(limit or 30))
    return {
        "meal_slot": eff_slot,
        "meal_slot_label": MEAL_SLOT_LABELS.get(eff_slot, "приём пищи"),
        "meal_profile": profile,
        "pantry_count": len(pantry),
        "max_missing": eff_max,
        "total_matches": len(candidates),
        "daily_advice": advice,
        "suggestions": candidates[:eff_limit],
    }


async def add_missing_ingredients_to_shopping(
    db,
    user_id: int,
    missing_items: Iterable[Dict[str, Any]],
    *,
    scope: str = "household",
) -> Dict[str, List[Dict[str, Any]]]:
    """Добавить только недостающие продукты в список покупок без дублей."""
    mod = _hub()
    pantry = rows_to_dicts(await mod.repo.list_active_fresh_pantry_items(db, user_id))
    shop_rows = [
        r for r in rows_to_dicts(await mod.repo.list_shopping_items(db, user_id, scope=scope))
        if not r.get("is_bought")
    ]

    added: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    for item in _merge_missing_items(missing_items):
        name = item["name"]
        qty = float(item.get("qty") or 1.0)
        unit = str(item.get("unit") or "шт")
        in_pantry = _pantry_covers_item(pantry, name, qty, unit)
        in_shop = any(ingredients_match(name, str(s.get("item_name") or "")) for s in shop_rows)
        if in_pantry or in_shop:
            skipped.append(item)
            continue
        new_id = await mod.repo.create_shopping_item(
            db, user_id, name, qty=qty, unit=unit, category="food", scope=scope
        )
        added_entry = {"id": new_id, "name": name, "qty": qty, "unit": unit}
        added.append(added_entry)
        shop_rows.append({"item_name": name, "is_bought": 0})
    return {"added": added, "skipped": skipped}


async def commit_cooked_recipe(
    db,
    user: Dict[str, Any],
    recipe_id: str,
    *,
    servings: int = 2,
    meal_slot: Optional[str] = None,
    recipe_override: Optional[Dict[str, Any]] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Списать продукты за приготовленное блюдо, обновить меню и начислить карму/закрыть Пульс."""
    mod = _hub()
    user_id = int(user["id"])
    recipe = dict(recipe_override) if isinstance(recipe_override, dict) else await mod.get_recipe_for_user(db, user_id, recipe_id)
    if not recipe:
        return {"ok": False, "error": "Рецепт не найден."}

    now = now_utc or mod.utc_now()
    tz = user.get("timezone") or "UTC"
    local_date = mod.local_date_str(now, tz)
    local_hhmm = mod.format_time_local(now, tz)
    try:
        local_hour = int(local_hhmm.split(":")[0])
    except Exception:
        local_hour = 13

    pantry = rows_to_dicts(await mod.repo.list_active_fresh_pantry_items(db, user_id, local_date))
    match = match_recipe_to_pantry(recipe, pantry, servings=servings, local_today=local_date)

    balances: Dict[int, float] = {
        int(p["id"]): float(p.get("amount") or 0) for p in pantry
    }
    pantry_units: Dict[int, str] = {
        int(p["id"]): str(p.get("unit") or "шт") for p in pantry
    }

    deducted: List[Dict[str, Any]] = []
    for item in match["have"]:
        pid = int(item["pantry_id"])
        cur_amt = balances.get(pid, 0.0)
        if cur_amt <= 0:
            continue
        p_unit = pantry_units.get(pid, "шт")
        n_unit = str(item.get("unit") or "")
        n_qty = float(item.get("qty") or 0)

        need_base, kind_n = to_base(n_qty, n_unit)
        have_base, kind_h = to_base(cur_amt, p_unit)

        if kind_n == kind_h and kind_n != "other":
            need_in_pantry = from_base(need_base, p_unit)
            new_amt = max(0.0, cur_amt - need_in_pantry)
        elif kind_h == "count":
            if kind_n == "count":
                new_amt = max(0.0, cur_amt - max(1.0, n_qty))
            else:
                ck = _canonical_key(str(item.get("name") or ""))
                nu_low = n_unit.strip().lower()
                is_condiment = ck in {"oil_veg", "soy_sauce", "sweet_chili", "sweet_sour", "teriyaki", "ketchup"} or any(
                    tok in nu_low for tok in ("ч.л", "ст.л", "кап", "щеп")
                ) or (kind_n in {"weight", "volume"} and need_base <= 60.0)
                step_deduct = 0.15 if is_condiment else (0.5 if (kind_n in {"weight", "volume"} and need_base >= 400.0) else 0.35)
                new_amt = max(0.0, round(cur_amt - step_deduct, 2))
        elif kind_h in {"weight", "volume"}:
            est_base = _estimate_recipe_qty_in_base(
                str(item.get("name") or item.get("pantry_name") or ""),
                n_qty,
                n_unit,
                kind_h,
            )
            if est_base is not None:
                need_in_pantry = from_base(est_base, p_unit)
            else:
                need_in_pantry = from_base(50.0, p_unit)
            new_amt = max(0.0, round(cur_amt - min(cur_amt, need_in_pantry), 2))
        else:
            new_amt = max(0.0, round(cur_amt - 0.25, 2))

        balances[pid] = new_amt
        if new_amt <= 0.01:
            await mod.repo.delete_pantry_item(db, user_id, pid)
        else:
            await mod.repo.update_pantry_item(db, user_id, pid, amount=round(new_amt, 2))
        deducted.append({
            "pantry_id": pid,
            "name": item["pantry_name"],
            "before": round(cur_amt, 2),
            "remaining": round(new_amt, 2),
            "unit": p_unit,
        })

    target_rid = str(recipe.get("adapted_from_id") or recipe.get("id") or recipe_id)
    today_plan = await mod.repo.get_meal_plan_for_date(db, user_id, local_date)
    marked_slot: Optional[str] = None
    for slot_row in today_plan:
        if str(slot_row.get("recipe_id") or "") == target_rid:
            await mod.repo.mark_meal_plan_status(db, user_id, local_date, str(slot_row["meal_slot"]), "cooked")
            marked_slot = str(slot_row["meal_slot"])
            break
    if marked_slot is None and meal_slot in {"breakfast", "lunch", "dinner"}:
        for slot_row in today_plan:
            if str(slot_row.get("meal_slot") or "") == meal_slot and slot_row.get("status") == "planned":
                await mod.repo.mark_meal_plan_status(db, user_id, local_date, meal_slot, "cooked")
                marked_slot = meal_slot
                break

    if meal_slot in {"breakfast", "lunch", "dinner"}:
        pulse_food_slot = meal_slot
    elif local_hour < 11:
        pulse_food_slot = "breakfast"
    elif local_hour < 16:
        pulse_food_slot = "lunch"
    else:
        pulse_food_slot = "dinner"
    chk = await mod.repo.get_pulse_checkin(db, user_id, local_date, pulse_food_slot)
    pulse_closed = ""
    if chk and chk.get("status") in {"pending", "snoozed"}:
        pulse_res = await mod.pulse_service.complete_checkin(db, user, int(chk["id"]), now_utc=now)
        karma_info = pulse_res.get("karma") or {}
        karma_delta = int(karma_info.get("delta") or 0)
        score_after = karma_info.get("score_after")
        pulse_closed = pulse_food_slot
    else:
        karma_res = await mod.karma_service.record_karma_event(
            db,
            user,
            domain="food",
            event_type="cooked_meal",
            delta=3,
            reason=f"Приготовил: {recipe['title']}",
            now_utc=now,
        )
        karma_delta = int(karma_res.get("delta") or 0)
        score_after = karma_res.get("score_after")

    return {
        "ok": True,
        "recipe": recipe,
        "nutrition_per_serving": mod.fitness_nutrition.estimate_recipe_nutrition(recipe),
        "deducted": deducted,
        "missing": match["missing"],
        "marked_slot": marked_slot,
        "pulse_closed": pulse_closed,
        "karma_delta": karma_delta,
        "score_after": score_after,
    }


async def deduct_pantry_entry(
    db,
    user_id: int,
    pantry_id: int,
    deduct_qty: Optional[float],
) -> Dict[str, Any]:
    """Списать указанное количество продукта из холодильника (или удалить, если осталось <= 0.01)."""
    mod = _hub()
    uid = int(user_id)
    pid = int(pantry_id)
    pantry = rows_to_dicts(await mod.repo.list_pantry_items(db, uid))
    target = next((p for p in pantry if int(p.get("id") or 0) == pid), None)
    if not target:
        return {"ok": False, "error": "not_found"}

    cur_amt = float(target.get("amount") or 0.0)
    p_unit = str(target.get("unit") or "шт").strip()
    p_name = str(target.get("name") or "Продукт").strip()

    if deduct_qty is None or cur_amt - float(deduct_qty) <= 0.01:
        await mod.repo.delete_pantry_item(db, uid, pid)
        return {
            "ok": True,
            "pantry_id": pid,
            "name": p_name,
            "unit": p_unit,
            "deducted": round(cur_amt, 2),
            "remaining": 0.0,
            "deleted": True,
            "prev_item": dict(target),
        }

    eff_deduct = round(max(0.0, float(deduct_qty)), 2)
    new_amt = round(max(0.0, cur_amt - eff_deduct), 2)
    await mod.repo.update_pantry_item(db, uid, pid, amount=new_amt)
    return {
        "ok": True,
        "pantry_id": pid,
        "name": p_name,
        "unit": p_unit,
        "deducted": eff_deduct,
        "remaining": new_amt,
        "deleted": False,
        "prev_item": dict(target),
    }


async def bulk_add_pantry_items(
    db,
    user_id: int,
    text: str,
) -> Dict[str, Any]:
    """Добавить список продуктов в холодильник в 1 сообщение и вычеркнуть их из покупок."""
    mod = _hub()
    parsed = parse_bulk_pantry_text(text)
    added: List[Dict[str, Any]] = []
    synced_shopping: List[str] = []

    for item in parsed:
        pid = await mod.repo.upsert_pantry_item_merged(
            db,
            user_id,
            item["name"],
            item["amount"],
            item["unit"],
            None,
            item["category"],
        )
        synced = await mod.repo.find_and_delete_shopping_item_by_name(
            db, user_id, item["name"], scope="household"
        )
        if synced and synced.get("item_name"):
            synced_shopping.append(str(synced["item_name"]))
        added.append({**item, "id": pid})

    return {"added": added, "synced_shopping": synced_shopping}


def _consume_virtual_pool(
    pool: List[Dict[str, Any]],
    ingredients: List[Dict[str, Any]],
    *,
    name_key: str = "name",
    qty_key: str = "amount",
) -> set[int]:
    """Списать ингредиенты из виртуального остатка (для расчёта меню на несколько дней)."""
    touched: set[int] = set()
    for ing in ingredients:
        if not isinstance(ing, dict) or not ing.get("name"):
            continue
        ing_name = str(ing["name"])
        if is_staple_ingredient(ing_name):
            continue
        need_qty = float(ing.get("qty") or 1.0)
        need_unit = str(ing.get("unit") or "шт")
        need_base, kind_n = to_base(need_qty, need_unit)
        for p_idx, p in enumerate(pool):
            cur_amt = float(p.get(qty_key) or 0)
            if cur_amt <= 1e-6 or not ingredients_match(ing_name, str(p.get(name_key) or "")):
                continue
            p_unit = str(p.get("unit") or "шт")
            have_base, kind_h = to_base(cur_amt, p_unit)
            if kind_n == kind_h and kind_n != "other":
                take_base = min(have_base, need_base)
                p[qty_key] = max(0.0, round(from_base(have_base - take_base, p_unit), 3))
                touched.add(p_idx)
                need_base -= take_base
                if need_base <= 1e-6:
                    break
            elif kind_h == "count":
                ck = _canonical_key(ing_name)
                step = 0.15 if ck in {"oil_veg", "soy_sauce", "sweet_chili", "sweet_sour", "teriyaki", "ketchup"} else 0.35
                p[qty_key] = max(0.0, round(cur_amt - step, 2))
                touched.add(p_idx)
                break
            elif kind_h in {"weight", "volume"}:
                est_base = _estimate_recipe_qty_in_base(ing_name, need_qty, need_unit, kind_h)
                take_in_p = from_base(est_base, p_unit) if est_base is not None else from_base(50.0, p_unit)
                p[qty_key] = max(0.0, round(cur_amt - min(cur_amt, take_in_p), 2))
                touched.add(p_idx)
                break
            else:
                p[qty_key] = max(0.0, round(cur_amt - 0.25, 2))
                touched.add(p_idx)
                break
    return touched


def _subtract_from_pool_and_get_shortfall(
    pool: List[Dict[str, Any]],
    name: str,
    needed_qty: float,
    needed_unit: str,
    *,
    name_key: str,
    qty_key: str,
) -> float:
    """Вычесть доступное количество из виртуального пула и вернуть оставшуюся нехватку."""
    rem = float(needed_qty or 0)
    if rem <= 1e-6:
        return 0.0
    need_base, kind_n = to_base(rem, needed_unit)

    for entry in pool:
        cur_amt = float(entry.get(qty_key) or 0)
        if cur_amt <= 1e-6 or not ingredients_match(name, str(entry.get(name_key) or "")):
            continue
        e_unit = str(entry.get("unit") or "шт")
        have_base, kind_h = to_base(cur_amt, e_unit)
        if kind_n == kind_h and kind_n != "other":
            take_base = min(have_base, need_base)
            entry[qty_key] = max(0.0, round(from_base(have_base - take_base, e_unit), 3))
            need_base -= take_base
            rem = max(0.0, from_base(need_base, needed_unit))
            if need_base <= 1e-6:
                return 0.0
        elif kind_n == "other" and (needed_unit or "").strip().lower() == e_unit.strip().lower():
            take = min(cur_amt, rem)
            entry[qty_key] = max(0.0, round(cur_amt - take, 3))
            rem = max(0.0, rem - take)
            if rem <= 1e-6:
                return 0.0
        else:
            return 0.0
    return rem


async def compute_meal_plan_missing_shopping(
    db,
    user: Dict[str, Any],
    plan_rows: List[Dict[str, Any]],
    *,
    pantry_items: Optional[List[Dict[str, Any]]] = None,
    recipes_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
    local_today: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Собрать недостающие продукты по плану питания за вычетом холодильника и активных покупок."""
    mod = _hub()
    user_id = int(user["id"])
    if pantry_items is not None:
        raw_pantry = pantry_items
    else:
        raw_pantry = rows_to_dicts(await mod.repo.list_active_fresh_pantry_items(db, user_id, local_today))
    pantry_pool = [dict(p) for p in raw_pantry]
    shop_pool = [
        dict(r) for r in rows_to_dicts(await mod.repo.list_shopping_items(db, user_id, scope="household"))
        if not r.get("is_bought")
    ]

    raw_needed: List[Dict[str, Any]] = []
    for row in plan_rows:
        if row.get("status") == "cooked":
            continue
        ings = row.get("ingredients") or []
        if not ings and row.get("recipe_id"):
            rid_str = str(row["recipe_id"])
            rec = (
                recipes_by_id.get(rid_str)
                if recipes_by_id is not None
                else await mod.get_recipe_for_user(db, user_id, rid_str)
            )
            ings = list(rec.get("ingredients") or []) if rec else []
        for ing in ings:
            if not isinstance(ing, dict) or not ing.get("name"):
                continue
            raw_needed.append(
                {
                    "name": str(ing["name"]),
                    "qty": float(ing.get("qty") or 1.0),
                    "unit": str(ing.get("unit") or "шт"),
                }
            )

    merged = _merge_missing_items(raw_needed)
    missing: List[Dict[str, Any]] = []
    for item in merged:
        name = item["name"]
        rem = float(item["qty"] or 1.0)
        unit = str(item["unit"] or "шт")
        rem = _subtract_from_pool_and_get_shortfall(
            pantry_pool, name, rem, unit, name_key="name", qty_key="amount"
        )
        if rem <= 1e-6:
            continue
        rem = _subtract_from_pool_and_get_shortfall(
            shop_pool, name, rem, unit, name_key="item_name", qty_key="quantity"
        )
        if rem <= 1e-6:
            continue
        missing.append({"name": name, "qty": scale_qty(rem, 1.0, unit), "unit": unit})
    return missing
