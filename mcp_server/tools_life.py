"""Life OS MCP tools for HiDL (meal plan, cart, recipes, fitness/nutrition, household, day agent, culture, wardrobe, life vault)."""

from __future__ import annotations

from typing import Any

import aiosqlite

from config import MCPSettings
from mcp_server.tools_common import ToolError, _hub, _now_utc_naive, _validate_iso_date
from utils.profile import is_student_mode
from utils.rows import rows_to_dicts
from utils.time import format_time_local, local_date_str, parse_hhmm


async def _tool_get_meal_plan(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    now_utc = _now_utc_naive()
    tz = user.get("timezone") or "UTC"
    start_date = _validate_iso_date(args.get("date")) or local_date_str(now_utc, tz)
    days = max(1, min(7, int(args.get("days") or 3)))
    return await _hub().kitchen_ai.get_meal_plan_view(
        db, user, days=days, start_date=start_date, auto_generate=False, now_utc=now_utc
    )


async def _tool_set_meal_plan(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    hub = _hub()
    repo = hub.repo
    kitchen_ai = hub.kitchen_ai
    now_utc = _now_utc_naive()
    tz = user.get("timezone") or "UTC"
    mode = str(args.get("mode") or "generate").strip().lower()
    add_missing = bool(args.get("add_missing_to_shopping", False))

    if mode == "generate":
        days = 4 if int(args.get("days") or 3) == 4 else 3
        start_date = _validate_iso_date(args.get("start_date") or args.get("date")) or local_date_str(now_utc, tz)
        plan_data = await kitchen_ai.generate_meal_plan(
            db, user, days=days, start_date=start_date, now_utc=now_utc
        )
        out: dict[str, Any] = {"ok": True, "mode": "generate", **plan_data}
        if add_missing and plan_data.get("missing_shopping"):
            shop_res = await kitchen_ai.add_missing_ingredients_to_shopping(
                db, int(user["id"]), plan_data["missing_shopping"], scope="household"
            )
            out["added_to_shopping"] = shop_res["added"]
        return out

    if mode == "set_slot":
        target_date = _validate_iso_date(args.get("date") or args.get("start_date")) or local_date_str(now_utc, tz)
        meal_slot = str(args.get("meal_slot") or "").strip().lower()
        if meal_slot not in {"breakfast", "lunch", "dinner"}:
            raise ToolError("meal_slot должен быть 'breakfast', 'lunch' или 'dinner'.")
        title = str(args.get("title") or "").strip()
        recipe_id = str(args.get("recipe_id") or "").strip()
        rec = await kitchen_ai.get_recipe_for_user(db, int(user["id"]), recipe_id) if recipe_id else None
        if not title and rec:
            title = str(rec.get("title") or "")
        if not title:
            raise ToolError("Параметр title (или валидный recipe_id) обязателен.")
        t_min = int(args.get("time_minutes") or (rec.get("time_minutes") if rec else 20) or 20)
        raw_ings = args.get("ingredients")
        if isinstance(raw_ings, list):
            ingredients = [i for i in raw_ings if isinstance(i, dict) and i.get("name")]
        elif rec:
            ingredients = list(rec.get("ingredients") or [])
        else:
            ingredients = []
        row = await repo.upsert_meal_plan_slot(
            db,
            int(user["id"]),
            target_date,
            meal_slot,
            title=title,
            recipe_id=recipe_id,
            time_minutes=t_min,
            ingredients=ingredients,
            status="planned",
        )
        today = local_date_str(now_utc, tz)
        missing = await kitchen_ai.compute_meal_plan_missing_shopping(
            db, user, [row], local_today=today
        )
        out = {"ok": True, "mode": "set_slot", "slot": row, "missing_shopping": missing}
        if add_missing and missing:
            shop_res = await kitchen_ai.add_missing_ingredients_to_shopping(
                db, int(user["id"]), missing, scope="household"
            )
            out["added_to_shopping"] = shop_res["added"]
        return out

    raise ToolError("mode должен быть 'generate' или 'set_slot'.")


async def _tool_import_cart(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    kitchen_ai = _hub().kitchen_ai
    raw_items = args.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise ToolError("Параметр items (непустой список продуктов) обязателен.")
    cleaned_items: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict) or not str(item.get("name") or "").strip():
            continue
        copy = dict(item)
        if copy.get("expires_at"):
            copy["expires_at"] = _validate_iso_date(copy["expires_at"])
        cleaned_items.append(copy)
    if not cleaned_items:
        raise ToolError("Не найдено ни одного валидного продукта с полем name.")

    now_utc = _now_utc_naive()
    total_amount = args.get("total_amount")
    expense_category = str(args.get("expense_category") or "продукты").strip() or "продукты"
    sync_shopping = bool(args.get("sync_shopping", True))
    store = str(args.get("store") or "").strip()

    res = await kitchen_ai.import_cart_items(
        db,
        user,
        cleaned_items,
        total_amount=total_amount,
        expense_category=expense_category,
        sync_shopping=sync_shopping,
        now_utc=now_utc,
    )
    sug = await kitchen_ai.suggest_meals_now(db, user, limit=3, now_utc=now_utc)
    quick_suggestions = [
        {
            "id": str(s["recipe"].get("id") or ""),
            "title": str(s["recipe"].get("title") or ""),
            "time_minutes": int(s["recipe"].get("time_minutes") or 0),
            "coverage": round(float(s.get("coverage") or 0.0), 2),
            "missing_count": len(s.get("missing") or []),
        }
        for s in (sug.get("suggestions") or [])
    ]
    return {
        "ok": True,
        "store": store,
        **res,
        "quick_suggestions": quick_suggestions,
    }


async def _tool_add_recipe(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    title = str(args.get("title") or "").strip()
    if not title:
        raise ToolError("Параметр title обязателен.")
    raw_ings = args.get("ingredients")
    if not isinstance(raw_ings, list) or not raw_ings:
        raise ToolError("Параметр ingredients (непустой список) обязателен.")
    norm_ings = [
        {
            "name": str(i.get("name") or "").strip(),
            "qty": float(i.get("qty") if i.get("qty") is not None else (i.get("amount") or 1.0)),
            "unit": str(i.get("unit") or "шт").strip() or "шт",
        }
        for i in raw_ings
        if isinstance(i, dict) and str(i.get("name") or "").strip()
    ]
    if not norm_ings:
        raise ToolError("Каждый ингредиент должен содержать непустое поле name.")
    raw_steps = args.get("steps")
    if not isinstance(raw_steps, list) or not [str(s).strip() for s in raw_steps if str(s).strip()]:
        raise ToolError("Параметр steps (непустой список шагов) обязателен.")
    norm_steps = [str(s).strip() for s in raw_steps if str(s).strip()]

    tags = [str(t).strip() for t in (args.get("tags") or []) if str(t).strip()]
    saved = await _hub().repo.upsert_user_recipe(
        db,
        int(user["id"]),
        recipe_key=str(args.get("recipe_id") or "").strip() or None,
        title=title,
        desc=str(args.get("desc") or "").strip(),
        tags=tags,
        base_servings=max(1, int(args.get("base_servings") or 2)),
        time_minutes=max(1, int(args.get("time_minutes") or 20)),
        ingredients=norm_ings,
        steps=norm_steps,
        source="mcp",
        source_label=str(args.get("source_label") or "").strip(),
    )
    return {
        "ok": True,
        "recipe_id": saved.get("id"),
        "title": saved.get("title"),
        "recipe": saved,
    }


async def _tool_get_fitness_nutrition(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    _ = (settings, args)
    hub = _hub()
    repo = hub.repo
    fitness_nutrition = hub.fitness_nutrition
    now_utc = _now_utc_naive()
    user_id = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    local_date = local_date_str(now_utc, tz)
    advice = await fitness_nutrition.get_daily_nutrition_advice(db, user, now_utc=now_utc)
    trend = await repo.body_metrics_trend(db, user_id, days=30)
    workouts_week = await repo.workout_stats_week(db, user_id, local_date)
    equipment = repo.get_user_equipment(user)
    coach_mode = str(user.get("coach_mode") or "balanced").strip().lower()
    coach_emoji, coach_label, _ = fitness_nutrition.COACH_MODES.get(
        coach_mode, fitness_nutrition.COACH_MODES["balanced"]
    )
    remembered_products_count = await repo.count_user_food_products(db, user_id)
    return {
        "local_date": advice["local_date"],
        "body_profile": {
            "height_cm": user.get("height_cm"),
            "age_years": user.get("age_years"),
            "sex": user.get("sex") or user.get("gender") or "",
            "activity_level": user.get("activity_level") or "light",
            "weight_goal": user.get("weight_goal") or "loss",
            "goal_label": advice["targets"]["goal_label"],
            "weight_target": user.get("weight_target"),
            "coach_mode": coach_mode,
            "coach_label": f"{coach_emoji} {coach_label}",
            "nutrition_checkin_enabled": bool(int(user.get("nutrition_checkin_enabled", 1))),
        },
        "remembered_products_count": remembered_products_count,
        "equipment": equipment,
        "latest_scale": trend.get("latest"),
        "body_trend_30d": {
            "count": trend.get("count"),
            "weight_delta": trend.get("weight_delta"),
            "fat_delta": trend.get("fat_delta"),
            "muscle_delta": trend.get("muscle_delta"),
            "water_delta": trend.get("water_delta"),
            "feedback": fitness_nutrition.format_body_trend_feedback(
                trend, str(user.get("weight_goal") or "loss")
            ),
        },
        "daily_nutrition": {
            "targets": advice["targets"],
            "eaten": advice["eaten"],
            "remaining": advice["remaining"],
            "over": advice["over"],
            "eat_more": advice["eat_more"],
            "go_easy_on": advice["go_easy_on"],
            "meals": advice["meals"],
        },
        "workouts_week": workouts_week,
    }


async def _tool_log_meal(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    _ = settings
    hub = _hub()
    repo = hub.repo
    fitness_nutrition = hub.fitness_nutrition
    now_utc = _now_utc_naive()
    tz = str(user.get("timezone") or "UTC")
    target_date = _validate_iso_date(args.get("date")) or local_date_str(now_utc, tz)
    raw_text = str(args.get("text") or "").strip()
    title = str(args.get("title") or "").strip()
    slot_raw = str(args.get("meal_slot") or "").strip().lower()
    servings = max(0.1, float(args.get("servings") or 1.0))

    kcal_raw = args.get("kcal")
    if kcal_raw is not None:
        try:
            kcal_val = float(kcal_raw)
        except (TypeError, ValueError):
            kcal_val = 0.0
        if kcal_val <= 0:
            raise ToolError("Параметр kcal должен быть положительным числом.")
        if not title:
            title = raw_text or "Приём пищи"
        protein_g = float(args.get("protein_g") or 0.0)
        fat_g = float(args.get("fat_g") or 0.0)
        carbs_g = float(args.get("carbs_g") or 0.0)
        meal_slot = slot_raw if slot_raw in {"breakfast", "lunch", "dinner", "snack"} else "snack"
    else:
        query_text = raw_text or title
        if not query_text:
            raise ToolError("Передай title или text описания еды (либо явные kcal/protein_g/fat_g/carbs_g).")
        parsed = await fitness_nutrition.parse_meal_input(raw_text=query_text)
        if not parsed.get("ok"):
            raise ToolError("Не удалось оценить КБЖУ по описанию — передай явно kcal, protein_g, fat_g, carbs_g.")
        title = title or str(parsed["title"])
        kcal_val = float(parsed["kcal"])
        protein_g = float(parsed["protein_g"])
        fat_g = float(parsed["fat_g"])
        carbs_g = float(parsed["carbs_g"])
        meal_slot = slot_raw if slot_raw in {"breakfast", "lunch", "dinner", "snack"} else str(parsed.get("meal_slot") or "snack")

    log_id = await repo.add_meal_log(
        db,
        int(user["id"]),
        target_date,
        title,
        meal_slot=meal_slot,
        servings=servings,
        kcal=round(kcal_val * servings, 1),
        protein_g=round(protein_g * servings, 1),
        fat_g=round(fat_g * servings, 1),
        carbs_g=round(carbs_g * servings, 1),
        source="mcp",
    )
    advice = await fitness_nutrition.get_daily_nutrition_advice(db, user, now_utc=now_utc)
    return {
        "ok": True,
        "log_id": log_id,
        "local_date": target_date,
        "logged": {
            "title": title,
            "meal_slot": meal_slot,
            "servings": servings,
            "kcal": round(kcal_val * servings, 1),
            "protein_g": round(protein_g * servings, 1),
            "fat_g": round(fat_g * servings, 1),
            "carbs_g": round(carbs_g * servings, 1),
        },
        "daily_nutrition": {
            "targets": advice["targets"],
            "eaten": advice["eaten"],
            "remaining": advice["remaining"],
            "eat_more": advice["eat_more"],
            "go_easy_on": advice["go_easy_on"],
        },
    }


def _recipe_matches_category_mcp(recipe: dict[str, Any], category: str) -> bool:
    cat = (category or "all").strip().lower()
    if cat in {"", "all"}:
        return True
    if cat == "mine":
        return bool(recipe.get("is_user_recipe"))
    tags = {str(t).strip().lower() for t in (recipe.get("tags") or [])}
    if cat == "fast":
        return "fast" in tags or int(recipe.get("time_minutes") or 999) <= 15
    if cat == "snack":
        return "snack" in tags or "breakfast" in tags
    return cat in tags


async def _tool_get_household(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    _ = (settings, args)
    hub = _hub()
    repo = hub.repo
    now_utc = _now_utc_naive()
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    local_today = local_date_str(now_utc, tz)
    ym = local_today[:7]

    hid = await repo.get_or_create_household(db, uid)
    house = await repo.get_household(db, hid) or {}
    members = await repo.list_household_members(db, hid)
    meal_profile = await hub.kitchen_ai.get_user_meal_profile(db, uid)

    open_requests = await repo.list_household_requests(
        db, hid, kind="request", statuses=("open", "accepted", "snoozed"), limit=15
    )
    active_poll = await repo.get_latest_open_dinner_poll(db, hid, local_today)
    due_tasks = await repo.list_regular_tasks(db, uid, due_only=True, local_date=local_today)
    supplies = rows_to_dicts(await repo.list_supplies(db, uid))
    low_supplies = [
        {"id": int(s["id"]), "name": s.get("name") or "", "category": s.get("category") or "", "status": s.get("status") or "low"}
        for s in supplies
        if (s.get("status") or "full") in {"low", "empty"}
    ]
    monthly_exp = await repo.household_monthly_expenses_summary(db, hid, year_month=ym)

    return {
        "local_date": local_today,
        "acting_user": {
            "id": uid,
            "name": user.get("name") or "",
            "timezone": tz,
            "meal_profile": meal_profile,
        },
        "household": {
            "id": hid,
            "name": house.get("name") or "Наш дом",
            "settings": house.get("settings") or {},
            "members": [
                {
                    "id": int(m["id"]),
                    "name": m.get("name") or f"Участник {m['id']}",
                    "is_self": int(m["id"]) == uid,
                }
                for m in members
            ],
        },
        "open_requests": [
            {
                "id": int(r["id"]),
                "from_name": r.get("from_name") or "",
                "text": r.get("text") or "",
                "status": r.get("status") or "open",
                "response_note": r.get("response_note") or "",
                "created_at": r.get("created_at") or "",
            }
            for r in open_requests
        ],
        "active_dinner_poll": active_poll,
        "due_home_tasks": [
            {
                "id": int(t["id"]),
                "title": t.get("title") or "",
                "zone": t.get("zone") or "",
                "next_due_date": t.get("next_due_date") or "",
                "last_done_by_name": t.get("last_done_by_name") or "",
            }
            for t in due_tasks[:15]
        ],
        "low_supplies": low_supplies,
        "monthly_household_expenses": monthly_exp,
    }


async def _tool_list_recipes(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    _ = settings
    hub = _hub()
    repo = hub.repo
    kitchen_ai = hub.kitchen_ai
    fitness_nutrition = hub.fitness_nutrition
    now_utc = _now_utc_naive()
    uid = int(user["id"])
    query = str(args.get("query") or "").strip().casefold().replace("ё", "е")
    category = str(args.get("category") or "all").strip().lower() or "all"
    almost_only = bool(args.get("almost_ready_only", False))
    include_steps = bool(args.get("include_steps", False))
    eff_limit = max(1, min(50, int(args.get("limit") or 15)))
    profile = await kitchen_ai.get_user_meal_profile(db, uid)

    def _matches_query(rec: dict[str, Any]) -> bool:
        if not query:
            return True
        hay = " ".join(
            [str(rec.get("title") or ""), str(rec.get("desc") or "")]
            + [str(i.get("name") or "") for i in (rec.get("ingredients") or []) if isinstance(i, dict)]
        ).casefold().replace("ё", "е")
        return query in hay

    out_items: list[dict[str, Any]] = []
    if almost_only:
        res = await kitchen_ai.suggest_almost_ready_recipes(
            db, user, max_missing=2, limit=120, now_utc=now_utc
        )
        for item in res.get("suggestions") or []:
            rec = item["recipe"]
            if not _recipe_matches_category_mcp(rec, category) or not _matches_query(rec):
                continue
            entry = {
                "id": str(rec.get("id") or ""),
                "title": str(rec.get("title") or ""),
                "desc": str(rec.get("desc") or ""),
                "time_minutes": int(rec.get("time_minutes") or 0),
                "base_servings": int(rec.get("base_servings") or 2),
                "tags": list(rec.get("tags") or []),
                "is_user_recipe": bool(rec.get("is_user_recipe")),
                "coverage": round(float(item.get("coverage") or 0.0), 2),
                "missing_count": len(item.get("missing") or []),
                "missing": list(item.get("missing") or []),
                "uses_expiring": list(item.get("uses_expiring") or []),
                "nutrition": item.get("nutrition") or {},
                "ingredients": list(rec.get("ingredients") or []),
            }
            if include_steps:
                entry["steps"] = list(rec.get("steps") or [])
            out_items.append(entry)
        total_matched = len(out_items)
        out_items = out_items[:eff_limit]
    else:
        today = local_date_str(now_utc, user.get("timezone") or "UTC")
        pantry = rows_to_dicts(await repo.list_active_fresh_pantry_items(db, uid, today))
        all_recs = await kitchen_ai.load_recipes_for_user(db, uid)
        scored: list[dict[str, Any]] = []
        for rec in all_recs:
            if not kitchen_ai.recipe_allowed_for_profile(rec, profile):
                continue
            if not _recipe_matches_category_mcp(rec, category) or not _matches_query(rec):
                continue
            match = kitchen_ai.match_recipe_to_pantry(rec, pantry, servings=2, local_today=today)
            nutr = fitness_nutrition.estimate_recipe_nutrition(rec)
            entry = {
                "id": str(rec.get("id") or ""),
                "title": str(rec.get("title") or ""),
                "desc": str(rec.get("desc") or ""),
                "time_minutes": int(rec.get("time_minutes") or 0),
                "base_servings": int(rec.get("base_servings") or 2),
                "tags": list(rec.get("tags") or []),
                "is_user_recipe": bool(rec.get("is_user_recipe")),
                "coverage": round(float(match.get("coverage") or 0.0), 2),
                "missing_count": len(match.get("missing") or []),
                "missing": list(match.get("missing") or []),
                "nutrition": nutr,
                "ingredients": list(rec.get("ingredients") or []),
            }
            if include_steps:
                entry["steps"] = list(rec.get("steps") or [])
            scored.append(entry)
        scored.sort(key=lambda r: (-float(r["coverage"]), int(r["missing_count"]), int(r["time_minutes"] or 999)))
        total_matched = len(scored)
        out_items = scored[:eff_limit]

    return {
        "meal_profile": profile,
        "category": category,
        "almost_ready_only": almost_only,
        "total_matched": total_matched,
        "recipes": out_items,
    }


async def _tool_get_day_agent(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    day_agent_service = _hub().day_agent_service
    now_utc = _now_utc_naive()
    tz = str(user.get("timezone") or "UTC")
    local_d = _validate_iso_date(args.get("date")) or local_date_str(now_utc, tz)
    include_pb = bool(args.get("include_playbook", True))
    plan = await day_agent_service.build_day_schedule(db, user, local_date=local_d, now_utc=now_utc)
    blocks = list(plan.get("blocks") or [])
    now_hhmm = format_time_local(now_utc, tz)
    active_blk, next_blk, mins_left = day_agent_service.get_current_and_next_block(blocks, now_hhmm)
    active_playbook = None
    if include_pb and active_blk:
        active_playbook = await day_agent_service.get_or_build_playbook(db, user, active_blk)
    return {
        "ok": True,
        "plan_date": local_d,
        "now_local": now_hhmm,
        "profile": plan.get("profile") or {},
        "active_block": active_blk,
        "next_block": next_blk,
        "mins_left": mins_left,
        "active_playbook": active_playbook,
        "blocks": blocks,
    }


async def _tool_manage_day_agent(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    hub = _hub()
    repo = hub.repo
    day_agent_service = hub.day_agent_service
    now_utc = _now_utc_naive()
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    local_d = _validate_iso_date(args.get("date")) or local_date_str(now_utc, tz)
    action = str(args.get("action") or "").strip().lower()
    if action == "rebuild":
        plan = await day_agent_service.build_day_schedule(
            db, user, local_date=local_d, now_utc=now_utc, force_rebuild=True
        )
        return {"ok": True, "action": "rebuild", "plan_date": local_d, "blocks": plan.get("blocks") or []}

    if action == "add_block":
        title = str(args.get("title") or "").strip()
        start_time = str(args.get("start_time") or "").strip()
        end_time = str(args.get("end_time") or "").strip()
        if not title or not parse_hhmm(start_time) or not parse_hhmm(end_time):
            raise ToolError("Для add_block нужны title, start_time и end_time в формате HH:MM.")
        s_m = day_agent_service.hhmm_to_minutes(start_time)
        e_m = day_agent_service.hhmm_to_minutes(end_time)
        if e_m <= s_m:
            raise ToolError("end_time должен быть позже start_time.")
        bkind = str(args.get("block_kind") or "task").strip().lower()
        blk = await repo.create_agent_block(
            db,
            uid,
            local_d,
            start_time=f"{s_m // 60:02d}:{s_m % 60:02d}",
            end_time=f"{e_m // 60:02d}:{e_m % 60:02d}",
            duration_min=e_m - s_m,
            block_kind=bkind,
            title=title[:120],
            source_type="mcp",
        )
        return {"ok": True, "action": "add_block", "block": blk}

    block_id = args.get("block_id")
    try:
        bid = int(block_id) if block_id is not None else 0
    except (TypeError, ValueError):
        bid = 0
    if bid <= 0:
        raise ToolError("Укажи корректный block_id.")

    if action == "complete":
        res = await day_agent_service.complete_agent_block(db, user, bid, now_utc=now_utc)
        if not res:
            raise ToolError("Блок не найден.")
        return {"ok": True, "action": "complete", **res}
    if action == "shift":
        delta = int(args.get("delta_minutes") or 15)
        blk = await day_agent_service.shift_agent_block(db, uid, bid, delta_min=delta)
        if not blk:
            raise ToolError("Блок не найден.")
        return {"ok": True, "action": "shift", "block": blk}
    if action == "skip":
        blk = await repo.set_agent_block_status(db, uid, bid, "skipped")
        if not blk:
            raise ToolError("Блок не найден.")
        return {"ok": True, "action": "skip", "block": blk}
    raise ToolError("Неизвестный action: используй rebuild, complete, shift, add_block или skip.")


async def _tool_suggest_culture(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    now_utc = _now_utc_naive()
    req = str(args.get("user_request") or "").strip()
    use_web = bool(args.get("use_web", True))
    res = await _hub().day_agent_service.suggest_cultural_events(
        db, user, now_utc=now_utc, user_request=req, use_web=use_web
    )
    return {"ok": True, **res}


async def _tool_get_wardrobe(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    hub = _hub()
    repo = hub.repo
    wardrobe_service = hub.wardrobe_service
    uid = int(user["id"])
    action = str(args.get("action") or "list").strip().lower()
    if action == "outfit":
        occasion = str(args.get("occasion") or "").strip()
        temp_raw = args.get("temp_c")
        temp_c = int(temp_raw) if isinstance(temp_raw, (int, float)) else None
        out = await wardrobe_service.suggest_daily_outfit(db, user, occasion=occasion, temp_c=temp_c)
        return {"ok": True, "action": "outfit", **out}
    if action == "pack":
        trip = str(args.get("query") or f"поездка {int(args.get('days') or 3)} дней").strip()
        pack = await wardrobe_service.build_packing_list(db, user, trip)
        return {"ok": True, "action": "pack", **pack}
    cat = str(args.get("category") or "").strip() or None
    items = await repo.list_wardrobe_items(db, uid, category=cat, limit=100)
    return {"ok": True, "action": "list", "count": len(items), "items": items}


async def _tool_get_life_vault(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    repo = _hub().repo
    uid = int(user["id"])
    kind = str(args.get("kind") or "").strip() or None
    query = str(args.get("query") or "").strip()
    if query:
        items = await repo.search_life_vault_items(db, uid, query, kind=kind, limit=30)
    else:
        items = await repo.list_life_vault_items(
            db, uid, kind=kind, status="active", include_household=True, limit=50
        )
    return {"ok": True, "count": len(items), "items": items}


async def _tool_add_life_vault_item(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    hub = _hub()
    repo = hub.repo
    uid = int(user["id"])
    title = str(args.get("title") or "").strip()
    if not title:
        raise ToolError("Укажи title для записи Памяти жизни.")
    kind = str(args.get("kind") or "").strip().lower()
    if not kind:
        kind = hub.life_vault_service.infer_vault_kind_offline(title, default="place")
    student = is_student_mode(user)
    if student and kind in {"couple_wish", "warranty_sub"}:
        kind = "place"
    note = str(args.get("note") or args.get("details") or "").strip()
    loc = str(args.get("location_hint") or args.get("subject") or "").strip()
    ev_date = _validate_iso_date(args.get("event_date")) or ""
    scope = str(args.get("scope") or "").strip() or None
    if kind == "health_doc":
        scope = "personal"
    created = await repo.create_life_vault_item(
        db,
        uid,
        kind=kind,
        title=title,
        scope=scope,
        subject=loc,
        details=note,
        event_date=ev_date,
    )
    return {"ok": True, "item": created}
