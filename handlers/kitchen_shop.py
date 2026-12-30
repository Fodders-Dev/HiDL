from __future__ import annotations

from typing import Tuple

from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from handlers.kitchen_common import (
    ShoppingAddState,
    _cancel_fsm_keyboard,
    _get_meal_profile,
    _h,
    _hub,
    _is_cancel_text,
    _parse_amount_unit,
    _safe_answer_callback,
    _safe_int,
    _scope_switch_row,
    shopping_list_keyboard,
)
from keyboards.common import food_menu_keyboard, main_menu_keyboard
from utils.profile import is_student_mode
from utils.rows import rows_to_dicts
from utils.sender import safe_edit
from utils.time import format_time_local, local_date_str
from utils.user import ensure_user


# --- HANDLERS: MAIN ---
async def build_kitchen_home_payload(db, user: dict) -> Tuple[str, InlineKeyboardMarkup]:
    """Собрать главный экран кухни с кнопкой быстрого перехода к текущему приёму пищи по меню."""
    tz = str(user.get("timezone") or "UTC")
    now = _hub().utc_now()
    local_date = local_date_str(now, tz)
    try:
        local_hour = int(format_time_local(now, tz).split(":")[0])
    except Exception:
        local_hour = 12
    slot = _hub().kitchen_ai.infer_meal_slot(local_hour)

    await _hub().repo.archive_stale_meal_plans(db, int(user["id"]), local_date)
    planned_rows = rows_to_dicts(await _hub().repo.list_meal_plans_range(db, int(user["id"]), local_date, local_date))
    planned_rows = await _hub().kitchen_ai.filter_meal_plan_rows_for_user(db, int(user["id"]), planned_rows)
    uncooked = [r for r in planned_rows if r.get("status") != "cooked" and r.get("recipe_id")]
    pick = next((r for r in uncooked if r.get("meal_slot") == slot), uncooked[0] if uncooked else None)

    base_kb = food_menu_keyboard()
    rows = [list(r) for r in base_kb.inline_keyboard]
    if pick:
        p_slot = str(pick.get("meal_slot") or slot)
        slot_acc = {"breakfast": "завтрак", "lunch": "обед", "dinner": "ужин"}.get(p_slot, "приём пищи")
        slot_prep = {"breakfast": "завтрак", "lunch": "обед", "dinner": "ужин"}.get(p_slot, "сегодня")
        slot_icon = {"breakfast": "🥣", "lunch": "🍲", "dinner": "🍽"}.get(p_slot, "🍳")
        title = str(pick.get("title") or "Блюдо").strip()
        t_min = int(pick.get("time_minutes") or 15)
        rows.insert(
            0,
            [
                InlineKeyboardButton(
                    text=f"{slot_icon} Мой {slot_acc}: {title[:22]}",
                    callback_data=f"kitchen:cook_view:{pick['recipe_id']}:1:plan:0",
                )
            ],
        )
        text = (
            "🍽 <b>Умная кухня</b>\n"
            f"📅 <b>По твоему меню на {slot_prep} сегодня:</b> {_h(title)} · {t_min} мин\n"
            "<i>Нажми на кнопку с блюдом ниже, чтобы открыть рецепт, или выбери 1 из вариантов в «Что приготовить» / «ИИ-шефе».</i>"
        )
    else:
        text = (
            "🍽 <b>Умная кухня</b>\n"
            "• <b>📅 Меню на 3 дня</b> — твой готовый план завтрака, обеда и ужина\n"
            "• <b>🍳 Что приготовить сейчас? / ✨ ИИ-шеф</b> — подберут 3 варианта на выбор (выбираешь один)"
        )
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def kitchen_cmd(message: types.Message, db):
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    text, kb = await build_kitchen_home_payload(db, user)
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


async def kitchen_home(callback: types.CallbackQuery, db):
    await _safe_answer_callback(callback)
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    text, kb = await build_kitchen_home_payload(db, user)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")


# --- HANDLERS: SHOPPING LIST ---
async def _render_shoplist(callback: types.CallbackQuery, db, scope: str, page: int = 0) -> None:
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    rows = await _hub().repo.list_shopping_items(db, user["id"], scope=scope)
    items = rows_to_dicts(rows)
    text = "<b>🛒 Список покупок</b>\n"
    scope_label = "👥 общий" if scope != "personal" else "👤 личный"
    if not items:
        text += (
            "Пока пусто.\n"
            "Напиши в чат <code>купить молоко и хлеб</code> или добавь продукты кнопками ниже."
        )
    else:
        bought_cnt = sum(1 for i in items if i["is_bought"])
        text += f"{scope_label}\nВсего: {len(items)}, отмечено: {bought_cnt}"

    kb = shopping_list_keyboard(items, scope=scope, page=page)
    kb.inline_keyboard.insert(0, _scope_switch_row(scope))
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")


async def show_shoplist(callback: types.CallbackQuery, db):
    parts = (callback.data or "").split(":")
    scope = parts[2] if len(parts) > 2 else "household"
    page = _safe_int(parts[3], 0) if len(parts) > 3 else 0
    await _hub()._render_shoplist(callback, db, scope=scope, page=page)
    await callback.answer()


async def send_shoplist(message: types.Message, db) -> None:
    """Открыть список покупок из обычного сообщения (/shoplist или reply-кнопки)."""
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    if is_student_mode(user):
        await message.answer(
            "В режиме «Ученик» список покупок скрыт — фокус на учёбе и задачах.",
            reply_markup=main_menu_keyboard(user),
        )
        return
    rows = await _hub().repo.list_shopping_items(db, user["id"], scope="household")
    items = rows_to_dicts(rows)
    text = "<b>🛒 Список покупок</b>\n"
    if not items:
        text += (
            "Пока пусто.\n"
            "Напиши в чат <code>купить молоко и хлеб</code> или добавь продукты кнопками ниже."
        )
    else:
        bought_cnt = sum(1 for i in items if i["is_bought"])
        text += f"👥 общий\nВсего: {len(items)}, отмечено: {bought_cnt}"
    kb = shopping_list_keyboard(items, scope="household", page=0)
    kb.inline_keyboard.insert(0, _scope_switch_row("household"))
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


async def toggle_shop_item(callback: types.CallbackQuery, db):
    parts = callback.data.split(":")
    iid = int(parts[2])
    scope = parts[3] if len(parts) > 3 else "household"
    page = _safe_int(parts[4], 0) if len(parts) > 4 else 0
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    rows = await _hub().repo.list_shopping_items(db, user["id"], scope=scope)
    items = rows_to_dicts(rows)
    item = next((i for i in items if i["id"] == iid), None)
    if item:
        new_status = not item["is_bought"]
        await _hub().repo.mark_shopping_bought(db, user["id"], iid, new_status, scope=scope)
    await _hub()._render_shoplist(callback, db, scope=scope, page=page)
    await callback.answer()


async def del_shop_item(callback: types.CallbackQuery, db):
    parts = callback.data.split(":")
    iid = int(parts[2])
    scope = parts[3] if len(parts) > 3 else "household"
    page = _safe_int(parts[4], 0) if len(parts) > 4 else 0
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    await _hub().repo.delete_shopping_item(db, user["id"], iid, scope=scope)
    await _hub()._render_shoplist(callback, db, scope=scope, page=page)
    await callback.answer()


async def finish_shopping(callback: types.CallbackQuery, db):
    parts = (callback.data or "").split(":")
    scope = parts[2] if len(parts) > 2 else "household"
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    count = await _hub().repo.complete_shopping_trip(db, user["id"], scope=scope)
    await callback.answer(f"Перенесено продуктов: {count}", show_alert=True)
    await _hub()._render_shoplist(callback, db, scope=scope)


async def export_shoplist(callback: types.CallbackQuery, db):
    parts = (callback.data or "").split(":")
    scope = parts[2] if len(parts) > 2 else "household"
    await _safe_answer_callback(callback)
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    items = [
        r for r in rows_to_dicts(await _hub().repo.list_shopping_items(db, user["id"], scope=scope))
        if not r.get("is_bought")
    ]
    if not items:
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ К списку", callback_data=f"kitchen:shoplist:{scope}")],
        ])
        await safe_edit(callback.message, "В списке покупок сейчас нет активных позиций.", reply_markup=kb)
        return

    mapped = [
        {
            "name": str(i.get("item_name") or ""),
            "qty": float(i.get("quantity") or 1.0),
            "unit": str(i.get("unit") or "шт"),
        }
        for i in items
    ]
    scope_title = "Список покупок (личный)" if scope == "personal" else "Общий список покупок дома"
    exp = _hub().kitchen_ai.build_shopping_export(mapped, header=scope_title, preserve_explicit=True)
    plain = exp["plain_text"][:3600]
    text = (
        "📋 <b>Список для копирования</b>\n"
        "<i>Нажми на блок ниже, чтобы скопировать и вставить в доставку или ИИ:</i>\n\n"
        f"<pre>{_h(plain)}</pre>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="⬅️ К списку", callback_data=f"kitchen:shoplist:{scope}"),
            InlineKeyboardButton(text="📅 Меню на 3 дня", callback_data="kitchen:meal_plan"),
        ],
        [InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main")],
    ])
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")


async def kitchen_cancel_fsm(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await safe_edit(callback.message, "Отменила.", reply_markup=None)
    await callback.answer("Отменила.")


async def add_shop_start(callback: types.CallbackQuery, state: FSMContext):
    parts = (callback.data or "").split(":")
    scope = parts[2] if len(parts) > 2 else "household"
    await state.set_state(ShoppingAddState.name)
    await state.update_data(shop_scope=scope)
    await callback.message.answer("Что нужно купить? (Напиши название)", reply_markup=_cancel_fsm_keyboard())
    await callback.answer()


async def add_shop_name(message: types.Message, state: FSMContext):
    if _is_cancel_text(message.text):
        await state.clear()
        await message.answer("Отменила.", reply_markup=main_menu_keyboard())
        return
    await state.update_data(name=message.text.strip())
    await state.set_state(ShoppingAddState.amount)
    await message.answer("Сколько? (например '1 кг', '2 шт' или просто число)", reply_markup=_cancel_fsm_keyboard())


async def add_shop_amount(message: types.Message, state: FSMContext, db):
    if _is_cancel_text(message.text):
        await state.clear()
        await message.answer("Отменила.", reply_markup=main_menu_keyboard())
        return
    amount, unit = _parse_amount_unit(message.text)
    data = await state.get_data()
    user = await ensure_user(db, message.from_user.id, message.from_user.full_name)
    scope = data.get("shop_scope") or "household"
    await _hub().repo.create_shopping_item(db, user["id"], data["name"], amount, unit, scope=scope)
    await state.clear()
    await message.answer(f"✅ Добавлено: {data['name']} ({amount} {unit}) в список покупок.")
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🛒 К списку", callback_data=f"kitchen:shoplist:{scope}")]])
    await message.answer("Перейти к списку?", reply_markup=kb)


async def add_minimum_shoplist(callback: types.CallbackQuery, db):
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    profile = await _get_meal_profile(db, user["id"])

    if profile == "vegan":
        items = [
            ("овсянка", 500, "г"),
            ("рис", 1, "кг"),
            ("чечевица", 500, "г"),
            ("нут", 500, "г"),
            ("овощи (на салат)", 1, "набор"),
            ("фрукты", 1, "кг"),
            ("растительное масло", 1, "шт"),
            ("соевый соус", 1, "шт"),
        ]
    elif profile == "vegetarian":
        items = [
            ("овсянка", 500, "г"),
            ("рис", 1, "кг"),
            ("яйца", 10, "шт"),
            ("сыр", 200, "г"),
            ("йогурт", 2, "шт"),
            ("овощи (на салат)", 1, "набор"),
            ("фрукты", 1, "кг"),
            ("оливковое масло", 1, "шт"),
        ]
    else:
        items = [
            ("овсянка", 500, "г"),
            ("рис", 1, "кг"),
            ("яйца", 10, "шт"),
            ("курица/индейка", 700, "г"),
            ("овощи (на салат)", 1, "набор"),
            ("фрукты", 1, "кг"),
            ("масло", 1, "шт"),
            ("хлеб", 1, "шт"),
        ]

    for name, qty, unit in items:
        await _hub().repo.create_shopping_item(db, user["id"], name, qty, unit, category="минимум", scope="household")

    await callback.answer("Добавила базовый минимум 🛒", show_alert=True)
    await _hub()._render_shoplist(callback, db, scope="household")
