from __future__ import annotations

import secrets
from typing import Any, Dict, List, Optional

from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from handlers.kitchen_common import (
    CookingState,
    _build_portion_edit_row,
    _build_tail_cleanup_rows,
    _from_base,
    _get_adapted_recipe,
    _get_cook_log_base,
    _get_shared_cooked_meal,
    _h,
    _hub,
    _safe_int,
    _scale_qty,
    _store_cook_log_base,
    _store_shared_cooked_meal,
    _to_base,
    kitchen_main_keyboard,
)
from utils.pantry import format_quantity
from utils.profile import is_student_mode
from utils.rows import rows_to_dicts
from utils.sender import safe_edit
from utils.time import local_date_str
from utils.user import ensure_user


async def _notify_partners_after_cook(
    callback: types.CallbackQuery,
    db,
    user: dict,
    recipe: Dict[str, Any],
    per_serv: Dict[str, Any],
    servings: int,
) -> None:
    actor_name = _h(user.get("name") or "Партнёр")
    title = str(recipe.get("title") or "Блюдо")
    bot = getattr(callback, "bot", None)
    if servings >= 2:
        share_id = secrets.token_hex(4)
        kcal = float(per_serv.get("kcal") or 0)
        p_g = float(per_serv.get("protein_g") or 0)
        f_g = float(per_serv.get("fat_g") or 0)
        c_g = float(per_serv.get("carbs_g") or 0)
        _store_shared_cooked_meal(
            share_id,
            {
                "actor_id": int(user["id"]),
                "actor_name": str(user.get("name") or "Партнёр"),
                "title": title,
                "recipe_id": str(recipe.get("adapted_from_id") or recipe.get("id") or ""),
                "kcal": kcal,
                "protein_g": p_g,
                "fat_g": f_g,
                "carbs_g": c_g,
                "claimed_uids": set(),
            },
        )
        nutr_note = (
            f"\n🔥 ~<b>{round(kcal)} ккал</b> за 1 порцию "
            f"(Б {p_g:g}г / Ж {f_g:g}г / У {c_g:g}г)"
            if kcal > 0
            else ""
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🍽 Я тоже поел(а) — 1 порц.", callback_data=f"kitchen:partner_eat:{share_id}:1")],
            [
                InlineKeyboardButton(text="🍽 ½ порц.", callback_data=f"kitchen:partner_eat:{share_id}:0.5"),
                InlineKeyboardButton(text="Не ела", callback_data=f"kitchen:partner_eat:{share_id}:0"),
            ],
        ])
        await _hub().household_service.notify_household_partners(
            bot,
            db,
            user,
            f"🍳 <b>{actor_name}</b> приготовил(а) на {servings} порц.: <b>{_h(title)}</b>.{nutr_note}\nЗаписать тебе в КБЖУ?",
            reply_markup=kb,
        )
        return
    await _hub().household_service.notify_household_partners(
        bot,
        db,
        user,
        f"🍳 <b>{actor_name}</b> приготовил(а): <b>{_h(title)}</b>.",
    )


async def _handle_cook_and_log_result(
    callback: types.CallbackQuery,
    db,
    user: dict,
    *,
    rid: str,
    servings: int,
    log_servings: float,
    recipe_override: Optional[Dict[str, Any]] = None,
) -> None:
    now_utc = _hub().utc_now()
    res = await _hub().kitchen_ai.commit_cooked_recipe(
        db, user, rid, servings=servings, recipe_override=recipe_override, now_utc=now_utc
    )
    if not res.get("ok"):
        await callback.answer(str(res.get("error") or "Рецепт не найден"), show_alert=True)
        return

    recipe = res["recipe"]
    per_serv = res.get("nutrition_per_serving") or _hub().fitness_nutrition.estimate_recipe_nutrition(recipe)
    local_date = local_date_str(now_utc, user.get("timezone") or "UTC")
    kcal = round(float(per_serv.get("kcal") or 0) * log_servings)
    p_g = round(float(per_serv.get("protein_g") or 0) * log_servings, 1)
    f_g = round(float(per_serv.get("fat_g") or 0) * log_servings, 1)
    c_g = round(float(per_serv.get("carbs_g") or 0) * log_servings, 1)

    meal_log_id = await _hub().repo.add_meal_log(
        db,
        int(user["id"]),
        local_date,
        str(recipe.get("title") or "Блюдо"),
        recipe_id=str(recipe.get("adapted_from_id") or recipe.get("id") or rid),
        servings=log_servings,
        kcal=kcal,
        protein_g=p_g,
        fat_g=f_g,
        carbs_g=c_g,
        source="recipe",
    )
    _store_cook_log_base(
        int(user["id"]),
        int(meal_log_id),
        {
            "title": str(recipe.get("title") or "Блюдо"),
            "per_serv": dict(per_serv),
            "deducted": list(res.get("deducted") or []),
            "marked_slot": res.get("marked_slot"),
        },
    )
    from services import pulse_service

    pulse_extra = await pulse_service.close_open_food_pulse_slot(db, user, "", now_utc=now_utc)
    await _notify_partners_after_cook(callback, db, user, recipe, per_serv, servings)

    lines = [
        f"🍳 <b>Приготовлено ({servings} порц.) и учтено: {_h(recipe.get('title'))}!</b>",
        f"🔥 Записано в твой КБЖУ ({log_servings:g} порц.): <b>{kcal} ккал</b> (Б {p_g:g}г / Ж {f_g:g}г / У {c_g:g}г)",
    ]
    deducted = res.get("deducted") or []
    if deducted:
        ded_str = ", ".join(f"{_h(d['name'])} (ост. {format_quantity(d['remaining'], d['unit'])})" for d in deducted[:5])
        lines.append(f"❄️ Списано из холодильника: {ded_str}")
    if res.get("marked_slot"):
        slot_ru = _hub().kitchen_ai.MEAL_SLOT_LABELS.get(str(res["marked_slot"]), str(res["marked_slot"]))
        lines.append(f"📅 В меню на сегодня слот «{slot_ru}» отмечен выполненным.")
    closed_slot = res.get("pulse_closed") or (pulse_extra.get("slot") if pulse_extra else None)
    if closed_slot:
        slot_ru = {"breakfast": "Завтрак", "lunch": "Обед", "dinner": "Ужин"}.get(str(closed_slot), "Еда")
        lines.append(f"💓 Чек-ин Пульса «{slot_ru}» закрыт.")

    kb_rows: List[List[InlineKeyboardButton]] = [
        _build_portion_edit_row(int(meal_log_id), log_servings),
        *_build_tail_cleanup_rows(deducted),
        [
            InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today"),
            InlineKeyboardButton(text="📅 Меню на 3 дня", callback_data="kitchen:meal_plan"),
        ],
        [
            InlineKeyboardButton(text="❄️ Холодильник", callback_data="kitchen:fridge"),
            InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main"),
        ],
    ]
    await safe_edit(callback.message, "\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows), parse_mode="HTML")
    await callback.answer("Списала продукты и записала КБЖУ! 🍽")


async def cook_and_log_commit(callback: types.CallbackQuery, db):
    """Одним нажатием списать продукты, закрыть слот меню/Пульса и записать порцию в КБЖУ."""
    parts = (callback.data or "").split(":")
    rid = parts[2] if len(parts) > 2 else ""
    servings = _safe_int(parts[3], 2) if len(parts) > 3 else 2
    try:
        log_servings = max(0.25, min(4.0, float(parts[4]))) if len(parts) > 4 else 1.0
    except (IndexError, ValueError):
        log_servings = 1.0

    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    await _handle_cook_and_log_result(
        callback, db, user, rid=rid, servings=servings, log_servings=log_servings
    )


async def cook_and_log_adapted_commit(callback: types.CallbackQuery, db):
    parts = (callback.data or "").split(":")
    aid = parts[2] if len(parts) > 2 else ""
    servings = _safe_int(parts[3], 2) if len(parts) > 3 else 2
    try:
        log_servings = max(0.25, min(4.0, float(parts[4]))) if len(parts) > 4 else 1.0
    except (IndexError, ValueError):
        log_servings = 1.0

    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    stored = _get_adapted_recipe(int(user["id"]), aid)
    if not stored:
        await callback.answer("Адаптация устарела, открой рецепт заново.", show_alert=True)
        return
    await _handle_cook_and_log_result(
        callback,
        db,
        user,
        rid=str(stored.get("orig_rid") or ""),
        servings=servings,
        log_servings=log_servings,
        recipe_override=stored["adapted_recipe"],
    )


async def add_recipe_missing_to_shop(callback: types.CallbackQuery, db):
    parts = callback.data.split(":")
    rid = parts[2] if len(parts) > 2 else ""
    servings = _safe_int(parts[3], 2) if len(parts) > 3 else 2
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    recipe = await _hub().kitchen_ai.get_recipe_for_user(db, user["id"], rid)
    if not recipe:
        await callback.answer("Рецепт не найден", show_alert=True)
        return

    local_today = local_date_str(_hub().utc_now(), user.get("timezone") or "UTC")
    pantry = rows_to_dicts(await _hub().repo.list_active_fresh_pantry_items(db, user["id"], local_today))
    match = _hub().kitchen_ai.match_recipe_to_pantry(recipe, pantry, servings=servings, local_today=local_today)
    res = await _hub().kitchen_ai.add_missing_ingredients_to_shopping(db, user["id"], match["missing"], scope="household")
    added = res["added"]
    if added:
        names = ", ".join(x["name"] for x in added)
        await callback.answer(f"🛒 В покупки: {names[:150]}", show_alert=True)
    else:
        await callback.answer("Всё недостающее уже есть в покупках или холодильнике 👍", show_alert=True)


async def _handle_cook_fast_result(
    callback: types.CallbackQuery,
    db,
    user: dict,
    *,
    rid: str,
    servings: int,
    recipe_override: Optional[Dict[str, Any]] = None,
) -> None:
    res = await _hub().kitchen_ai.commit_cooked_recipe(
        db, user, rid, servings=servings, recipe_override=recipe_override
    )
    if not res.get("ok"):
        await callback.answer(str(res.get("error") or "Рецепт не найден"), show_alert=True)
        return

    recipe = res["recipe"]
    log_rid = str(recipe.get("adapted_from_id") or recipe.get("id") or rid)
    nutr = res.get("nutrition_per_serving") or {}
    await _notify_partners_after_cook(callback, db, user, recipe, nutr, servings)
    lines = [f"🍽 <b>Приготовлено ({servings} порц.): {_h(recipe.get('title'))}!</b>"]
    if nutr.get("kcal"):
        lines.append(
            f"🔥 Продукты списаны без записи в твой КБЖУ · 1 порция ~<b>{nutr['kcal']} ккал</b> "
            f"(Б {float(nutr['protein_g']):g}г / Ж {float(nutr['fat_g']):g}г / У {float(nutr['carbs_g']):g}г)"
        )
    deducted = res.get("deducted") or []
    if deducted:
        ded_str = ", ".join(
            f"{_h(d['name'])} (ост. {format_quantity(d['remaining'], d['unit'])})"
            for d in deducted[:5]
        )
        lines.append(f"❄️ Списано из холодильника: {ded_str}")
    else:
        lines.append("❄️ В холодильнике эти продукты не были заведены — списание пропустила.")

    if res.get("marked_slot"):
        slot_ru = _hub().kitchen_ai.MEAL_SLOT_LABELS.get(str(res["marked_slot"]), str(res["marked_slot"]))
        lines.append(f"📅 В меню на сегодня слот «{slot_ru}» отмечен выполненным.")

    delta = int(res.get("karma_delta") or 0)
    score_after = res.get("score_after")
    if res.get("pulse_closed"):
        slot_ru = {"breakfast": "Завтрак", "lunch": "Обед", "dinner": "Ужин"}.get(
            str(res["pulse_closed"]), "Еда"
        )
        if delta > 0 and score_after is not None:
            lines.append(f"💓 Чек-ин Пульса «{slot_ru}» закрыт (+{delta} кармы → {score_after}/100).")
        else:
            lines.append(f"💓 Чек-ин Пульса «{slot_ru}» закрыт.")
    elif delta > 0 and score_after is not None:
        lines.append(f"💓 Карма еды: +{delta} → <b>{score_after}/100</b>")

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🍽 ½ порц. себе", callback_data=f"kbju:log_recipe:{log_rid}:0.5"),
            InlineKeyboardButton(text="🍽 1 порц. себе", callback_data=f"kbju:log_recipe:{log_rid}:1"),
        ],
        *_build_tail_cleanup_rows(deducted),
        [
            InlineKeyboardButton(text="🍳 Что приготовить ещё?", callback_data="kitchen:quick_pick"),
            InlineKeyboardButton(text="📅 Меню на 3 дня", callback_data="kitchen:meal_plan"),
        ],
        [
            InlineKeyboardButton(text="❄️ Холодильник", callback_data="kitchen:fridge"),
            InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main"),
        ],
    ])
    await safe_edit(callback.message, "\n".join(lines), reply_markup=kb, parse_mode="HTML")
    await callback.answer("Продукты списаны! 🍽")


async def cook_fast_commit(callback: types.CallbackQuery, db):
    parts = callback.data.split(":")
    rid = parts[2] if len(parts) > 2 else ""
    servings = _safe_int(parts[3], 2) if len(parts) > 3 else 2
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    await _handle_cook_fast_result(callback, db, user, rid=rid, servings=servings)


async def cook_fast_adapted_commit(callback: types.CallbackQuery, db):
    parts = callback.data.split(":")
    aid = parts[2] if len(parts) > 2 else ""
    servings = _safe_int(parts[3], 2) if len(parts) > 3 else 2
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    stored = _get_adapted_recipe(int(user["id"]), aid)
    if not stored:
        await callback.answer("Адаптация устарела, открой рецепт заново.", show_alert=True)
        return
    await _handle_cook_fast_result(
        callback,
        db,
        user,
        rid=str(stored.get("orig_rid") or ""),
        servings=servings,
        recipe_override=stored["adapted_recipe"],
    )


async def cook_edit_logged_portion_cb(callback: types.CallbackQuery, db):
    parts = (callback.data or "").split(":")
    try:
        log_id = int(parts[2])
        new_serv = max(0.25, min(4.0, float(parts[3])))
    except (IndexError, ValueError):
        await callback.answer()
        return

    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    uid = int(user["id"])
    existing = await _hub().repo.get_meal_log(db, uid, log_id)
    if not existing:
        await callback.answer("Запись КБЖУ не найдена.", show_alert=True)
        return

    base_info = _get_cook_log_base(uid, log_id)
    if base_info and base_info.get("per_serv"):
        per_serv = base_info["per_serv"]
    else:
        old_s = max(0.25, float(existing.get("servings") or 1.0))
        per_serv = {
            "kcal": float(existing.get("kcal") or 0) / old_s,
            "protein_g": float(existing.get("protein_g") or 0) / old_s,
            "fat_g": float(existing.get("fat_g") or 0) / old_s,
            "carbs_g": float(existing.get("carbs_g") or 0) / old_s,
        }

    kcal = round(float(per_serv.get("kcal") or 0) * new_serv)
    p_g = round(float(per_serv.get("protein_g") or 0) * new_serv, 1)
    f_g = round(float(per_serv.get("fat_g") or 0) * new_serv, 1)
    c_g = round(float(per_serv.get("carbs_g") or 0) * new_serv, 1)
    await _hub().repo.update_meal_log(
        db,
        uid,
        log_id,
        servings=new_serv,
        kcal=kcal,
        protein_g=p_g,
        fat_g=f_g,
        carbs_g=c_g,
    )

    title = str((base_info or {}).get("title") or existing.get("title") or "Блюдо")
    deducted = list((base_info or {}).get("deducted") or [])
    lines = [
        f"🍳 <b>Обновила твою порцию: {_h(title)}!</b>",
        f"🔥 Записано в твой КБЖУ ({new_serv:g} порц.): <b>{kcal} ккал</b> (Б {p_g:g}г / Ж {f_g:g}г / У {c_g:g}г)",
    ]
    if deducted:
        ded_str = ", ".join(f"{_h(d['name'])} (ост. {format_quantity(d['remaining'], d['unit'])})" for d in deducted[:5])
        lines.append(f"❄️ Списано из холодильника: {ded_str}")

    kb_rows: List[List[InlineKeyboardButton]] = [
        _build_portion_edit_row(log_id, new_serv),
        *_build_tail_cleanup_rows(deducted),
        [
            InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today"),
            InlineKeyboardButton(text="📅 Меню на 3 дня", callback_data="kitchen:meal_plan"),
        ],
        [
            InlineKeyboardButton(text="❄️ Холодильник", callback_data="kitchen:fridge"),
            InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main"),
        ],
    ]
    await safe_edit(callback.message, "\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows), parse_mode="HTML")
    await callback.answer(f"Порция обновлена: {new_serv:g} порц. ✅")


async def tail_delete_pantry_cb(callback: types.CallbackQuery, db):
    parts = (callback.data or "").split(":")
    try:
        pid = int(parts[2])
    except (IndexError, ValueError):
        await callback.answer()
        return

    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    deleted = await _hub().repo.delete_pantry_item(db, int(user["id"]), pid)

    cur_markup = getattr(callback.message, "reply_markup", None)
    if cur_markup and getattr(cur_markup, "inline_keyboard", None):
        target_cb = f"kitchen:tail_del:{pid}"
        new_rows = []
        for row in cur_markup.inline_keyboard:
            kept = [btn for btn in row if getattr(btn, "callback_data", None) != target_cb]
            if kept:
                new_rows.append(kept)
        try:
            await callback.message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(inline_keyboard=new_rows))
        except Exception:
            pass
    await callback.answer("Убрала остаток из холодильника 🗑" if deleted else "Уже убрано 👍")


async def partner_eat_shared_cb(callback: types.CallbackQuery, db):
    parts = (callback.data or "").split(":")
    share_id = parts[2] if len(parts) > 2 else ""
    try:
        eat_serv = float(parts[3]) if len(parts) > 3 else 1.0
    except ValueError:
        eat_serv = 1.0

    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    uid = int(user["id"])
    if is_student_mode(user):
        await callback.answer("Раздел КБЖУ отключён в учебном режиме.", show_alert=True)
        return

    shared = _get_shared_cooked_meal(share_id)
    if not shared:
        await callback.answer("Кнопка устарела — можно записать приём пищи в чате.", show_alert=True)
        return

    if eat_serv <= 0:
        shared.setdefault("claimed_uids", set()).add(uid)
        await safe_edit(
            callback.message,
            f"👌 Ок, не записывала <b>{_h(shared['title'])}</b> в твой КБЖУ.",
            parse_mode="HTML",
        )
        await callback.answer("Не записывала 👍")
        return

    claimed = shared.setdefault("claimed_uids", set())
    if uid in claimed:
        await callback.answer("Уже записано в твой КБЖУ 👍")
        return

    eat_serv = max(0.25, min(3.0, eat_serv))
    now_utc = _hub().utc_now()
    local_date = local_date_str(now_utc, user.get("timezone") or "UTC")
    kcal = round(float(shared.get("kcal") or 0) * eat_serv)
    p_g = round(float(shared.get("protein_g") or 0) * eat_serv, 1)
    f_g = round(float(shared.get("fat_g") or 0) * eat_serv, 1)
    c_g = round(float(shared.get("carbs_g") or 0) * eat_serv, 1)

    await _hub().repo.add_meal_log(
        db,
        uid,
        local_date,
        str(shared.get("title") or "Блюдо"),
        recipe_id=str(shared.get("recipe_id") or ""),
        servings=eat_serv,
        kcal=kcal,
        protein_g=p_g,
        fat_g=f_g,
        carbs_g=c_g,
        source="recipe_shared",
    )
    claimed.add(uid)
    from services import pulse_service

    pulse_extra = await pulse_service.close_open_food_pulse_slot(db, user, "", now_utc=now_utc)
    pulse_note = ""
    if pulse_extra and pulse_extra.get("slot"):
        slot_ru = {"breakfast": "Завтрак", "lunch": "Обед", "dinner": "Ужин"}.get(str(pulse_extra["slot"]), "Еда")
        pulse_note = f"\n💓 Чек-ин Пульса «{slot_ru}» закрыт."

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today")]
    ])
    await safe_edit(
        callback.message,
        f"🍽 Записала в твой КБЖУ ({eat_serv:g} порц.): <b>{_h(shared['title'])}</b>\n"
        f"🔥 <b>{kcal} ккал</b> (Б {p_g:g}г / Ж {f_g:g}г / У {c_g:g}г){pulse_note}",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer("Записала в твой КБЖУ! 🍽")


async def cook_check_ingredients(callback: types.CallbackQuery, state: FSMContext, db):
    parts = callback.data.split(":")
    rid = parts[2] if len(parts) > 2 else ""
    servings = _safe_int(parts[3], 1) if len(parts) > 3 else 1
    category = parts[4] if len(parts) > 4 else "all"
    page = _safe_int(parts[5], 0) if len(parts) > 5 else 0
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    recipe = await _hub().kitchen_ai.get_recipe_for_user(db, user["id"], rid)
    if not recipe:
        await callback.answer("Рецепт не найден", show_alert=True)
        return

    local_today = local_date_str(_hub().utc_now(), user.get("timezone") or "UTC")
    pantry_rows = await _hub().repo.list_active_fresh_pantry_items(db, user["id"], local_today)
    pantry = rows_to_dicts(pantry_rows)

    base = int(recipe.get("base_servings") or 1) or 1
    servings = max(1, servings)
    factor = servings / base

    text = f"🧑‍🍳 <b>Готовим: {_h(recipe.get('title', 'Рецепт'))}</b> ({servings} порц.)\n\nПроверка продуктов:\n"
    missing = []

    for ing in recipe.get("ingredients") or []:
        ing_name = str(ing.get("name", ""))
        needed = _scale_qty(ing.get("qty", 0), factor, ing.get("unit", ""))
        found = next((p for p in pantry if ing_name.lower() in (p.get("name", "") or "").lower()), None)
        have = float(found["amount"]) if found and found.get("amount") is not None else 0.0
        unit = ing.get("unit", "")
        have_unit = (found.get("unit") if found else "") or unit

        status = "✅"
        if not found:
            status = "❌ Нет"
            missing.append({"name": ing_name, "qty": needed, "unit": unit})
        else:
            need_base, kind_n = _to_base(needed, unit)
            have_base, kind_h = _to_base(have, have_unit)
            if kind_n == kind_h and kind_n != "other":
                if have_base < need_base:
                    status = "⚠️ Мало" if have_base > 0 else "❌ Нет"
                    miss_base = max(0.0, need_base - have_base)
                    miss_qty = _from_base(miss_base, unit)
                    missing.append({"name": ing_name, "qty": miss_qty, "unit": unit})
            else:
                status = "❔"

        text += f"{status} {_h(ing_name)}: надо {needed:g} {_h(unit)}, (есть {have:g} {_h(have_unit)})\n"

    text += "\nНачинаем готовить?"

    await state.set_state(CookingState.confirm)
    await state.update_data(missing=missing, servings=servings, recipe_id=rid, back_category=category, back_page=page)

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔥 Приготовил! (-продукты)", callback_data="kitchen:cook_done")],
        [InlineKeyboardButton(text="Отмена", callback_data=f"kitchen:cook_view:{rid}:{servings}:{category}:{page}")],
    ])

    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")


async def cook_commit(callback: types.CallbackQuery, state: FSMContext, db):
    data = await state.get_data()
    rid = str(data.get("recipe_id") or "")
    servings = int(data.get("servings") or 1)
    category = data.get("back_category", "all")
    page = int(data.get("back_page") or 0)
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    res = await _hub().kitchen_ai.commit_cooked_recipe(db, user, rid, servings=servings)
    if not res.get("ok"):
        await callback.answer("Рецепт не найден", show_alert=True)
        return

    recipe = res.get("recipe") or {}
    nutr = res.get("nutrition_per_serving") or _hub().fitness_nutrition.estimate_recipe_nutrition(recipe)
    deducted = res.get("deducted") or []
    await _notify_partners_after_cook(callback, db, user, recipe, nutr, servings)
    delta = int(res.get("karma_delta") or 0)
    await callback.answer(
        f"Приятного аппетита! Продукты списаны (+{delta} кармы)." if delta else "Приятного аппетита! Продукты списаны.",
        show_alert=True,
    )

    missing = data.get("missing", [])
    if missing:
        text = "Некоторых продуктов не хватило. Добавить их в список покупок?\n"
        for m in missing:
            text += f"• {m['name']} ({m['qty']:g} {m['unit']})\n"

        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Да, добавить", callback_data="kitchen:shop_auto_add")],
            *_build_tail_cleanup_rows(deducted),
            [
                InlineKeyboardButton(text="🍽 ½ порц.", callback_data=f"kbju:log_recipe:{rid}:0.5"),
                InlineKeyboardButton(text="🍽 1 порц.", callback_data=f"kbju:log_recipe:{rid}:1"),
                InlineKeyboardButton(text="🍽 2 порц.", callback_data=f"kbju:log_recipe:{rid}:2"),
            ],
            [InlineKeyboardButton(text="Нет, спасибо", callback_data=f"kitchen:cook_view:{rid}:{servings}:{category}:{page}")],
        ])
        await safe_edit(callback.message, text, reply_markup=kb)
    else:
        nutr_note = (
            f"\n🔥 1 порция: ~<b>{nutr['kcal']} ккал</b> (Б {float(nutr['protein_g']):g}г / Ж {float(nutr['fat_g']):g}г / У {float(nutr['carbs_g']):g}г)"
            if nutr.get("kcal")
            else ""
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text="🍽 ½ порц.", callback_data=f"kbju:log_recipe:{rid}:0.5"),
                InlineKeyboardButton(text="🍽 1 порц.", callback_data=f"kbju:log_recipe:{rid}:1"),
                InlineKeyboardButton(text="🍽 2 порц.", callback_data=f"kbju:log_recipe:{rid}:2"),
            ],
            *_build_tail_cleanup_rows(deducted),
            [
                InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today"),
                InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main"),
            ],
        ])
        await safe_edit(
            callback.message,
            f"Всё готово! Приятного аппетита 😋{nutr_note}\nЧто дальше?",
            reply_markup=kb,
            parse_mode="HTML",
        )


async def cook_auto_add_shop(callback: types.CallbackQuery, state: FSMContext, db):
    data = await state.get_data()
    missing = data.get("missing", [])
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)

    for m in missing:
        await _hub().repo.create_shopping_item(db, user["id"], m["name"], m["qty"], m["unit"])

    await callback.answer("Добавлено в список покупок!")
    await safe_edit(callback.message, "Продукты добавлены в список покупок 🛒", reply_markup=kitchen_main_keyboard())
    await state.clear()
