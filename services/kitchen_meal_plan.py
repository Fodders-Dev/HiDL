"""Генерация меню на 3–4 дня, обогащение КБЖУ, замена слотов и экспорт списка покупок HiDL."""

from __future__ import annotations

import datetime
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from services.kitchen_cart import build_shopping_export
from services.kitchen_matching import (
    _SLOT_MACRO_SHARES,
    _clean_ing_text,
    _expiring_pantry_id_set,
    _match_booster_spec,
    _pantry_item_allowed_for_adapt,
    _pick_pantry_protein_booster,
    detect_recipe_prep_warning,
    ingredients_match,
    is_dry_legume_item,
    is_staple_ingredient,
    match_recipe_to_pantry,
    recipe_allowed_for_profile,
    recipe_expects_ready_legume,
    scale_qty,
    to_base,
)
from services.kitchen_recipes import _consume_virtual_pool
from utils.profile import is_student_mode
from utils.rows import rows_to_dicts


def _hub():
    import services.kitchen_ai as _mod
    return _mod


def _scaled_slot_ingredients(
    recipe: Dict[str, Any],
    portion_mult: float,
    booster: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Сформировать ингредиенты слота с учётом коэффициента порции и белкового дополнения."""
    mult = max(0.5, float(portion_mult or 1.0))
    scaled: List[Dict[str, Any]] = []
    for ing in recipe.get("ingredients") or []:
        if not isinstance(ing, dict) or not ing.get("name"):
            continue
        item = dict(ing)
        unit = str(item.get("unit") or "шт")
        if abs(mult - 1.0) > 1e-6:
            item["qty"] = scale_qty(float(item.get("qty") or 1.0), mult, unit)
        scaled.append(item)
    if booster and booster.get("pantry_name"):
        scaled.append(
            {
                "name": str(booster["pantry_name"]),
                "qty": 1.0,
                "unit": "порц.",
            }
        )
    return scaled


def _enrich_slot_for_targets(
    recipe: Dict[str, Any],
    meal_slot: str,
    *,
    base_nutrition: Dict[str, Any],
    pantry: List[Dict[str, Any]],
    targets: Optional[Dict[str, Any]],
    meal_profile: str,
    used_boosters: Set[str],
) -> Dict[str, Any]:
    base_title = str(recipe.get("title") or "Блюдо").strip()
    bk = float(base_nutrition.get("kcal") or 0)
    bp = float(base_nutrition.get("protein_g") or 0)
    bf = float(base_nutrition.get("fat_g") or 0)
    bc = float(base_nutrition.get("carbs_g") or 0)

    if not targets or targets.get("mindful_mode") or bk <= 0:
        return {
            "title": base_title,
            "portion_mult": 1.0,
            "booster": None,
            "ingredients": _scaled_slot_ingredients(recipe, 1.0, None),
            "est_kcal": int(round(bk)),
            "est_protein_g": round(bp, 1),
            "est_fat_g": round(bf, 1),
            "est_carbs_g": round(bc, 1),
        }

    share = _SLOT_MACRO_SHARES.get(meal_slot, 0.35)
    slot_kcal = float(targets.get("kcal") or 2000) * share
    slot_p = float(targets.get("protein_g") or 100) * share

    mult = 1.0
    if bk < slot_kcal * 0.68:
        cand_mult = 2.0 if bk < slot_kcal * 0.45 else 1.5
        if bk * cand_mult <= slot_kcal * 1.15:
            mult = cand_mult
        elif bk * 1.5 <= slot_kcal * 1.15:
            mult = 1.5

    cur_k = bk * mult
    cur_p = bp * mult
    cur_f = bf * mult
    cur_c = bc * mult

    booster: Optional[Dict[str, Any]] = None
    need_protein = (slot_p - cur_p) >= 9.0
    need_kcal = cur_k < slot_kcal * 0.75
    if need_protein or need_kcal:
        headroom = max(160.0, slot_kcal * 1.25 - cur_k)
        booster = _pick_pantry_protein_booster(
            pantry,
            meal_slot=meal_slot,
            recipe=recipe,
            meal_profile=meal_profile,
            used_boosters=used_boosters,
            max_kcal=headroom,
        )
        if booster:
            used_boosters.add(booster["key"])
            cur_k += booster["kcal"]
            cur_p += booster["protein_g"]
            cur_f += booster["fat_g"]
            cur_c += booster["carbs_g"]

    mult_tag = " (×2)" if mult >= 1.9 else (" (×1.5)" if mult >= 1.4 else "")
    boost_tag = f" + {booster['label']}" if booster else ""
    return {
        "title": f"{base_title}{mult_tag}{boost_tag}",
        "portion_mult": mult,
        "booster": booster,
        "ingredients": _scaled_slot_ingredients(recipe, mult, booster),
        "est_kcal": int(round(cur_k)),
        "est_protein_g": round(cur_p, 1),
        "est_fat_g": round(cur_f, 1),
        "est_carbs_g": round(cur_c, 1),
    }


def _pick_recipe_for_plan_slot(
    candidates: List[Dict[str, Any]],
    *,
    meal_slot: str,
    day_idx: int,
    plan_date: str,
    pantry: List[Dict[str, Any]],
    used_ids: Set[str],
    exclude_ids: Set[str],
    recent_ids: Set[str],
    planned_ingredients: Iterable[str],
    coverage_by_id: Optional[Dict[str, float]] = None,
    missing_count_by_id: Optional[Dict[str, int]] = None,
    expiring_hits_by_id: Optional[Dict[str, int]] = None,
    nutrition_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
    slot_target_kcal: float = 0.0,
    slot_target_protein: float = 0.0,
    slot_target_fat: float = 0.0,
    goal: str = "loss",
) -> Optional[Dict[str, Any]]:
    pool = [r for r in candidates if str(r.get("id") or "") not in used_ids]
    if not pool:
        pool = list(candidates)
    if not pool:
        return None

    is_weekday = False
    try:
        is_weekday = datetime.date.fromisoformat(plan_date).weekday() < 5
    except Exception:
        pass

    fallback_tag = "snack" if meal_slot == "breakfast" else ("dinner" if meal_slot == "lunch" else "lunch")
    ranked: List[Tuple[float, Dict[str, Any]]] = []
    for idx, recipe in enumerate(pool):
        rid = str(recipe.get("id") or "")
        tags = set(recipe.get("tags") or [])
        t_min = int(recipe.get("time_minutes") or 25)
        if coverage_by_id is not None and rid in coverage_by_id:
            cov = coverage_by_id[rid]
            miss_cnt = int((missing_count_by_id or {}).get(rid, 0))
        else:
            m_res = match_recipe_to_pantry(recipe, pantry, servings=2)
            cov = float(m_res["coverage"])
            miss_cnt = len(m_res["missing"])
        exp_hits = int((expiring_hits_by_id or {}).get(rid, 0))

        score = 0.0
        if meal_slot in tags:
            score += 40.0
        elif fallback_tag in tags:
            score += 18.0
        else:
            score -= 20.0

        score += cov * (46.0 if day_idx == 0 else 22.0)
        if day_idx == 0:
            if miss_cnt == 0:
                score += 16.0
            elif miss_cnt >= 2:
                score -= 14.0 * float(miss_cnt - 1)
            score += 10.0 * min(3, exp_hits)
        else:
            if miss_cnt >= 3:
                score -= 6.0 * float(miss_cnt - 2)
            score += 5.0 * min(2, exp_hits)

        if nutrition_by_id and rid in nutrition_by_id and slot_target_kcal > 0:
            nutr = nutrition_by_id[rid]
            rk = float(nutr.get("kcal") or 0)
            rp = float(nutr.get("protein_g") or 0)
            rf = float(nutr.get("fat_g") or 0)
            if rp >= 22.0:
                score += 26.0
            elif rp >= 14.0:
                score += 15.0
            elif rp >= 9.0:
                score += 4.0
            elif meal_slot in {"lunch", "dinner"}:
                score -= 28.0
            elif meal_slot == "breakfast" and rk < 350:
                score -= 14.0

            if 0.45 * slot_target_kcal <= rk <= 1.25 * slot_target_kcal:
                score += 10.0
            elif rk < 220:
                score -= 12.0

            if goal in {"loss", "recomp"} and slot_target_fat > 0 and rf > slot_target_fat * 1.4 and rp < 12.0:
                score -= 12.0

        if planned_ingredients:
            reused = sum(
                1
                for ing in recipe.get("ingredients") or []
                if isinstance(ing, dict)
                and not is_staple_ingredient(str(ing.get("name") or ""))
                and any(ingredients_match(str(ing.get("name") or ""), prev) for prev in planned_ingredients)
            )
            score += min(15.0, reused * 4.0)

        if is_weekday and meal_slot == "dinner":
            if t_min <= 30:
                score += 12.0
            elif t_min > 40:
                score -= 15.0
        elif meal_slot == "breakfast" and t_min <= 15:
            score += 8.0

        if rid in exclude_ids:
            score -= 45.0
        elif rid in recent_ids:
            score -= 20.0

        score += ((idx % 5) * 0.01)
        ranked.append((score, recipe))

    ranked.sort(key=lambda pair: -pair[0])
    return ranked[0][1] if ranked else None


async def _attach_plan_nutrition(
    db,
    user: Dict[str, Any],
    rows: List[Dict[str, Any]],
    profile: str,
    *,
    recipes_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
    targets: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """Прикрепить КБЖУ к слотам сохранённого меню и собрать дневную сводку."""
    mod = _hub()
    if is_student_mode(user):
        return [dict(r) for r in rows], None, {}

    user_id = int(user["id"])
    if targets is None:
        latest_w = await mod.repo.get_latest_weight(db, user_id)
        targets = mod.fitness_nutrition.calculate_daily_targets(user, latest_w)
    if targets.get("mindful_mode"):
        return [dict(r) for r in rows], targets, {}

    by_id: Dict[str, Dict[str, Any]]
    if recipes_by_id is not None:
        by_id = recipes_by_id
    elif any("est_kcal" not in r for r in rows):
        recipes = await mod.load_recipes_for_user(db, user_id)
        by_id = {str(r.get("id") or ""): r for r in recipes}
    else:
        by_id = {}

    enriched_rows: List[Dict[str, Any]] = []
    daily_totals: Dict[str, Dict[str, float]] = {}

    for raw_row in rows:
        row = dict(raw_row)
        title_str = str(row.get("title") or "").strip()
        if "est_kcal" not in row:
            booster_spec = None
            base_part = title_str
            if " + " in title_str:
                head_t, tail_t = title_str.rsplit(" + ", 1)
                matched_spec = _match_booster_spec(tail_t, meal_profile=profile)
                if matched_spec is not None:
                    booster_spec = matched_spec
                    base_part = head_t.strip()

            mult = 1.0
            if base_part.endswith(" (×2)"):
                mult = 2.0
            elif base_part.endswith(" (×1.5)"):
                mult = 1.5

            rid = str(row.get("recipe_id") or "")
            rec = by_id.get(rid)
            if rec is None:
                rec = {"title": base_part, "ingredients": list(row.get("ingredients") or [])}
            base_n = mod.fitness_nutrition.estimate_recipe_nutrition(rec)

            k_val = float(base_n.get("kcal") or 0) * mult
            p_val = float(base_n.get("protein_g") or 0) * mult
            f_val = float(base_n.get("fat_g") or 0) * mult
            c_val = float(base_n.get("carbs_g") or 0) * mult
            if booster_spec is not None:
                k_val += float(booster_spec[3])
                p_val += float(booster_spec[4])
                f_val += float(booster_spec[5])
                c_val += float(booster_spec[6])

            row["est_kcal"] = int(round(k_val))
            row["est_protein_g"] = round(p_val, 1)
            row["est_fat_g"] = round(f_val, 1)
            row["est_carbs_g"] = round(c_val, 1)
            row["portion_mult"] = mult

        pdate = str(row.get("plan_date") or "")
        bucket = daily_totals.setdefault(pdate, {"kcal": 0.0, "protein_g": 0.0, "fat_g": 0.0, "carbs_g": 0.0})
        bucket["kcal"] += float(row.get("est_kcal") or 0)
        bucket["protein_g"] += float(row.get("est_protein_g") or 0)
        bucket["fat_g"] += float(row.get("est_fat_g") or 0)
        bucket["carbs_g"] += float(row.get("est_carbs_g") or 0)
        enriched_rows.append(row)

    daily_summary: Dict[str, Dict[str, Any]] = {
        d_str: {
            "kcal": int(round(vals["kcal"])),
            "protein_g": int(round(vals["protein_g"])),
            "fat_g": int(round(vals["fat_g"])),
            "carbs_g": int(round(vals["carbs_g"])),
            "target_kcal": int(targets["kcal"]),
            "target_protein_g": int(targets["protein_g"]),
        }
        for d_str, vals in daily_totals.items()
    }
    return enriched_rows, targets, daily_summary


def _meal_plan_row_allowed_for_user(
    row: Dict[str, Any],
    *,
    viewer_user_id: int,
    viewer_profile: str,
    recipes_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
) -> bool:
    """Проверить, совместим ли слот меню (в т.ч. партнёра по дому) с профилем питания пользователя."""
    row_uid = int(row.get("user_id") or 0)
    if row_uid == int(viewer_user_id):
        return True
    eff_profile = viewer_profile if viewer_profile in {"omnivore", "vegetarian", "vegan"} else "omnivore"
    if eff_profile == "omnivore":
        return True

    if row.get("tags") and not recipe_allowed_for_profile(row, eff_profile):
        return False

    rid = str(row.get("recipe_id") or "").strip()
    rec = (recipes_by_id or {}).get(rid) if rid else None
    if rec is not None:
        if not recipe_allowed_for_profile(rec, eff_profile):
            return False
    else:
        owner_prof = str(row.get("owner_meal_profile") or "").strip().lower() or "omnivore"
        if owner_prof in {"omnivore", "vegetarian", "vegan"}:
            if not recipe_allowed_for_profile({"tags": [owner_prof]}, eff_profile):
                return False

    title = str(row.get("title") or "").strip()
    if title and not _pantry_item_allowed_for_adapt(title, eff_profile):
        return False
    for ing in row.get("ingredients") or []:
        if isinstance(ing, dict):
            iname = str(ing.get("name") or "").strip()
            if iname and not _pantry_item_allowed_for_adapt(iname, eff_profile):
                return False
    if rec is not None:
        for ing in rec.get("ingredients") or []:
            if isinstance(ing, dict):
                iname = str(ing.get("name") or "").strip()
                if iname and not _pantry_item_allowed_for_adapt(iname, eff_profile):
                    return False
    return True


async def filter_meal_plan_rows_for_user(
    db,
    user_id: int,
    rows: List[Dict[str, Any]],
    *,
    profile: Optional[str] = None,
    recipes_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Отфильтровать слоты партнёра по дому, несовместимые с meal_profile смотрящего пользователя."""
    mod = _hub()
    if not rows:
        return []
    uid = int(user_id)
    if all(int(r.get("user_id") or 0) == uid for r in rows):
        return list(rows)
    eff_profile = profile or await mod.get_user_meal_profile(db, uid)
    if eff_profile == "omnivore":
        return list(rows)
    if recipes_by_id is None:
        all_recs = await mod.load_recipes_for_user(db, uid)
        recipes_by_id = {str(r.get("id") or ""): r for r in all_recs}
    return [
        r for r in rows
        if _meal_plan_row_allowed_for_user(
            r,
            viewer_user_id=uid,
            viewer_profile=eff_profile,
            recipes_by_id=recipes_by_id,
        )
    ]


async def generate_meal_plan(
    db,
    user: Dict[str, Any],
    *,
    days: int = 3,
    start_date: Optional[str] = None,
    exclude_ids: Optional[Iterable[str]] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Сгенерировать и сохранить не повторяющееся меню на 3-4 дня с учётом диеты, холодильника и КБЖУ."""
    mod = _hub()
    now = now_utc or mod.utc_now()
    user_id = int(user["id"])
    tz = user.get("timezone") or "UTC"
    eff_days = max(1, min(7, int(days or 3)))
    local_today = mod.local_date_str(now, tz)
    base_date_str = start_date or local_today
    base_date = datetime.date.fromisoformat(base_date_str)
    end_date_str = (base_date + datetime.timedelta(days=eff_days - 1)).isoformat()

    await mod.repo.archive_stale_meal_plans(db, user_id, local_today)

    profile = await mod.get_user_meal_profile(db, user_id)
    pantry = rows_to_dicts(await mod.repo.list_active_fresh_pantry_items(db, user_id, local_today))
    all_recipes = await mod.load_recipes_for_user(db, user_id)
    recipes_by_id = {str(r.get("id") or ""): r for r in all_recipes}
    candidates = [r for r in all_recipes if recipe_allowed_for_profile(r, profile)]

    student = is_student_mode(user)
    targets: Optional[Dict[str, Any]] = None
    if not student:
        latest_w = await mod.repo.get_latest_weight(db, user_id)
        targets = mod.fitness_nutrition.calculate_daily_targets(user, latest_w)
    use_kbju = bool(targets and not targets.get("mindful_mode"))
    goal = str(user.get("weight_goal") or "loss").strip().lower()

    recent_since = (base_date - datetime.timedelta(days=4)).isoformat()
    recent_ids = set(await mod.repo.get_recent_meal_recipe_ids(db, user_id, recent_since))
    excl_set = {str(x) for x in (exclude_ids or []) if x}

    await mod.repo.clear_meal_plans_range(db, user_id, base_date_str, end_date_str)

    used_ids: Set[str] = set()
    planned_ingredients: Set[str] = set()
    saved_rows: List[Dict[str, Any]] = []
    virtual_pantry: List[Dict[str, Any]] = [dict(p) for p in pantry]
    exp_ids = _expiring_pantry_id_set(virtual_pantry, base_date)

    pantry_meta: List[Tuple[int, str, str]] = [
        (int(p.get("id") or 0), str(p.get("name") or ""), str(p.get("unit") or ""))
        for p in virtual_pantry
    ]
    pantry_to_recipes: Dict[int, Set[str]] = {}
    recipe_ing_specs: Dict[str, Tuple[int, Tuple[Tuple[float, str, Tuple[int, ...]], ...]]] = {}
    for r in candidates:
        rid_k = str(r.get("id") or "")
        base_servings = int(r.get("base_servings") or 1) or 1
        factor = 2.0 / base_servings
        total_non_staple = 0
        ing_specs: List[Tuple[float, str, Tuple[int, ...]]] = []
        for ing in r.get("ingredients") or []:
            if not isinstance(ing, dict):
                continue
            ing_name = str(ing.get("name") or "").strip()
            if not ing_name:
                continue
            unit = str(ing.get("unit") or "").strip()
            needed_qty = scale_qty(float(ing.get("qty") or 0), factor, unit)
            if needed_qty <= 0:
                needed_qty = 1.0
            if is_staple_ingredient(ing_name):
                continue
            total_non_staple += 1
            expects_ready_leg = recipe_expects_ready_legume(r, ing_name)
            need_base, kind_n = to_base(needed_qty, unit)
            matching_p_indices = tuple(
                p_idx
                for p_idx, (_pid, p_name, _p_unit) in enumerate(pantry_meta)
                if ingredients_match(ing_name, p_name)
                and not (expects_ready_leg and is_dry_legume_item(p_name))
            )
            for p_idx in matching_p_indices:
                pantry_to_recipes.setdefault(p_idx, set()).add(rid_k)
            ing_specs.append((need_base, kind_n, matching_p_indices))
        recipe_ing_specs[rid_k] = (total_non_staple, tuple(ing_specs))

    def _score_recipe_pantry(rid_k: str) -> Tuple[float, int, int]:
        total_non_staple, ing_specs = recipe_ing_specs[rid_k]
        matched_score = 0.0
        miss_cnt = 0
        exp_hits = 0
        for need_base, kind_n, matching_p_indices in ing_specs:
            matching_indices = [
                p_idx
                for p_idx in matching_p_indices
                if float(virtual_pantry[p_idx].get("amount") or 0) > 1e-6
            ]
            if not matching_indices:
                miss_cnt += 1
                continue
            first_id = pantry_meta[matching_indices[0]][0]
            total_have_base = 0.0
            compatible_found = False
            for p_idx in matching_indices:
                mp_amt = float(virtual_pantry[p_idx].get("amount") or 0)
                mp_unit = pantry_meta[p_idx][2]
                hb, kh = to_base(mp_amt, mp_unit)
                if kind_n == kh and kind_n != "other":
                    total_have_base += hb
                    compatible_found = True
            if compatible_found and total_have_base + 1e-6 < need_base:
                miss_cnt += 1
                if total_have_base >= need_base * 0.2:
                    matched_score += 0.5
                    if first_id in exp_ids:
                        exp_hits += 1
            else:
                matched_score += 1.0
                if first_id in exp_ids:
                    exp_hits += 1
        cov = (matched_score / total_non_staple) if total_non_staple > 0 else 1.0
        return cov, miss_cnt, exp_hits

    coverage_by_id: Dict[str, float] = {}
    missing_count_by_id: Dict[str, int] = {}
    expiring_hits_by_id: Dict[str, int] = {}
    for rid_k in recipe_ing_specs:
        cov_v, miss_v, exp_v = _score_recipe_pantry(rid_k)
        coverage_by_id[rid_k] = cov_v
        missing_count_by_id[rid_k] = miss_v
        expiring_hits_by_id[rid_k] = exp_v

    nutrition_by_id: Dict[str, Dict[str, Any]] = {
        str(r.get("id") or ""): mod.fitness_nutrition.estimate_recipe_nutrition(r)
        for r in candidates
    }

    for d_idx in range(eff_days):
        plan_date = (base_date + datetime.timedelta(days=d_idx)).isoformat()
        day_used_boosters: Set[str] = set()
        for meal_slot in ("breakfast", "lunch", "dinner"):
            share = _SLOT_MACRO_SHARES.get(meal_slot, 0.35)
            slot_kcal = float(targets["kcal"]) * share if use_kbju else 0.0
            slot_p = float(targets["protein_g"]) * share if use_kbju else 0.0
            slot_f = float(targets["fat_g"]) * share if use_kbju else 0.0

            picked = _pick_recipe_for_plan_slot(
                candidates,
                meal_slot=meal_slot,
                day_idx=d_idx,
                plan_date=plan_date,
                pantry=virtual_pantry,
                used_ids=used_ids,
                exclude_ids=excl_set,
                recent_ids=recent_ids,
                planned_ingredients=planned_ingredients,
                coverage_by_id=coverage_by_id,
                missing_count_by_id=missing_count_by_id,
                expiring_hits_by_id=expiring_hits_by_id,
                nutrition_by_id=nutrition_by_id if use_kbju else None,
                slot_target_kcal=slot_kcal,
                slot_target_protein=slot_p,
                slot_target_fat=slot_f,
                goal=goal,
            )
            if not picked:
                continue
            rid = str(picked.get("id") or "")
            used_ids.add(rid)
            for ing in picked.get("ingredients") or []:
                if isinstance(ing, dict) and ing.get("name") and not is_staple_ingredient(str(ing["name"])):
                    cleaned_ing = _clean_ing_text(str(ing["name"]))
                    if cleaned_ing:
                        planned_ingredients.add(cleaned_ing)

            enriched = _enrich_slot_for_targets(
                picked,
                meal_slot,
                base_nutrition=nutrition_by_id.get(rid) or mod.fitness_nutrition.estimate_recipe_nutrition(picked),
                pantry=virtual_pantry,
                targets=targets if use_kbju else None,
                meal_profile=profile,
                used_boosters=day_used_boosters,
            )
            slot_ings = list(enriched.get("ingredients") or picked.get("ingredients") or [])
            touched_pantry = _consume_virtual_pool(virtual_pantry, slot_ings)
            if touched_pantry:
                affected_rids: Set[str] = set()
                for p_idx in touched_pantry:
                    affected_rids.update(pantry_to_recipes.get(p_idx, ()))
                for aff_rid in affected_rids:
                    cov_v, miss_v, exp_v = _score_recipe_pantry(aff_rid)
                    coverage_by_id[aff_rid] = cov_v
                    missing_count_by_id[aff_rid] = miss_v
                    expiring_hits_by_id[aff_rid] = exp_v
            row = await mod.repo.upsert_meal_plan_slot(
                db,
                user_id,
                plan_date,
                meal_slot,
                title=enriched["title"],
                recipe_id=rid,
                time_minutes=int(picked.get("time_minutes") or 20),
                ingredients=slot_ings,
                status="planned",
            )
            if row:
                row_dict = dict(row)
                if use_kbju:
                    row_dict["est_kcal"] = enriched["est_kcal"]
                    row_dict["est_protein_g"] = enriched["est_protein_g"]
                    row_dict["est_fat_g"] = enriched["est_fat_g"]
                    row_dict["est_carbs_g"] = enriched["est_carbs_g"]
                    row_dict["portion_mult"] = enriched["portion_mult"]
                saved_rows.append(row_dict)

    enriched_rows, final_targets, daily_summary = await _attach_plan_nutrition(
        db,
        user,
        saved_rows,
        profile,
        recipes_by_id=recipes_by_id,
        targets=targets,
    )
    missing = await mod.compute_meal_plan_missing_shopping(
        db,
        user,
        enriched_rows,
        pantry_items=pantry,
        recipes_by_id=recipes_by_id,
    )
    export_data = build_shopping_export(missing)
    return {
        "start_date": base_date_str,
        "end_date": end_date_str,
        "days": eff_days,
        "meal_profile": profile,
        "nutrition_targets": final_targets,
        "daily_summary": daily_summary,
        "items": enriched_rows,
        "missing_shopping": missing,
        "missing_shopping_grouped": export_data["groups"],
        "shopping_export_text": export_data["plain_text"],
    }


async def swap_meal_plan_slot(
    db,
    user: Dict[str, Any],
    plan_id: int,
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Подобрать и сохранить альтернативное блюдо для конкретного слота меню."""
    mod = _hub()
    now = now_utc or mod.utc_now()
    uid = int(user["id"])
    slot = await mod.repo.get_meal_plan_by_id(db, uid, int(plan_id))
    if not slot:
        return {"ok": False, "error": "not_found"}

    profile = await mod.get_user_meal_profile(db, uid)
    all_recipes = [r for r in await mod.load_recipes_for_user(db, uid) if recipe_allowed_for_profile(r, profile)]
    cur_rid = str(slot.get("recipe_id") or "")
    alternatives = [r for r in all_recipes if str(r.get("id") or "") != cur_rid]
    if not alternatives:
        return {"ok": False, "error": "no_alternatives", "slot": slot}

    plan_date = str(slot.get("plan_date") or mod.local_date_str(now, user.get("timezone") or "UTC"))
    meal_slot = str(slot.get("meal_slot") or "lunch")
    base_d = datetime.date.fromisoformat(plan_date)
    win_rows = await mod.repo.list_meal_plans_range(
        db,
        uid,
        (base_d - datetime.timedelta(days=2)).isoformat(),
        (base_d + datetime.timedelta(days=3)).isoformat(),
    )
    used_ids = {str(r.get("recipe_id") or "") for r in win_rows if r.get("recipe_id")}
    if cur_rid:
        used_ids.add(cur_rid)

    local_today = mod.local_date_str(now, user.get("timezone") or "UTC")
    pantry = rows_to_dicts(await mod.repo.list_active_fresh_pantry_items(db, uid, local_today))
    exp_ids = _expiring_pantry_id_set(pantry, base_d)
    cov_m: Dict[str, float] = {}
    miss_m: Dict[str, int] = {}
    exp_m: Dict[str, int] = {}
    for r in alternatives:
        rk = str(r.get("id") or "")
        m_res = match_recipe_to_pantry(r, pantry, servings=2, local_today=local_today)
        cov_m[rk] = float(m_res["coverage"])
        miss_m[rk] = len(m_res["missing"])
        exp_m[rk] = sum(1 for h in m_res["have"] if int(h.get("pantry_id") or 0) in exp_ids)

    picked = _pick_recipe_for_plan_slot(
        alternatives,
        meal_slot=meal_slot,
        day_idx=0,
        plan_date=plan_date,
        pantry=pantry,
        used_ids=used_ids,
        exclude_ids=({cur_rid} if cur_rid else set()),
        recent_ids=set(),
        planned_ingredients=(),
        coverage_by_id=cov_m,
        missing_count_by_id=miss_m,
        expiring_hits_by_id=exp_m,
    )
    if not picked:
        return {"ok": False, "error": "no_alternatives", "slot": slot}

    slot_owner_id = int(slot.get("user_id") or uid)
    new_rid = str(picked.get("id") or "")
    new_row = await mod.repo.upsert_meal_plan_slot(
        db,
        slot_owner_id,
        plan_date,
        meal_slot,
        title=str(picked.get("title") or "Блюдо"),
        recipe_id=new_rid,
        time_minutes=int(picked.get("time_minutes") or 20),
        ingredients=list(picked.get("ingredients") or []),
        status="planned",
    )
    return {"ok": True, "old_title": str(slot.get("title") or ""), "new_slot": new_row}


async def get_meal_plan_view(
    db,
    user: Dict[str, Any],
    *,
    days: int = 3,
    start_date: Optional[str] = None,
    auto_generate: bool = True,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Получить текущее меню на 3-4 дня (при пустоте — сгенерировать автоматически)."""
    mod = _hub()
    now = now_utc or mod.utc_now()
    user_id = int(user["id"])
    tz = user.get("timezone") or "UTC"
    eff_days = max(1, min(7, int(days or 3)))
    local_today = mod.local_date_str(now, tz)
    base_date_str = start_date or local_today
    base_date = datetime.date.fromisoformat(base_date_str)
    end_date_str = (base_date + datetime.timedelta(days=eff_days - 1)).isoformat()

    await mod.repo.archive_stale_meal_plans(db, user_id, local_today)

    profile = await mod.get_user_meal_profile(db, user_id)
    rows = await mod.repo.list_meal_plans_range(db, user_id, base_date_str, end_date_str)
    recipes_all = await mod.load_recipes_for_user(db, user_id) if rows else []
    recipes_by_id = {str(r.get("id") or ""): r for r in recipes_all}
    if rows:
        rows = await filter_meal_plan_rows_for_user(
            db, user_id, rows, profile=profile, recipes_by_id=recipes_by_id
        )
    if not rows and auto_generate:
        return await mod.generate_meal_plan(
            db, user, days=eff_days, start_date=base_date_str, now_utc=now
        )

    pantry = rows_to_dicts(await mod.repo.list_active_fresh_pantry_items(db, user_id, local_today))
    if not recipes_all:
        recipes_all = await mod.load_recipes_for_user(db, user_id)
        recipes_by_id = {str(r.get("id") or ""): r for r in recipes_all}
    enriched_rows, final_targets, daily_summary = await _attach_plan_nutrition(
        db,
        user,
        [dict(r) for r in rows],
        profile,
        recipes_by_id=recipes_by_id,
    )

    distinct_dates = {str(r.get("plan_date") or "") for r in enriched_rows if r.get("plan_date")}
    is_incomplete = len(distinct_dates) < eff_days
    today_uncooked = [
        r for r in enriched_rows
        if str(r.get("plan_date") or "") == base_date_str and r.get("status") != "cooked"
    ]
    all_today_old = False
    if today_uncooked:
        old_flags: List[bool] = []
        for r in today_uncooked:
            c_raw = str(r.get("created_at") or "").strip().replace("Z", "")
            try:
                c_dt = datetime.datetime.fromisoformat(c_raw)
                old_flags.append((now - c_dt) > datetime.timedelta(hours=48))
            except Exception:
                old_flags.append(False)
        all_today_old = bool(old_flags) and all(old_flags)

    for r in enriched_rows:
        if r.get("status") != "cooked":
            rec = recipes_by_id.get(str(r.get("recipe_id") or ""))
            if rec:
                r["missing_count"] = len(
                    match_recipe_to_pantry(rec, pantry, servings=1, local_today=local_today)["missing"]
                )
                r["prep_warning"] = detect_recipe_prep_warning(rec)
            else:
                r["missing_count"] = 0
                r["prep_warning"] = None

    missing = await mod.compute_meal_plan_missing_shopping(
        db,
        user,
        enriched_rows,
        pantry_items=pantry,
        recipes_by_id=recipes_by_id,
    )
    export_data = build_shopping_export(missing)
    return {
        "start_date": base_date_str,
        "end_date": end_date_str,
        "days": eff_days,
        "meal_profile": profile,
        "nutrition_targets": final_targets,
        "daily_summary": daily_summary,
        "items": enriched_rows,
        "is_stale": bool(is_incomplete or all_today_old),
        "missing_shopping": missing,
        "missing_shopping_grouped": export_data["groups"],
        "shopping_export_text": export_data["plain_text"],
    }
