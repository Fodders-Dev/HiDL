"""Адаптация рецептов под холодильник и ИИ-шеф из остатков продуктов HiDL."""

from __future__ import annotations

import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set

from services.kitchen_matching import (
    MEAL_SLOT_LABELS,
    _WS_RE,
    _expiring_pantry_id_set,
    _normalize_unit,
    _offline_substitute_missing,
    _pantry_item_allowed_for_adapt,
    infer_meal_slot,
    ingredients_match,
    match_recipe_to_pantry,
)
from utils.pantry import format_quantity
from utils.rows import rows_to_dicts

if TYPE_CHECKING:
    from llm_client import LLMClient


def _hub():
    import services.kitchen_ai as _mod
    return _mod


_ADAPT_SYSTEM_PROMPT = (
    "Ты — шеф-повар HiDL. Пользователь хочет приготовить рецепт, но 1-3 ингредиентов нет дома.\n"
    "Подбери замену или пропуск СТРОГО из доступных продуктов в списке «В холодильнике» (никаких выдуманных продуктов!).\n"
    "Ответь СТРОГО валидным JSON:\n"
    "{\"substitutions\": [{\"missing_name\": str, \"action\": \"replace\"|\"skip\"|\"keep\", "
    "\"replacement\": str, \"reason\": str}], \"note\": str}.\n"
    "Правила:\n"
    "1. Если action='replace', replacement ОБЯЗАН дословно совпадать с названием одного из продуктов в списке холодильника.\n"
    "2. Отдавай приоритет продуктам с пометкой [истекает].\n"
    "3. Посыпки/мелкие акценты (орехи 10-20 г, вяленые томаты, лимон/зелень для подачи) можно помечать action='skip' или заменять похожим.\n"
    "4. Строго соблюдай профиль питания пользователя (vegan -> без молочки, яиц и мяса)."
)


def _build_adapt_pantry_prompt_lines(
    pantry: List[Dict[str, Any]],
    *,
    profile: str,
    exp_ids: Set[int],
) -> List[str]:
    pantry_lines: List[str] = []
    for p in pantry[:45]:
        if float(p.get("amount") or 0) <= 1e-6:
            continue
        if not _pantry_item_allowed_for_adapt(str(p.get("name") or ""), profile):
            continue
        tag = " [истекает]" if int(p.get("id") or 0) in exp_ids else ""
        pantry_lines.append(f"- {p['name']} ({format_quantity(p.get('amount'), p.get('unit'))}){tag}")
    return pantry_lines


def _apply_llm_adapt_substitutions(
    raw_subs: Any,
    subs_by_missing: Dict[str, Dict[str, Any]],
    pantry: List[Dict[str, Any]],
    *,
    profile: str,
) -> None:
    if not isinstance(raw_subs, list):
        return
    for raw_s in raw_subs:
        if not isinstance(raw_s, dict):
            continue
        m_name = str(raw_s.get("missing_name") or "").strip()
        act = str(raw_s.get("action") or "").strip().lower()
        rep = str(raw_s.get("replacement") or "").strip()
        reason = str(raw_s.get("reason") or "").strip()
        key = m_name.casefold()
        if key not in subs_by_missing:
            key = next((k for k in subs_by_missing if k in key or key in k), "")
        if not key:
            continue
        if act == "replace":
            matched_p = next(
                (
                    p for p in pantry
                    if float(p.get("amount") or 0) > 1e-6
                    and _pantry_item_allowed_for_adapt(str(p.get("name") or ""), profile)
                    and (
                        str(p.get("name") or "").casefold() == rep.casefold()
                        or ingredients_match(rep, str(p.get("name") or ""))
                    )
                ),
                None,
            )
            if matched_p is not None:
                subs_by_missing[key] = {
                    "missing_name": subs_by_missing[key]["missing_name"],
                    "action": "replace",
                    "replacement": str(matched_p["name"]),
                    "pantry_id": int(matched_p["id"]),
                    "reason": reason or "есть в холодильнике",
                }
        elif act == "skip":
            subs_by_missing[key] = {
                "missing_name": subs_by_missing[key]["missing_name"],
                "action": "skip",
                "replacement": "",
                "reason": reason or "можно пропустить",
            }


def _assemble_adapted_recipe(
    recipe: Dict[str, Any],
    recipe_id: str,
    subs_by_missing: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    new_ingredients: List[Dict[str, Any]] = []
    for ing in recipe.get("ingredients") or []:
        if not isinstance(ing, dict):
            continue
        iname = str(ing.get("name") or "").strip()
        sub = subs_by_missing.get(iname.casefold())
        if sub is None:
            new_ingredients.append(dict(ing))
        elif sub["action"] == "replace" and sub.get("replacement"):
            upd = dict(ing)
            upd["name"] = sub["replacement"]
            new_ingredients.append(upd)
        elif sub["action"] == "skip":
            continue
        else:
            new_ingredients.append(dict(ing))

    adapted_recipe = dict(recipe)
    adapted_recipe["adapted_from_id"] = str(recipe.get("id") or recipe_id)
    adapted_recipe["title"] = f"{recipe.get('title', 'Рецепт')} (под холодильник)"
    adapted_recipe["ingredients"] = new_ingredients
    adapted_recipe["nutrition"] = None
    adapted_recipe["nutrition"] = _hub().fitness_nutrition.estimate_recipe_nutrition(adapted_recipe)
    return adapted_recipe


async def adapt_recipe_to_pantry(
    db,
    user: Dict[str, Any],
    recipe_id: str,
    *,
    servings: int = 2,
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Подобрать замены или пропуск для 1-3 недостающих продуктов рецепта строго по реальному холодильнику."""
    mod = _hub()
    user_id = int(user["id"])
    recipe = await mod.get_recipe_for_user(db, user_id, recipe_id)
    if not recipe:
        return {"ok": False, "error": "not_found", "message": "Рецепт не найден."}

    now = now_utc or mod.utc_now()
    tz = str(user.get("timezone") or "UTC")
    local_today = mod.local_date_str(now, tz)
    base_date = datetime.date.fromisoformat(local_today)
    pantry = rows_to_dicts(await mod.repo.list_active_fresh_pantry_items(db, user_id, local_today))
    profile = await mod.get_user_meal_profile(db, user_id)

    match = match_recipe_to_pantry(recipe, pantry, servings=servings, local_today=local_today)
    missing = list(match["missing"])
    have = list(match["have"])
    if not missing:
        return {"ok": True, "already_complete": True, "orig_recipe": recipe, "adapted_recipe": recipe, "substitutions": []}

    if not pantry or (match["coverage"] < 0.50 and len(missing) > 3):
        return {
            "ok": False,
            "error": "too_many_missing",
            "missing": missing,
            "coverage": match["coverage"],
            "orig_recipe": recipe,
        }

    have_ids = {int(h["pantry_id"]) for h in have if h.get("pantry_id") is not None}
    offline_subs = _offline_substitute_missing(
        missing, pantry, have_pantry_ids=have_ids, meal_profile=profile, base_date=base_date
    )
    subs_by_missing: Dict[str, Dict[str, Any]] = {
        str(s["missing_name"]).casefold(): s for s in offline_subs
    }

    client = llm_client_instance or mod.default_llm_client
    used_llm = False
    note = ""
    if client.is_configured() and len(missing) <= 4:
        exp_ids = _expiring_pantry_id_set(pantry, base_date)
        pantry_lines = _build_adapt_pantry_prompt_lines(pantry, profile=profile, exp_ids=exp_ids)
        miss_lines = [f"- {m['name']} ({m['qty']:g} {m['unit']})".strip() for m in missing]
        if pantry_lines:
            prompt = (
                f"Рецепт: {recipe.get('title')}\n"
                f"Профиль питания: {profile}\n\n"
                f"Не хватает:\n" + "\n".join(miss_lines) + "\n\n"
                f"В холодильнике:\n" + "\n".join(pantry_lines)
            )
            llm_res = await client.complete_json(_ADAPT_SYSTEM_PROMPT, prompt, temperature=0.1, max_tokens=500)
            if llm_res.ok and isinstance(llm_res.data, dict):
                raw_subs = llm_res.data.get("substitutions") or []
                note = str(llm_res.data.get("note") or "").strip()
                if isinstance(raw_subs, list):
                    used_llm = True
                    _apply_llm_adapt_substitutions(raw_subs, subs_by_missing, pantry, profile=profile)

    ordered_subs = [subs_by_missing[str(m["name"]).casefold()] for m in missing]
    orig_nutrition = mod.fitness_nutrition.estimate_recipe_nutrition(recipe)
    adapted_recipe = _assemble_adapted_recipe(recipe, recipe_id, subs_by_missing)
    after_match = match_recipe_to_pantry(adapted_recipe, pantry, servings=servings, local_today=local_today)
    return {
        "ok": True,
        "already_complete": False,
        "orig_recipe": recipe,
        "adapted_recipe": adapted_recipe,
        "substitutions": ordered_subs,
        "orig_nutrition": orig_nutrition,
        "adapted_nutrition": adapted_recipe["nutrition"],
        "remaining_missing": after_match["missing"],
        "used_llm": used_llm,
        "note": note,
    }


_AI_CHEF_SYSTEM_PROMPT = (
    "Ты — практичный домашний ИИ-шеф HiDL. Придумывай понятные, вкусные рецепты из того, что есть дома, "
    "и подстраивай их под КБЖУ-остаток пользователя на сегодня. Ответь строго JSON-объектом вида: "
    "{\"recipes\": [{\"title\": str, \"desc\": str, \"time_minutes\": int, \"base_servings\": int, "
    "\"tags\": [str], \"nutrition\": {\"kcal\": int, \"protein_g\": float, \"fat_g\": float, \"carbs_g\": float}, "
    "\"ingredients\": [{\"name\": str, \"qty\": float, \"unit\": str}], \"steps\": [str]}]}. "
    "Строго соблюдай диету пользователя (vegan = 0 животных продуктов: без мяса, рыбы, молочки, сыра, яиц, мёда; "
    "vegetarian = без мяса и рыбы). Поле nutrition указывай примерно за 1 порцию. В первую очередь используй скоропортящиеся продукты."
)


def _normalize_ai_recipe(
    raw: Any,
    *,
    profile: str,
    eff_slot: str,
    source: str = "ai_chef",
) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    title = _WS_RE.sub(" ", str(raw.get("title") or "").strip())
    if not title:
        return None
    desc = str(raw.get("desc") or "").strip()
    try:
        t_min = max(5, min(180, int(raw.get("time_minutes") or 20)))
    except (TypeError, ValueError):
        t_min = 20
    try:
        servings = max(1, min(8, int(raw.get("base_servings") or 2)))
    except (TypeError, ValueError):
        servings = 2

    raw_tags = [str(t).strip().lower() for t in (raw.get("tags") or []) if str(t).strip()]
    tags = list(dict.fromkeys(raw_tags))
    if profile == "vegan":
        if "vegan" not in tags:
            tags.append("vegan")
        if "vegetarian" not in tags:
            tags.append("vegetarian")
    elif profile == "vegetarian":
        if "vegetarian" not in tags:
            tags.append("vegetarian")
    elif "omnivore" not in tags:
        tags.append("omnivore")
    if not any(slot in tags for slot in ("breakfast", "lunch", "dinner", "snack")):
        tags.append(eff_slot)
    if t_min <= 15 and "fast" not in tags:
        tags.append("fast")

    ingredients: List[Dict[str, Any]] = []
    for ing in raw.get("ingredients") or []:
        if not isinstance(ing, dict):
            continue
        iname = str(ing.get("name") or "").strip()
        if not iname:
            continue
        try:
            iqty = float(ing.get("qty") or 1.0)
        except (TypeError, ValueError):
            iqty = 1.0
        iunit = _normalize_unit(str(ing.get("unit") or "шт"))
        ingredients.append({"name": iname, "qty": round(max(0.1, iqty), 2), "unit": iunit})

    steps = [str(s).strip() for s in (raw.get("steps") or []) if str(s).strip()]
    if not ingredients or not steps:
        return None

    recipe_obj: Dict[str, Any] = {
        "title": title,
        "desc": desc,
        "time_minutes": t_min,
        "base_servings": servings,
        "tags": tags,
        "nutrition": raw.get("nutrition") if isinstance(raw.get("nutrition"), dict) else None,
        "ingredients": ingredients,
        "steps": steps,
        "source": str(source or "ai_chef"),
    }
    recipe_obj["nutrition"] = _hub().fitness_nutrition.estimate_recipe_nutrition(recipe_obj)
    return recipe_obj


async def generate_ai_recipes_from_pantry(
    db,
    user: Dict[str, Any],
    *,
    meal_slot: Optional[str] = None,
    max_minutes: int = 30,
    count: int = 3,
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Сгенерировать 2–3 новых рецепта через LLM по реальным остаткам холодильника и КБЖУ."""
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
    slot_label = MEAL_SLOT_LABELS.get(eff_slot, "приём пищи")
    profile = await mod.get_user_meal_profile(db, user_id)
    local_today = mod.local_date_str(now, tz)
    pantry = rows_to_dicts(await mod.repo.list_active_fresh_pantry_items(db, user_id, local_today))
    soon, _ = await mod.repo.pantry_expiring(db, user_id, local_today, window_days=3)
    soon_rows = rows_to_dicts(soon)
    expiring_names = [str(r.get("name") or "") for r in soon_rows if r.get("name")]
    advice = await mod.fitness_nutrition.get_daily_nutrition_advice(db, user, now_utc=now)

    client = llm_client_instance or mod.default_llm_client
    if not client.is_configured():
        return {
            "ok": False,
            "error": "llm_not_configured",
            "recipes": [],
            "pantry_count": len(pantry),
            "expiring_names": expiring_names,
            "meal_profile": profile,
            "meal_slot": eff_slot,
            "meal_slot_label": slot_label,
            "daily_advice": advice,
        }

    eff_count = max(1, min(5, int(count or 3)))
    pantry_desc = (
        ", ".join(f"{p['name']} ({p.get('amount', 1)} {p.get('unit', 'шт')})" for p in pantry[:40])
        if pantry
        else "холодильник пуст — предложи простые базовые домашние блюда"
    )
    expiring_desc = ", ".join(expiring_names) if expiring_names else "нет срочных"
    prompt = (
        f"Придумай ровно {eff_count} разных рецепта на {slot_label} до {max_minutes} мин.\n"
        f"Профиль питания: {profile}.\n"
        f"Ориентир по КБЖУ: {advice['chef_hint']}\n"
        f"Продукты в холодильнике: {pantry_desc}.\n"
        f"Скоропортящиеся (используй в первую очередь): {expiring_desc}.\n"
        "Опирайся на имеющиеся продукты; допустимо добавить не больше 1–2 базовых мелочей."
    )
    res = await client.complete_json(
        _AI_CHEF_SYSTEM_PROMPT,
        prompt,
        temperature=0.4,
        max_tokens=1800,
    )
    if not res.ok or not isinstance(res.data, dict):
        return {
            "ok": False,
            "error": res.error or "ai_chef_failed",
            "recipes": [],
            "pantry_count": len(pantry),
            "expiring_names": expiring_names,
            "meal_profile": profile,
            "meal_slot": eff_slot,
            "meal_slot_label": slot_label,
            "daily_advice": advice,
        }

    recipes = [
        rec
        for rec in (_normalize_ai_recipe(r, profile=profile, eff_slot=eff_slot) for r in (res.data.get("recipes") or []))
        if rec is not None
    ][:eff_count]

    return {
        "ok": bool(recipes),
        "error": None if recipes else "no_valid_recipes",
        "recipes": recipes,
        "pantry_count": len(pantry),
        "expiring_names": expiring_names,
        "meal_profile": profile,
        "meal_slot": eff_slot,
        "meal_slot_label": slot_label,
        "daily_advice": advice,
    }
