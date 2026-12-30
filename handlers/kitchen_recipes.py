from __future__ import annotations

import secrets
from typing import Any, Dict, List, Optional, Tuple

from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from handlers.kitchen_common import (
    RECIPE_CATEGORIES,
    RecipeEditState,
    _DIGITS_RE,
    _STEP_PREFIX_RE,
    _WS_RE,
    _diet_label,
    _format_ing_line,
    _get_adapted_recipe,
    _get_meal_profile,
    _h,
    _hub,
    _is_cancel_text,
    _recipe_in_category,
    _safe_answer_callback,
    _safe_int,
    _scale_qty,
    _store_adapted_recipe,
    kitchen_main_keyboard,
    recipes_categories_keyboard,
    recipes_paged_keyboard,
)
from utils.profile import is_student_mode
from utils.rows import rows_to_dicts
from utils.sender import safe_edit
from utils.time import local_date_str
from utils.user import ensure_user


# --- HANDLERS: RECIPES ---
def _format_suggestion_line(idx: int, item: dict) -> str:
    recipe = item["recipe"]
    title = _h(recipe.get("title") or "Рецепт")
    t_min = int(recipe.get("time_minutes") or 15)
    nutr = item.get("nutrition") or {}
    nutr_str = (
        f" · ~{int(nutr['kcal'])} ккал (Б{float(nutr['protein_g']):g}/Ж{float(nutr['fat_g']):g}/У{float(nutr['carbs_g']):g})"
        if nutr.get("kcal")
        else ""
    )
    have = item.get("have") or []
    missing = item.get("missing") or []
    lines = [f"{idx}. <b>{title}</b> · {t_min} мин{nutr_str}"]
    if not missing:
        lines.append("   ✅ <i>Всё нужное есть дома</i>")
    else:
        miss_str = ", ".join(_h(m["name"]) for m in missing[:3])
        if len(missing) > 3:
            miss_str += f" и ещё {len(missing) - 3}"
        if have:
            have_str = ", ".join(_h(h["name"]) for h in have[:2])
            lines.append(f"   ✅ дома: {have_str} · 🛒 докупить: {miss_str}")
        else:
            lines.append(f"   🛒 докупить: {miss_str}")
    return "\n".join(lines)


def _suggestion_action_row(
    item: dict,
    *,
    back_category: str = "all",
    back_page: int = 0,
) -> list[InlineKeyboardButton]:
    recipe = item["recipe"]
    rid = str(recipe.get("id") or "")
    title = str(recipe.get("title") or "Рецепт")
    short_title = title[:20] + ("…" if len(title) > 20 else "")
    t_min = int(recipe.get("time_minutes") or 15)
    missing = item.get("missing") or []
    left = InlineKeyboardButton(
        text=f"🍳 {short_title} · {t_min}м",
        callback_data=f"kitchen:cook_view:{rid}:2:{back_category}:{back_page}",
    )
    if missing:
        right = InlineKeyboardButton(
            text=f"🛒 Докупить ({len(missing)})",
            callback_data=f"kitchen:add_miss:{rid}:2",
        )
    else:
        right = InlineKeyboardButton(
            text="✅ Приготовил",
            callback_data=f"kitchen:cook_fast:{rid}:2",
        )
    return [left, right]


async def quick_pick_recipes(callback: types.CallbackQuery, db):
    await _safe_answer_callback(callback)
    parts = (callback.data or "").split(":")
    energy = parts[2] if len(parts) > 2 and parts[2] in _hub().kitchen_ai.ENERGY_MODES else "normal"
    page = _safe_int(parts[3], 0) if len(parts) > 3 else 0

    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    all_res = await _hub().kitchen_ai.suggest_meals_now(
        db, user, energy=energy, limit=(page + 1) * 3
    )
    all_items = all_res["suggestions"]
    chunk = all_items[page * 3 : (page + 1) * 3]
    if not chunk and page > 0:
        page = 0
        chunk = all_items[:3]

    profile = all_res["meal_profile"]
    slot_label = all_res["meal_slot_label"]
    pantry_count = int(all_res["pantry_count"] or 0)
    energy_label = _hub().kitchen_ai.ENERGY_MODES.get(energy, "🍳 20–30м")
    advice = all_res.get("daily_advice") or {}

    lines = [
        f"🍳 <b>Что приготовить на {_h(slot_label)}</b> ({_h(energy_label)})",
        f"Питание: <b>{_diet_label(profile)}</b> • В холодильнике: {pantry_count} поз.",
    ]
    if advice.get("summary_line"):
        lines.append(f"🔥 {_h(advice['summary_line'])}")
    if advice.get("eat_more"):
        lines.append(f"💡 Лучше добрать: {_h(advice['eat_more'][0])}")
    if advice.get("go_easy_on"):
        lines.append(f"⚠️ Поаккуратнее с: {_h(advice['go_easy_on'][0])}")
    lines.append("")
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=(f"• {lbl}" if code == energy else lbl),
                callback_data=f"kitchen:quick_pick:{code}:0",
            )
            for code, lbl in _hub().kitchen_ai.ENERGY_MODES.items()
        ]
    ]

    if chunk:
        lines.append(f"<i>Выбери 1 из {len(chunk)} вариантов — нажми на название, чтобы открыть рецепт:</i>")
        for idx, item in enumerate(chunk, 1):
            lines.append(_format_suggestion_line(idx, item))
            rows.append(_suggestion_action_row(item))
    else:
        lines.append("Подходящих рецептов под фильтр питания не нашлось — посмотри всю книгу.")

    rows.append([
        InlineKeyboardButton(text="🔄 Ещё варианты", callback_data=f"kitchen:quick_pick:{energy}:{page + 1}"),
        InlineKeyboardButton(text="🛒 Не хватает 1–2", callback_data="kitchen:almost_ready:0"),
    ])
    rows.append([
        InlineKeyboardButton(text="📅 Меню на 3 дня", callback_data="kitchen:meal_plan"),
        InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today"),
    ])
    rows.append([
        InlineKeyboardButton(text="❄️ Холодильник", callback_data="kitchen:fridge"),
        InlineKeyboardButton(text="📖 Рецепты", callback_data="kitchen:recipes"),
    ])
    rows.append([InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main")])

    await safe_edit(
        callback.message,
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )


async def almost_ready_recipes(callback: types.CallbackQuery, db):
    await _safe_answer_callback(callback)
    parts = (callback.data or "").split(":")
    page = max(0, _safe_int(parts[2], 0)) if len(parts) > 2 else 0

    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    res = await _hub().kitchen_ai.suggest_almost_ready_recipes(db, user, max_missing=2, limit=40)
    all_items = list(res.get("suggestions") or [])
    page_size = 4
    max_page = max(0, (len(all_items) - 1) // page_size)
    page = min(page, max_page)
    chunk = all_items[page * page_size : (page + 1) * page_size]

    profile = str(res.get("meal_profile") or "omnivore")
    pantry_count = int(res.get("pantry_count") or 0)
    total_matches = int(res.get("total_matches") or 0)
    advice = res.get("daily_advice") or {}

    lines = [
        "🛒 <b>Не хватает 1–2 продуктов</b>",
        f"Питание: <b>{_diet_label(profile)}</b> • Дома: {pantry_count} поз. • Найдено: {total_matches}",
    ]
    if advice.get("summary_line"):
        lines.append(f"🔥 {_h(advice['summary_line'])}")
    lines.append("")

    rows: list[list[InlineKeyboardButton]] = []
    if chunk:
        for idx, item in enumerate(chunk, page * page_size + 1):
            lines.append(_format_suggestion_line(idx, item))
            exp_used = item.get("uses_expiring") or []
            if exp_used:
                lines.append(f"   ⏰ пустит в дело: {_h(', '.join(exp_used[:3]))}")
            rows.append(_suggestion_action_row(item, back_category="almost", back_page=page))
    else:
        lines.append("Рецептов с нехваткой ровно 1–2 продуктов под твой холодильник пока не нашлось.")

    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"kitchen:almost_ready:{page - 1}"))
    if (page + 1) * page_size < len(all_items):
        nav.append(InlineKeyboardButton(text="Ещё ➡️", callback_data=f"kitchen:almost_ready:{page + 1}"))
    if nav:
        rows.append(nav)

    rows.append([
        InlineKeyboardButton(text="🍳 Готовить из дома", callback_data="kitchen:quick_pick"),
        InlineKeyboardButton(text="🛒 Покупки", callback_data="kitchen:shoplist"),
    ])
    rows.append([InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main")])
    await safe_edit(
        callback.message,
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )


async def kitchen_more_food(callback: types.CallbackQuery, db):
    """Показать следующие подходящие варианты блюд без повторов."""
    from services.inbox_service import render_food_suggestions

    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    text, kb = await render_food_suggestions(db, user, raw_text="ещё", more=True)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


async def show_recipes(callback: types.CallbackQuery, db):
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    profile = await _get_meal_profile(db, user["id"])
    await safe_edit(
        callback.message,
        "📖 <b>Книга рецептов</b>\n"
        f"Фильтр питания: <b>{_diet_label(profile)}</b>\n\n"
        "Выбери категорию:",
        reply_markup=recipes_categories_keyboard(profile),
        parse_mode="HTML",
    )
    await callback.answer()


async def show_recipes_category(callback: types.CallbackQuery, db):
    _, _, category, page_s = callback.data.split(":")
    page = _safe_int(page_s, 0)

    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    profile = await _get_meal_profile(db, user["id"])

    all_recipes = [
        r for r in await _hub().kitchen_ai.load_recipes_for_user(db, user["id"])
        if _hub()._recipe_allowed_for_profile(r, profile)
    ]
    items = [r for r in all_recipes if _recipe_in_category(r, category)]

    title = dict(RECIPE_CATEGORIES).get(category, "Рецепты")
    if not items:
        await safe_edit(
            callback.message,
            f"{title}\n\nПока нет рецептов под твой фильтр питания. Можно сменить профиль в настройках.",
            reply_markup=recipes_categories_keyboard(profile),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    page_size = 6
    max_page = max(0, (len(items) - 1) // page_size)
    page = max(0, min(page, max_page))

    await safe_edit(
        callback.message,
        f"{title}\n"
        f"Питание: <b>{_diet_label(profile)}</b>\n"
        f"Страница {page+1}/{max_page+1}",
        reply_markup=recipes_paged_keyboard(items, category, page, page_size),
        parse_mode="HTML",
    )
    await callback.answer()


def _format_recipe_card_text(
    recipe: Dict[str, Any],
    pantry: List[Dict[str, Any]],
    match: Dict[str, Any],
    *,
    servings: int,
    adapted_id: Optional[str] = None,
    substitutions: Optional[List[Dict[str, Any]]] = None,
) -> str:
    base = int(recipe.get("base_servings") or 1) or 1
    factor = servings / base
    nutr = _hub().fitness_nutrition.estimate_recipe_nutrition(recipe)
    title = _h(recipe.get("title", "Рецепт"))
    desc = _h(recipe.get("desc", ""))
    prep_warn = _hub().kitchen_ai.detect_recipe_prep_warning(recipe)

    text = f"<b>{title}</b>\n{desc}\n\n"
    text += f"⏱ {int(recipe.get('time_minutes', 15))} мин • ❄️ Спишется с холодильника: <b>на {servings} порц.</b>\n"
    text += (
        f"🔥 ~<b>{nutr['kcal']} ккал</b> на 1 порцию "
        f"(Б {nutr['protein_g']:g}г / Ж {nutr['fat_g']:g}г / У {nutr['carbs_g']:g}г)\n"
    )
    if prep_warn:
        text += f"⏳ <b>Подготовка заранее:</b> {_h(prep_warn)}\n"
    text += "\n"
    if adapted_id and substitutions:
        swap_parts = []
        for s in substitutions:
            if s.get("action") == "replace" and s.get("replacement"):
                swap_parts.append(f"{_h(s['missing_name'])} → <b>{_h(s['replacement'])}</b>")
            elif s.get("action") == "skip":
                swap_parts.append(f"{_h(s['missing_name'])} → <i>пропускаем</i>")
        if swap_parts:
            text += "🔄 <b>Замены под холодильник:</b>\n• " + "\n• ".join(swap_parts) + "\n\n"

    have = match["have"]
    missing = match["missing"]
    have_by_ing: Dict[str, str] = {}
    for h_item in have:
        h_name = str(h_item.get("name") or "").strip().casefold().replace("ё", "е")
        p_name = str(h_item.get("pantry_name") or "").strip()
        if h_name and p_name:
            have_by_ing[h_name] = p_name

    text += f"🧾 <b>Ингредиенты</b> (на {servings} порц.):\n"
    for ing in recipe.get("ingredients") or []:
        qty = _scale_qty(ing.get("qty", 0), factor, ing.get("unit", ""))
        ing_name = str(ing.get("name") or "ингредиент")
        line = _format_ing_line(ing_name, qty, ing.get("unit", ""))
        matched_p = have_by_ing.get(ing_name.strip().casefold().replace("ё", "е"), "")
        if matched_p and matched_p.casefold().replace("ё", "е") != ing_name.strip().casefold().replace("ё", "е"):
            line += f" <i>(дома: {_h(matched_p)})</i>"
        text += line + "\n"

    total_ns = len(have) + len(missing)
    if pantry or missing:
        if not missing:
            text += f"\n✅ <b>Есть дома ({len(have)}/{total_ns}):</b> все основные продукты в наличии\n"
        else:
            miss_list = ", ".join(_h(m["name"]) for m in missing)
            if have:
                have_list = ", ".join(_h(h["name"]) for h in have)
                text += f"\n✅ <b>Есть дома ({len(have)}/{total_ns}):</b> {have_list}\n⚠️ <b>Не хватает ({len(missing)}):</b> {miss_list}\n"
            else:
                text += f"\n⚠️ <b>Не хватает ({len(missing)}):</b> {miss_list}\n"

    steps = recipe.get("steps") or []
    if steps:
        safe_steps = [_h(s) for s in steps[:12]]
        text += "\n👩‍🍳 <b>Шаги</b>:\n" + "\n".join([f"{i+1}. {s}" for i, s in enumerate(safe_steps)])
        if len(steps) > 12:
            text += "\n…"
    return text


def _build_recipe_card_keyboard(
    recipe: Dict[str, Any],
    pantry: List[Dict[str, Any]],
    match: Dict[str, Any],
    *,
    rid: str,
    servings: int,
    category: str,
    page: int,
    adapted_id: Optional[str] = None,
    viewer_user_id: Optional[int] = None,
) -> InlineKeyboardMarkup:
    have = match["have"]
    missing = match["missing"]
    back_cb = (
        "kitchen:meal_plan:view:3"
        if category == "plan"
        else (f"kitchen:almost_ready:{page}" if category == "almost" else f"kitchen:recipes_cat:{category}:{page}")
    )

    rows: List[List[InlineKeyboardButton]] = []
    if adapted_id:
        rows.append([
            InlineKeyboardButton(
                text=f"🍳 Приготовил ({servings} порц.) + мне 1 порц. в КБЖУ",
                callback_data=f"kitchen:cook_and_log_ad:{adapted_id}:{servings}:1",
            )
        ])
        rows.append([
            InlineKeyboardButton(text=f"❄️ Только списать {servings} порц.", callback_data=f"kitchen:cook_deduct_ad:{adapted_id}:{servings}"),
            InlineKeyboardButton(text="⬅️ Вернуть оригинал", callback_data=f"kitchen:cook_view:{rid}:{servings}:{category}:{page}"),
        ])
        rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    serv_row = [
        InlineKeyboardButton(
            text=(
                f"✅ {i}"
                if i == servings
                else (f"🍽 {i}" if (i == 2 and servings != 2) or (i == 1 and servings == 2) else str(i))
            ),
            callback_data=f"kitchen:cook_view:{rid}:{i}:{category}:{page}",
        )
        for i in range(1, 6)
    ]
    rows.append(serv_row)
    if missing and len(missing) <= 3 and pantry and (match["coverage"] >= 0.55 or len(have) >= 2):
        rows.append([
            InlineKeyboardButton(
                text="✨ Заменить по холодильнику",
                callback_data=f"kitchen:adapt:{rid}:{servings}:{category}:{page}",
            )
        ])
    rows.append([
        InlineKeyboardButton(
            text=f"🍳 Приготовил ({servings} порц.) + мне 1 порц. в КБЖУ",
            callback_data=f"kitchen:cook_and_log:{rid}:{servings}:1",
        )
    ])
    action_row = [
        InlineKeyboardButton(text=f"❄️ Только списать {servings} порц.", callback_data=f"kitchen:cook_deduct:{rid}:{servings}")
    ]
    if missing:
        action_row.append(
            InlineKeyboardButton(text=f"🛒 Докупить ({len(missing)})", callback_data=f"kitchen:add_miss:{rid}:{servings}")
        )
    rows.append(action_row)
    if (
        bool(recipe.get("is_user_recipe"))
        and viewer_user_id is not None
        and int(recipe.get("owner_id") or 0) == int(viewer_user_id)
    ):
        rows.append([
            InlineKeyboardButton(text="✏️ Править", callback_data=f"kitchen:ur_edit:{rid}:{servings}:{category}:{page}"),
            InlineKeyboardButton(text="🗑 Удалить", callback_data=f"kitchen:ur_del_ask:{rid}:{servings}:{category}:{page}"),
        ])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _render_recipe_card_payload(
    recipe: Dict[str, Any],
    pantry: List[Dict[str, Any]],
    *,
    servings: int,
    category: str,
    page: int,
    adapted_id: Optional[str] = None,
    substitutions: Optional[List[Dict[str, Any]]] = None,
    viewer_user_id: Optional[int] = None,
    local_today: Optional[str] = None,
) -> Tuple[str, InlineKeyboardMarkup]:
    """Сформировать текст и клавиатуру карточки рецепта (обычного или адаптированного под холодильник)."""
    rid = str(recipe.get("adapted_from_id") or recipe.get("id") or "")
    eff_servings = max(1, servings)
    match = _hub().kitchen_ai.match_recipe_to_pantry(recipe, pantry, servings=eff_servings, local_today=local_today)
    text = _format_recipe_card_text(
        recipe,
        pantry,
        match,
        servings=eff_servings,
        adapted_id=adapted_id,
        substitutions=substitutions,
    )
    kb = _build_recipe_card_keyboard(
        recipe,
        pantry,
        match,
        rid=rid,
        servings=eff_servings,
        category=category,
        page=page,
        adapted_id=adapted_id,
        viewer_user_id=viewer_user_id,
    )
    return text, kb


async def view_recipe(callback: types.CallbackQuery, db):
    parts = callback.data.split(":")
    rid = parts[2] if len(parts) > 2 else ""
    servings = _safe_int(parts[3], 2) if len(parts) > 3 else 2
    category = parts[4] if len(parts) > 4 else "all"
    page = _safe_int(parts[5], 0) if len(parts) > 5 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    recipe = await _hub().kitchen_ai.get_recipe_for_user(db, user["id"], rid)
    if not recipe:
        await callback.answer("Рецепт не найден", show_alert=True)
        return

    local_today = local_date_str(_hub().utc_now(), user.get("timezone") or "UTC")
    pantry = rows_to_dicts(await _hub().repo.list_active_fresh_pantry_items(db, user["id"], local_today))
    from services import inbox_service

    inbox_service.record_active_recipe_context(
        int(user["id"]),
        recipe,
        _hub().kitchen_ai.match_recipe_to_pantry(recipe, pantry, servings=servings, local_today=local_today),
    )
    text, kb = _render_recipe_card_payload(
        recipe,
        pantry,
        servings=servings,
        category=category,
        page=page,
        viewer_user_id=int(user["id"]),
        local_today=local_today,
    )
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


async def _get_owned_user_recipe(
    db, user: Dict[str, Any], rid: str
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    if is_student_mode(user):
        return None, "Раздел рецептов скрыт в режиме «Ученик»."
    rec = await _hub().repo.get_user_recipe_by_key(db, int(user["id"]), rid)
    if not rec:
        return None, "Рецепт не найден или уже удалён."
    if not bool(rec.get("is_user_recipe")) or int(rec.get("owner_id") or 0) != int(user["id"]):
        return None, "Редактировать и удалять может только автор рецепта."
    return rec, None


def _render_user_recipe_edit_menu(
    rec: Dict[str, Any],
    *,
    rid: str,
    servings: int,
    category: str,
    page: int,
) -> Tuple[str, InlineKeyboardMarkup]:
    ing_cnt = len(rec.get("ingredients") or [])
    step_cnt = len(rec.get("steps") or [])
    text = (
        f"✏️ <b>Редактирование рецепта</b>\n"
        f"<b>{_h(rec.get('title'))}</b>\n\n"
        f"• ⏱ Время: {int(rec.get('time_minutes') or 20)} мин\n"
        f"• 🍽 Базовых порций: {int(rec.get('base_servings') or 2)}\n"
        f"• 🧾 Ингредиентов: {ing_cnt}\n"
        f"• 👩‍🍳 Шагов: {step_cnt}\n\n"
        "Выбери, что изменить:"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📝 Название", callback_data=f"kitchen:ur_ef:title:{rid}:{servings}:{category}:{page}"),
            InlineKeyboardButton(text="⏱ Время", callback_data=f"kitchen:ur_ef:time:{rid}:{servings}:{category}:{page}"),
        ],
        [
            InlineKeyboardButton(text="🍽 Порции", callback_data=f"kitchen:ur_ef:serv:{rid}:{servings}:{category}:{page}"),
            InlineKeyboardButton(text="🧾 Ингредиенты", callback_data=f"kitchen:ur_ef:ing:{rid}:{servings}:{category}:{page}"),
        ],
        [
            InlineKeyboardButton(text="👩‍🍳 Шаги", callback_data=f"kitchen:ur_ef:steps:{rid}:{servings}:{category}:{page}"),
        ],
        [
            InlineKeyboardButton(text="⬅️ К рецепту", callback_data=f"kitchen:cook_view:{rid}:{servings}:{category}:{page}"),
        ],
    ])
    return text, kb


_RECIPE_EDIT_PROMPTS = {
    "title": (
        "📝 Пришли <b>новое название рецепта</b> (от 2 до 80 символов), например:\n"
        "<code>Веганская лазанья с тофу</code>"
    ),
    "time": (
        "⏱ Пришли <b>время приготовления в минутах</b> (от 1 до 360), например:\n"
        "<code>35</code>"
    ),
    "serv": (
        "🍽 Пришли <b>базовое количество порций</b> (от 1 до 12), например:\n"
        "<code>4</code>"
    ),
    "ing": (
        "🧾 Пришли <b>список ингредиентов с новой строки</b>, например:\n"
        "<code>Тофу 300 г\nЛисты лазаньи 250 г\nОвсяное молоко 300 мл</code>"
    ),
    "steps": (
        "👩‍🍳 Пришли <b>шаги приготовления с новой строки</b>, например:\n"
        "<code>1. Обжарь лук и тофу\n2. Залей соусом и запекай 25 минут</code>"
    ),
}


async def user_recipe_edit_menu_cb(callback: types.CallbackQuery, state: FSMContext, db):
    await state.clear()
    parts = (callback.data or "").split(":")
    rid = parts[2] if len(parts) > 2 else ""
    servings = _safe_int(parts[3], 2) if len(parts) > 3 else 2
    category = parts[4] if len(parts) > 4 else "mine"
    page = _safe_int(parts[5], 0) if len(parts) > 5 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    rec, err = await _get_owned_user_recipe(db, user, rid)
    if err or not rec:
        await _safe_answer_callback(callback, err or "Рецепт не найден.", show_alert=True)
        return
    text, kb = _render_user_recipe_edit_menu(
        rec, rid=rid, servings=servings, category=category, page=page
    )
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await _safe_answer_callback(callback)


async def user_recipe_edit_field_start_cb(callback: types.CallbackQuery, state: FSMContext, db):
    parts = (callback.data or "").split(":")
    field = parts[2] if len(parts) > 2 else ""
    rid = parts[3] if len(parts) > 3 else ""
    servings = _safe_int(parts[4], 2) if len(parts) > 4 else 2
    category = parts[5] if len(parts) > 5 else "mine"
    page = _safe_int(parts[6], 0) if len(parts) > 6 else 0
    if field not in _RECIPE_EDIT_PROMPTS:
        await _safe_answer_callback(callback, "Неизвестное поле.", show_alert=True)
        return
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    rec, err = await _get_owned_user_recipe(db, user, rid)
    if err or not rec:
        await _safe_answer_callback(callback, err or "Рецепт не найден.", show_alert=True)
        return
    await state.set_state(RecipeEditState.waiting_input)
    await state.update_data(
        ur_edit_rid=rid,
        ur_edit_field=field,
        ur_edit_servings=servings,
        ur_edit_category=category,
        ur_edit_page=page,
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="❌ Отмена",
            callback_data=f"kitchen:ur_edit_cancel:{rid}:{servings}:{category}:{page}",
        )
    ]])
    await callback.message.answer(
        f"✏️ <b>{_h(rec.get('title'))}</b>\n\n{_RECIPE_EDIT_PROMPTS[field]}",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await _safe_answer_callback(callback)


async def user_recipe_edit_cancel_cb(callback: types.CallbackQuery, state: FSMContext, db):
    await state.clear()
    parts = (callback.data or "").split(":")
    rid = parts[2] if len(parts) > 2 else ""
    servings = _safe_int(parts[3], 2) if len(parts) > 3 else 2
    category = parts[4] if len(parts) > 4 else "mine"
    page = _safe_int(parts[5], 0) if len(parts) > 5 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    rec = await _hub().kitchen_ai.get_recipe_for_user(db, user["id"], rid)
    if not rec:
        await safe_edit(callback.message, "Отменила.", reply_markup=None)
        await _safe_answer_callback(callback, "Отменено")
        return
    local_today = local_date_str(_hub().utc_now(), user.get("timezone") or "UTC")
    pantry = rows_to_dicts(await _hub().repo.list_active_fresh_pantry_items(db, user["id"], local_today))
    text, kb = _render_recipe_card_payload(
        rec, pantry, servings=servings, category=category, page=page, viewer_user_id=int(user["id"]), local_today=local_today
    )
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await _safe_answer_callback(callback, "Отменено")


async def user_recipe_edit_input_msg(message: types.Message, state: FSMContext, db):
    data = await state.get_data()
    rid = str(data.get("ur_edit_rid") or "")
    field = str(data.get("ur_edit_field") or "")
    servings = int(data.get("ur_edit_servings") or 2)
    category = str(data.get("ur_edit_category") or "mine")
    page = int(data.get("ur_edit_page") or 0)
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))

    cancel_kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="❌ Отмена",
            callback_data=f"kitchen:ur_edit_cancel:{rid}:{servings}:{category}:{page}",
        )
    ]])
    if _is_cancel_text(message.text):
        await state.clear()
        rec = await _hub().kitchen_ai.get_recipe_for_user(db, user["id"], rid)
        if rec:
            local_today = local_date_str(_hub().utc_now(), user.get("timezone") or "UTC")
            pantry = rows_to_dicts(await _hub().repo.list_active_fresh_pantry_items(db, user["id"], local_today))
            text, kb = _render_recipe_card_payload(
                rec, pantry, servings=servings, category=category, page=page, viewer_user_id=int(user["id"]), local_today=local_today
            )
            await message.answer(text, reply_markup=kb, parse_mode="HTML")
        else:
            await message.answer("Отменила.", reply_markup=kitchen_main_keyboard())
        return

    rec, err = await _get_owned_user_recipe(db, user, rid)
    if err or not rec:
        await state.clear()
        await message.answer(err or "Рецепт не найден.", reply_markup=kitchen_main_keyboard())
        return

    raw = (message.text or "").strip()
    kwargs: Dict[str, Any] = {}
    if field == "title":
        clean_title = _WS_RE.sub(" ", raw).strip(" «»\"")
        if len(clean_title) < 2 or len(clean_title) > 80:
            await message.answer("Название должно быть от 2 до 80 символов.", reply_markup=cancel_kb)
            return
        kwargs["title"] = clean_title
    elif field == "time":
        m_num = _DIGITS_RE.search(raw)
        mins = int(m_num.group(1)) if m_num else 0
        if not (1 <= mins <= 360):
            await message.answer("Укажи число минут от 1 до 360 (например: 35).", reply_markup=cancel_kb)
            return
        kwargs["time_minutes"] = mins
    elif field == "serv":
        m_num = _DIGITS_RE.search(raw)
        new_serv = int(m_num.group(1)) if m_num else 0
        if not (1 <= new_serv <= 12):
            await message.answer("Укажи число порций от 1 до 12 (например: 4).", reply_markup=cancel_kb)
            return
        kwargs["base_servings"] = new_serv
        servings = new_serv
    elif field == "ing":
        ings = _hub().kitchen_ai.parse_recipe_ingredients_text(raw)
        if not ings:
            await message.answer(
                "Не удалось распознать ингредиенты. Напиши каждый с новой строки, например:\n"
                "<code>Тофу 300 г\nОвсяное молоко 250 мл</code>",
                reply_markup=cancel_kb,
                parse_mode="HTML",
            )
            return
        kwargs["ingredients"] = ings
    elif field == "steps":
        steps = [
            _STEP_PREFIX_RE.sub("", _WS_RE.sub(" ", ln).strip()).strip()
            for ln in raw.splitlines()
            if ln.strip()
        ]
        steps = [s for s in steps if s]
        if not steps:
            await message.answer("Напиши хотя бы 1 шаг приготовления.", reply_markup=cancel_kb)
            return
        kwargs["steps"] = steps
    else:
        await state.clear()
        await message.answer("Неизвестное поле редактирования.", reply_markup=kitchen_main_keyboard())
        return

    updated = await _hub().repo.update_user_recipe_fields(db, int(user["id"]), rid, **kwargs)
    await state.clear()
    if not updated:
        await message.answer("Не удалось обновить рецепт (возможно, нет прав автора).", reply_markup=kitchen_main_keyboard())
        return
    local_today = local_date_str(_hub().utc_now(), user.get("timezone") or "UTC")
    pantry = rows_to_dicts(await _hub().repo.list_active_fresh_pantry_items(db, user["id"], local_today))
    card_text, card_kb = _render_recipe_card_payload(
        updated, pantry, servings=servings, category=category, page=page, viewer_user_id=int(user["id"]), local_today=local_today
    )
    await message.answer(f"✅ Рецепт обновлён!\n\n{card_text}", reply_markup=card_kb, parse_mode="HTML")


async def user_recipe_delete_ask_cb(callback: types.CallbackQuery, db):
    parts = (callback.data or "").split(":")
    rid = parts[2] if len(parts) > 2 else ""
    servings = _safe_int(parts[3], 2) if len(parts) > 3 else 2
    category = parts[4] if len(parts) > 4 else "mine"
    page = _safe_int(parts[5], 0) if len(parts) > 5 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    rec, err = await _get_owned_user_recipe(db, user, rid)
    if err or not rec:
        await _safe_answer_callback(callback, err or "Рецепт не найден.", show_alert=True)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Да, удалить", callback_data=f"kitchen:ur_del_do:{rid}:{category}:{page}"),
            InlineKeyboardButton(text="❌ Отмена", callback_data=f"kitchen:cook_view:{rid}:{servings}:{category}:{page}"),
        ]
    ])
    await safe_edit(
        callback.message,
        f"🗑 <b>Удалить рецепт «{_h(rec.get('title'))}»?</b>\n"
        "Он исчезнет из «Моих рецептов» и из незакрытых слотов меню на 3 дня.",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await _safe_answer_callback(callback)


async def user_recipe_delete_do_cb(callback: types.CallbackQuery, db):
    parts = (callback.data or "").split(":")
    rid = parts[2] if len(parts) > 2 else ""
    category = parts[3] if len(parts) > 3 else "mine"
    page = _safe_int(parts[4], 0) if len(parts) > 4 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await _safe_answer_callback(callback, "Раздел рецептов скрыт в режиме «Ученик».", show_alert=True)
        return
    rec = await _hub().repo.get_user_recipe_by_key(db, int(user["id"]), rid)
    if rec and int(rec.get("owner_id") or 0) != int(user["id"]):
        await _safe_answer_callback(callback, "Редактировать и удалять может только автор рецепта.", show_alert=True)
        return
    deleted = await _hub().repo.delete_user_recipe_by_key(db, int(user["id"]), rid)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="⭐ Мои рецепты", callback_data=f"kitchen:recipes_cat:{category}:{page}"),
            InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main"),
        ]
    ])
    if deleted:
        await safe_edit(callback.message, "🗑 Рецепт удалён.", reply_markup=kb)
        await _safe_answer_callback(callback, "Удалено")
    else:
        await safe_edit(callback.message, "Рецепт уже удалён 👌", reply_markup=kb)
        await _safe_answer_callback(callback, "Уже удалён")


async def adapt_recipe_cb(callback: types.CallbackQuery, db):
    parts = (callback.data or "").split(":")
    rid = parts[2] if len(parts) > 2 else ""
    servings = _safe_int(parts[3], 2) if len(parts) > 3 else 2
    category = parts[4] if len(parts) > 4 else "all"
    page = _safe_int(parts[5], 0) if len(parts) > 5 else 0
    await _safe_answer_callback(callback, "Подбираю замены по холодильнику…")

    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    res = await _hub().kitchen_ai.adapt_recipe_to_pantry(db, user, rid, servings=servings)
    if not res.get("ok"):
        err = res.get("error")
        if err == "too_many_missing":
            miss_names = ", ".join(_h(m["name"]) for m in (res.get("missing") or [])[:6])
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=f"🛒 Докупить ({len(res.get('missing') or [])})", callback_data=f"kitchen:add_miss:{rid}:{servings}")],
                [InlineKeyboardButton(text="⬅️ Назад к рецепту", callback_data=f"kitchen:cook_view:{rid}:{servings}:{category}:{page}")],
            ])
            await safe_edit(
                callback.message,
                f"😕 Для этого рецепта не хватает слишком много базы ({miss_names}).\n"
                "Лучше добавить недостающее в покупки или выбрать другой рецепт.",
                reply_markup=kb,
                parse_mode="HTML",
            )
            return
        await safe_edit(
            callback.message,
            str(res.get("message") or "Не удалось подобрать замены."),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"kitchen:cook_view:{rid}:{servings}:{category}:{page}")]
            ]),
        )
        return

    if res.get("already_complete"):
        local_today = local_date_str(_hub().utc_now(), user.get("timezone") or "UTC")
        pantry = rows_to_dicts(await _hub().repo.list_active_fresh_pantry_items(db, user["id"], local_today))
        text, kb = _render_recipe_card_payload(
            res["orig_recipe"], pantry, servings=servings, category=category, page=page, viewer_user_id=int(user["id"]), local_today=local_today
        )
        await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
        return

    aid = secrets.token_hex(4)
    _store_adapted_recipe(int(user["id"]), aid, {
        "adapted_recipe": res["adapted_recipe"],
        "substitutions": res["substitutions"],
        "orig_rid": rid,
        "servings": servings,
        "category": category,
        "page": page,
    })

    orig_n = res["orig_nutrition"]
    new_n = res["adapted_nutrition"]
    lines = [
        f"✨ <b>Адаптация под твой холодильник:</b> {_h(res['orig_recipe'].get('title'))}",
        f"🔥 КБЖУ: ~{orig_n['kcal']} → <b>~{new_n['kcal']} ккал</b> "
        f"(Б {new_n['protein_g']:g}г / Ж {new_n['fat_g']:g}г / У {new_n['carbs_g']:g}г)\n",
        "<b>План по недостающим продуктам:</b>",
    ]
    for s in res["substitutions"]:
        act = s.get("action")
        reason = f" <i>({_h(s['reason'])})</i>" if s.get("reason") else ""
        if act == "replace" and s.get("replacement"):
            lines.append(f"• {_h(s['missing_name'])} → <b>{_h(s['replacement'])}</b>{reason}")
        elif act == "skip":
            lines.append(f"• {_h(s['missing_name'])} → <b>пропускаем</b>{reason}")
        else:
            lines.append(f"• {_h(s['missing_name'])} → ⚠️ нечем заменить дома")
    if res.get("note"):
        lines.append(f"\n💡 <i>{_h(res['note'])}</i>")

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Норм, готовлю так", callback_data=f"kitchen:adapt_apply:{aid}:{servings}:{category}:{page}")],
        [
            InlineKeyboardButton(text="🛒 Лучше докупить", callback_data=f"kitchen:add_miss:{rid}:{servings}"),
            InlineKeyboardButton(text="⬅️ Вернуть оригинал", callback_data=f"kitchen:cook_view:{rid}:{servings}:{category}:{page}"),
        ],
    ])
    await safe_edit(callback.message, "\n".join(lines), reply_markup=kb, parse_mode="HTML")


async def adapt_apply_cb(callback: types.CallbackQuery, db):
    parts = (callback.data or "").split(":")
    aid = parts[2] if len(parts) > 2 else ""
    servings = _safe_int(parts[3], 2) if len(parts) > 3 else 2
    category = parts[4] if len(parts) > 4 else "all"
    page = _safe_int(parts[5], 0) if len(parts) > 5 else 0

    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    stored = _get_adapted_recipe(int(user["id"]), aid)
    if not stored:
        await callback.answer("Адаптация устарела, подбери ещё раз в рецепте.", show_alert=True)
        return

    local_today = local_date_str(_hub().utc_now(), user.get("timezone") or "UTC")
    pantry = rows_to_dicts(await _hub().repo.list_active_fresh_pantry_items(db, user["id"], local_today))
    from services import inbox_service

    inbox_service.record_active_recipe_context(
        int(user["id"]),
        stored["adapted_recipe"],
        _hub().kitchen_ai.match_recipe_to_pantry(
            stored["adapted_recipe"], pantry, servings=servings, local_today=local_today
        ),
    )
    text, kb = _render_recipe_card_payload(
        stored["adapted_recipe"],
        pantry,
        servings=servings,
        category=category,
        page=page,
        adapted_id=aid,
        substitutions=stored.get("substitutions") or [],
        local_today=local_today,
    )
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await callback.answer("Рецепт адаптирован под холодильник ✅")
