from __future__ import annotations

import datetime
from typing import Any, Dict, Optional, Tuple

from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from handlers.kitchen_common import (
    FridgeExpiryState,
    PantryAddState,
    PantryBulkState,
    _cancel_fsm_keyboard,
    _h,
    _hub,
    _is_cancel_text,
    _parse_amount_unit,
    _parse_expires,
    _safe_answer_callback,
    _safe_int,
    _short_pantry_label,
)
from keyboards.common import main_menu_keyboard
from utils.pantry import format_quantity, is_low
from utils.profile import is_student_mode
from utils.rows import rows_to_dicts
from utils.sender import safe_edit
from utils.time import format_date_display, local_date_str
from utils.user import ensure_user


# --- HANDLERS: FRIDGE (Legacy Pantry Logic Wrapper) ---
async def _build_fridge_payload(db, tg_user_id: int, tg_full_name: str) -> Tuple[str, InlineKeyboardMarkup]:
    user = await ensure_user(db, tg_user_id, tg_full_name)
    rows_all = await _hub().repo.list_pantry_items(db, user["id"])
    items = rows_to_dicts(rows_all)
    local_today = local_date_str(_hub().utc_now(), user.get("timezone") or "UTC")
    expired_cnt = sum(
        1 for i in items if i.get("expires_at") and str(i["expires_at"]) < local_today
    )

    text = "<b>❄️ Мой холодильник</b>\n"
    if not items:
        text += (
            "Пока пусто — нажми <b>«➕ Добавить»</b> или надиктуй в чат: "
            "<code>купил яйца, молоко, овсянку</code>.\n"
            "Можно также скинуть 1–4 скриншота корзины доставки, чтобы заполнить полки за 1 раз, "
            "или собрать базовый минимум кнопкой ниже."
        )
    else:
        cats = {}
        for i in items:
            c = i.get("category", "прочее")
            cats.setdefault(c, []).append(i)

        for c, c_items in cats.items():
            text += f"\n<b>{_h((c or '').capitalize())}</b>:\n"
            for i in c_items:
                low = " ⚠️" if is_low(i) else ""
                text += f"• {_h(i.get('name',''))} — {format_quantity(i['amount'], i['unit'])}{low}\n"

    kb_rows: list[list[InlineKeyboardButton]] = []
    audit_row: list[InlineKeyboardButton] = []
    if expired_cnt:
        audit_row.append(
            InlineKeyboardButton(
                text=f"🧹 Просрочка ({expired_cnt})",
                callback_data="kitchen:fridge_expired_triage:0",
            )
        )
    if items:
        audit_row.append(
            InlineKeyboardButton(
                text="🔄 Ревизия",
                callback_data="kitchen:fridge_audit:0",
            )
        )
    if audit_row:
        kb_rows.append(audit_row)
    kb_rows.extend([
        [
            InlineKeyboardButton(text="➕ Добавить", callback_data="kitchen:fridge_add"),
            InlineKeyboardButton(text="⚡ Списком", callback_data="kitchen:fridge_bulk"),
        ],
        [
            InlineKeyboardButton(text="⏰ Сроки", callback_data="kitchen:fridge_expiring"),
            InlineKeyboardButton(text="📅 Править дату", callback_data="kitchen:fridge_expiry_view"),
        ],
        [
            InlineKeyboardButton(text="🗑 Убрать продукт", callback_data="kitchen:fridge_del_view"),
            InlineKeyboardButton(text="🧺 База в покупки", callback_data="kitchen:shop_min:add"),
        ],
        [InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main")],
    ])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
    return text, kb


async def send_fridge(message: types.Message, db) -> None:
    """Открыть холодильник из обычного сообщения (/pantry)."""
    text, kb = await _build_fridge_payload(db, message.from_user.id, message.from_user.full_name)
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


async def fridge_view(callback: types.CallbackQuery, db):
    text, kb = await _build_fridge_payload(db, callback.from_user.id, callback.from_user.full_name)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


async def fridge_expiring_view(callback: types.CallbackQuery, db):
    """Показать скоропортящиеся и просроченные продукты с подбором блюд."""
    await _safe_answer_callback(callback)
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    tz = user.get("timezone") or "UTC"
    local_today = local_date_str(_hub().utc_now(), tz)
    wellness = await _hub().repo.get_wellness(db, int(user["id"]))
    window_days = int((dict(wellness) if wellness else {}).get("expiring_window_days", 5))
    soon, expired = await _hub().repo.pantry_expiring(db, int(user["id"]), local_today, window_days=window_days)
    soon_d = rows_to_dicts(soon)
    exp_d = rows_to_dicts(expired)

    lines = [f"⏰ <b>Сроки годности в холодильнике (окно {window_days} дн.)</b>"]
    if not soon_d and not exp_d:
        lines.append("\nСейчас нет скоропортящихся или просроченных продуктов с указанной датой 👌")
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🍳 Что приготовить?", callback_data="kitchen:quick_pick")],
            [InlineKeyboardButton(text="⬅️ Холодильник", callback_data="kitchen:fridge")],
        ])
        await safe_edit(callback.message, "\n".join(lines), reply_markup=kb, parse_mode="HTML")
        return

    if exp_d:
        lines.append("\n❌ <b>Просрочено:</b>")
        for it in exp_d[:10]:
            lines.append(f"• ❌ просрочено: {_h(it.get('name'))} — {format_quantity(it.get('amount'), it.get('unit'))} (до {it.get('expires_at')})")
    if soon_d:
        lines.append("\n⏳ <b>Скоро испортится:</b>")
        for it in soon_d[:10]:
            lines.append(f"• {_h(it.get('name'))} — {format_quantity(it.get('amount'), it.get('unit'))} (до {it.get('expires_at')})")

    sug = await _hub().kitchen_ai.suggest_meals_now(db, user, limit=3)
    rows: list[list[InlineKeyboardButton]] = []
    if exp_d:
        rows.append([
            InlineKeyboardButton(
                text=f"🧹 Убрать просроченное ({len(exp_d)})",
                callback_data="pantry:clean_expired",
            )
        ])
    if sug.get("items"):
        lines.append("\n🍳 <b>Что приготовить в первую очередь:</b>")
        for idx, item in enumerate(sug["items"][:3], 1):
            rec = item["recipe"]
            lines.append(f"{idx}. <b>{_h(rec.get('title'))}</b> · {int(rec.get('time_minutes') or 15)} мин")
            rows.append([
                InlineKeyboardButton(
                    text=f"🍳 {idx}. {str(rec.get('title') or 'Рецепт')[:34]}",
                    callback_data=f"kitchen:cook_view:{rec['id']}:2:all:0",
                )
            ])
    rows.append([InlineKeyboardButton(text="⬅️ Холодильник", callback_data="kitchen:fridge")])
    await safe_edit(callback.message, "\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML")


async def fridge_clean_expired(callback: types.CallbackQuery, db):
    """Удалить из холодильника только уже просроченные позиции."""
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    tz = user.get("timezone") or "UTC"
    local_today = local_date_str(_hub().utc_now(), tz)
    _, expired = await _hub().repo.pantry_expiring(db, int(user["id"]), local_today, window_days=5)
    exp_d = rows_to_dicts(expired)
    removed = 0
    for it in exp_d:
        if it.get("id") is not None:
            await _hub().repo.delete_pantry_item(db, int(user["id"]), int(it["id"]))
            removed += 1
    await _safe_answer_callback(
        callback,
        f"🧹 Убрала просроченное ({removed} шт.)" if removed else "Просроченных продуктов не найдено.",
    )
    text, kb = await _build_fridge_payload(db, callback.from_user.id, callback.from_user.full_name)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")


async def _build_expired_triage_payload(db, user: Dict[str, Any], *, page: int = 0) -> Tuple[str, InlineKeyboardMarkup]:
    local_today = local_date_str(_hub().utc_now(), user.get("timezone") or "UTC")
    _, expired_rows = await _hub().repo.pantry_expiring(db, int(user["id"]), local_today, window_days=3)
    exp_items = rows_to_dicts(expired_rows)
    if not exp_items:
        return (
            "🧹 <b>Разбор просрочки</b>\n\nПросроченных продуктов больше нет! Всё чисто 👌",
            InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="⬅️ Холодильник", callback_data="kitchen:fridge")]]
            ),
        )
    per_page = 5
    max_page = max(0, (len(exp_items) - 1) // per_page)
    eff_page = max(0, min(int(page or 0), max_page))
    chunk = exp_items[eff_page * per_page : (eff_page + 1) * per_page]

    lines = [f"🧹 <b>Разбор просрочки ({len(exp_items)} шт.)</b>\nВыбери действие по каждой позиции:"]
    kb_rows: list[list[InlineKeyboardButton]] = []
    for idx, it in enumerate(chunk, 1):
        pid = int(it["id"])
        name = str(it.get("name") or "Продукт")
        qty = format_quantity(it.get("amount"), it.get("unit"))
        exp_disp = format_date_display(str(it.get("expires_at") or ""))
        lines.append(f"{idx}. <b>{_h(name)}</b> ({qty}, до {exp_disp})")
        short = _short_pantry_label(name, 14)
        kb_rows.append([
            InlineKeyboardButton(text=f"🗑 {short}", callback_data=f"kitchen:exp_drop:{pid}:{eff_page}"),
            InlineKeyboardButton(text="🍽 Съел", callback_data=f"kitchen:exp_used:{pid}:{eff_page}"),
            InlineKeyboardButton(text="📅 +7 дн.", callback_data=f"kitchen:exp_ext:{pid}:7:{eff_page}"),
        ])
    if max_page > 0:
        nav: list[InlineKeyboardButton] = []
        if eff_page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"kitchen:fridge_expired_triage:{eff_page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{eff_page + 1}/{max_page + 1}", callback_data="kitchen:noop"))
        if eff_page < max_page:
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"kitchen:fridge_expired_triage:{eff_page + 1}"))
        kb_rows.append(nav)
    kb_rows.append([
        InlineKeyboardButton(text="🗑 Списать всю просрочку", callback_data="kitchen:exp_clear_ask"),
        InlineKeyboardButton(text="⬅️ Холодильник", callback_data="kitchen:fridge"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)


async def fridge_expired_triage_cb(callback: types.CallbackQuery, db):
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.answer("Раздел кухни скрыт в режиме «Ученик».", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    page = _safe_int(parts[2], 0) if len(parts) > 2 else 0
    text, kb = await _build_expired_triage_payload(db, user, page=page)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await _safe_answer_callback(callback)


async def _find_user_pantry_item(db, user_id: int, pid: int) -> Optional[Dict[str, Any]]:
    if pid <= 0:
        return None
    items = rows_to_dicts(await _hub().repo.list_pantry_items(db, int(user_id)))
    return next((it for it in items if int(it.get("id") or 0) == int(pid)), None)


async def _build_fridge_audit_payload(
    db, user: Dict[str, Any], page: int = 0
) -> Tuple[str, InlineKeyboardMarkup]:
    items = rows_to_dicts(await _hub().repo.list_pantry_items(db, int(user["id"])))
    items.sort(key=lambda x: (str(x.get("updated_at") or ""), int(x.get("id") or 0)))
    if not items:
        return (
            "🔄 <b>Ревизия холодильника</b>\n\nХолодильник сейчас пуст — проверять нечего.",
            InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="⬅️ Холодильник", callback_data="kitchen:fridge")]]
            ),
        )
    per_page = 4
    total = len(items)
    max_page = max(0, (total - 1) // per_page)
    eff_page = max(0, min(int(page), max_page))
    chunk = items[eff_page * per_page : (eff_page + 1) * per_page]

    lines = [
        f"🔄 <b>Ревизия холодильника ({total})</b>",
        f"<i>Сверху самые давно не проверявшиеся позиции (стр. {eff_page + 1}/{max_page + 1}):</i>",
        "",
    ]
    kb_rows: list[list[InlineKeyboardButton]] = []
    for it in chunk:
        pid = int(it["id"])
        name = str(it.get("name") or "Продукт").strip()
        qty = format_quantity(it.get("amount"), it.get("unit") or "шт")
        lines.append(f"• <b>{_h(name)}</b> — {qty}")
        short_n = name[:18] + ("…" if len(name) > 18 else "")
        kb_rows.append([
            InlineKeyboardButton(text=f"✅ Есть: {short_n}", callback_data=f"kitchen:audit_ok:{pid}:{eff_page}"),
            InlineKeyboardButton(text="🗑 Нет", callback_data=f"kitchen:audit_empty:{pid}:{eff_page}"),
        ])

    if max_page > 0:
        nav: list[InlineKeyboardButton] = []
        if eff_page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"kitchen:fridge_audit:{eff_page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{eff_page + 1}/{max_page + 1}", callback_data="kitchen:noop"))
        if eff_page < max_page:
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"kitchen:fridge_audit:{eff_page + 1}"))
        kb_rows.append(nav)

    kb_rows.append([
        InlineKeyboardButton(text="✅ Всё актуально", callback_data="kitchen:audit_all_ok"),
        InlineKeyboardButton(text="⬅️ Холодильник", callback_data="kitchen:fridge"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)


async def fridge_audit_cb(callback: types.CallbackQuery, db):
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.answer("Раздел кухни скрыт в режиме «Ученик».", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    page = _safe_int(parts[2], 0) if len(parts) > 2 else 0
    text, kb = await _build_fridge_audit_payload(db, user, page=page)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await _safe_answer_callback(callback)


async def fridge_audit_ok_cb(callback: types.CallbackQuery, db):
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.answer("Раздел кухни скрыт в режиме «Ученик».", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    pid = _safe_int(parts[2], 0) if len(parts) > 2 else 0
    page = _safe_int(parts[3], 0) if len(parts) > 3 else 0
    ok = await _hub().repo.touch_pantry_item(db, int(user["id"]), pid)
    await _safe_answer_callback(callback, "✅ Отмечено актуальным" if ok else "Позиция не найдена")
    text, kb = await _build_fridge_audit_payload(db, user, page=page)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")


async def fridge_audit_empty_cb(callback: types.CallbackQuery, db):
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.answer("Раздел кухни скрыт в режиме «Ученик».", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    pid = _safe_int(parts[2], 0) if len(parts) > 2 else 0
    page = _safe_int(parts[3], 0) if len(parts) > 3 else 0
    item = await _find_user_pantry_item(db, int(user["id"]), pid)
    if not item:
        await _safe_answer_callback(callback, "Позиция уже убрана.")
    else:
        await _hub().repo.delete_pantry_item(db, int(user["id"]), pid)
        await _safe_answer_callback(callback, f"🗑 Убрала: {item['name']}")
    text, kb = await _build_fridge_audit_payload(db, user, page=page)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")


async def fridge_audit_all_ok_cb(callback: types.CallbackQuery, db):
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.answer("Раздел кухни скрыт в режиме «Ученик».", show_alert=True)
        return
    cnt = await _hub().repo.touch_all_pantry_items(db, int(user["id"]))
    await _safe_answer_callback(callback, f"✅ Обновила актуальность ({cnt})")
    text, kb = await _build_fridge_payload(db, callback.from_user.id, callback.from_user.full_name)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")


async def fridge_expired_remove_one_cb(callback: types.CallbackQuery, db):
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.answer("Раздел кухни скрыт в режиме «Ученик».", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    action = parts[1]
    pid = _safe_int(parts[2], 0) if len(parts) > 2 else 0
    page = _safe_int(parts[3], 0) if len(parts) > 3 else 0
    item = await _find_user_pantry_item(db, int(user["id"]), pid)
    if not item:
        await callback.answer("Позиция уже списана.")
    else:
        await _hub().repo.delete_pantry_item(db, int(user["id"]), pid)
        note = "🍽 Отметила использованным" if action == "exp_used" else "🗑 Списала"
        await _safe_answer_callback(callback, f"{note}: {item['name']}")
    text, kb = await _build_expired_triage_payload(db, user, page=page)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")


async def fridge_expired_extend_cb(callback: types.CallbackQuery, db):
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.answer("Раздел кухни скрыт в режиме «Ученик».", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    pid = _safe_int(parts[2], 0) if len(parts) > 2 else 0
    days = max(1, min(365, _safe_int(parts[3], 7) if len(parts) > 3 else 7))
    page = _safe_int(parts[4], 0) if len(parts) > 4 else 0
    item = await _find_user_pantry_item(db, int(user["id"]), pid)
    if not item:
        await callback.answer("Позиция не найдена.")
    else:
        local_today = local_date_str(_hub().utc_now(), user.get("timezone") or "UTC")
        new_exp = (datetime.date.fromisoformat(local_today) + datetime.timedelta(days=days)).isoformat()
        await _hub().repo.update_pantry_item(db, int(user["id"]), pid, expires_at=new_exp)
        await _safe_answer_callback(callback, f"📅 Продлила «{item['name']}» до {format_date_display(new_exp)}")
    text, kb = await _build_expired_triage_payload(db, user, page=page)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")


async def fridge_expired_clear_ask_cb(callback: types.CallbackQuery, db):
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.answer("Раздел кухни скрыт в режиме «Ученик».", show_alert=True)
        return
    local_today = local_date_str(_hub().utc_now(), user.get("timezone") or "UTC")
    _, expired_rows = await _hub().repo.pantry_expiring(db, int(user["id"]), local_today, window_days=3)
    cnt = len(expired_rows)
    if not cnt:
        text, kb = await _build_expired_triage_payload(db, user, page=0)
        await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
        await _safe_answer_callback(callback)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"✅ Да, списать ({cnt})", callback_data="kitchen:exp_clear_do")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="kitchen:fridge_expired_triage:0")],
    ])
    await safe_edit(
        callback.message,
        f"Списать все просроченные продукты ({cnt} шт.) из общего холодильника?",
        reply_markup=kb,
    )
    await _safe_answer_callback(callback)


async def fridge_expired_clear_do_cb(callback: types.CallbackQuery, db):
    await fridge_clean_expired(callback, db)


async def fridge_delete_menu(callback: types.CallbackQuery, db):
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    rows_all = await _hub().repo.list_pantry_items(db, user["id"])
    items = rows_to_dicts(rows_all)
    if not items:
        await callback.answer("Тут пусто.", show_alert=True)
        await fridge_view(callback, db)
        return

    rows: list[list[InlineKeyboardButton]] = []
    for item in items[:40]:
        label = f"🗑 {item['name']} ({format_quantity(item.get('amount'), item.get('unit'))})"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"kitchen:fridge_del:{item['id']}")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="kitchen:fridge")])
    await safe_edit(
        callback.message,
        "<b>Удалить продукт</b>\nВыбери, что убрать из холодильника:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await callback.answer()


async def fridge_delete_item(callback: types.CallbackQuery, db):
    item_id = int(callback.data.split(":")[2])
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    await _hub().repo.delete_pantry_item(db, user["id"], item_id)
    await callback.answer("Убрала")
    await fridge_view(callback, db)


async def _render_fridge_expiry_list(target_msg: types.Message, db, user: Dict[str, Any], *, edit: bool = True) -> None:
    items = rows_to_dicts(await _hub().repo.list_pantry_items(db, int(user["id"])))
    if not items:
        text, kb = await _build_fridge_payload(db, int(user["telegram_id"]), str(user.get("name") or "Друг"))
        if edit:
            await safe_edit(target_msg, text, reply_markup=kb, parse_mode="HTML")
        else:
            await target_msg.answer(text, reply_markup=kb, parse_mode="HTML")
        return
    rows: list[list[InlineKeyboardButton]] = []
    for item in items[:30]:
        exp = str(item.get("expires_at") or "").strip()
        exp_lbl = f"до {format_date_display(exp)[:5]}" if exp else "без срока"
        label = f"📅 {str(item.get('name') or '')[:22]} · {exp_lbl}"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"kitchen:fridge_exp_item:{item['id']}")])
    rows.append([InlineKeyboardButton(text="⬅️ Холодильник", callback_data="kitchen:fridge")])
    msg_txt = "📅 <b>Править срок годности</b>\nВыбери продукт:"
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    if edit:
        await safe_edit(target_msg, msg_txt, reply_markup=kb, parse_mode="HTML")
    else:
        await target_msg.answer(msg_txt, reply_markup=kb, parse_mode="HTML")


async def fridge_expiry_menu(callback: types.CallbackQuery, state: FSMContext, db):
    await state.clear()
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await _safe_answer_callback(callback, "В режиме «Ученик» холодильник скрыт.", show_alert=True)
        return
    items = rows_to_dicts(await _hub().repo.list_pantry_items(db, int(user["id"])))
    if not items:
        await _safe_answer_callback(callback, "В холодильнике пусто.", show_alert=True)
        await fridge_view(callback, db)
        return
    await _safe_answer_callback(callback)
    await _render_fridge_expiry_list(callback.message, db, user, edit=True)


async def fridge_expiry_item_card(callback: types.CallbackQuery, db):
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await _safe_answer_callback(callback, "В режиме «Ученик» холодильник скрыт.", show_alert=True)
        return
    item_id = _safe_int(callback.data.split(":")[2], 0)
    items = rows_to_dicts(await _hub().repo.list_pantry_items(db, int(user["id"])))
    item = next((i for i in items if int(i.get("id") or 0) == item_id), None)
    if not item:
        await _safe_answer_callback(callback, "Продукт не найден.", show_alert=True)
        await _render_fridge_expiry_list(callback.message, db, user, edit=True)
        return
    exp = str(item.get("expires_at") or "").strip()
    exp_s = format_date_display(exp) if exp else "не задан"
    await _safe_answer_callback(callback)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="+3 дня", callback_data=f"kitchen:fridge_exp_set:{item_id}:3"),
            InlineKeyboardButton(text="+7 дней", callback_data=f"kitchen:fridge_exp_set:{item_id}:7"),
            InlineKeyboardButton(text="+14 дней", callback_data=f"kitchen:fridge_exp_set:{item_id}:14"),
        ],
        [
            InlineKeyboardButton(text="✏️ Своя дата", callback_data=f"kitchen:fridge_exp_custom:{item_id}"),
            InlineKeyboardButton(text="🗑 Убрать срок", callback_data=f"kitchen:fridge_exp_set:{item_id}:clear"),
        ],
        [InlineKeyboardButton(text="⬅️ К продуктам", callback_data="kitchen:fridge_expiry_view")],
    ])
    await safe_edit(
        callback.message,
        f"📅 <b>{_h(item.get('name'))}</b> ({format_quantity(item.get('amount'), item.get('unit'))})\nТекущий срок годности: <b>{_h(exp_s)}</b>",
        reply_markup=kb,
        parse_mode="HTML",
    )


async def fridge_expiry_quick_set(callback: types.CallbackQuery, db):
    parts = callback.data.split(":")
    item_id = _safe_int(parts[2], 0)
    mode = parts[3] if len(parts) > 3 else ""
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await _safe_answer_callback(callback, "В режиме «Ученик» холодильник скрыт.", show_alert=True)
        return
    if mode == "clear":
        await _hub().repo.update_pantry_item(db, int(user["id"]), item_id, clear_expires=True)
        await _safe_answer_callback(callback, "Срок убран")
    else:
        days_delta = max(1, _safe_int(mode, 7))
        tz = user.get("timezone") or "UTC"
        base_d = datetime.date.fromisoformat(local_date_str(_hub().utc_now(), tz))
        new_exp = (base_d + datetime.timedelta(days=days_delta)).isoformat()
        await _hub().repo.update_pantry_item(db, int(user["id"]), item_id, expires_at=new_exp)
        await _safe_answer_callback(callback, f"Обновила срок до {format_date_display(new_exp)}")
    await _render_fridge_expiry_list(callback.message, db, user, edit=True)


async def fridge_expiry_custom_start(callback: types.CallbackQuery, state: FSMContext, db):
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await _safe_answer_callback(callback, "В режиме «Ученик» холодильник скрыт.", show_alert=True)
        return
    item_id = _safe_int(callback.data.split(":")[2], 0)
    await state.set_state(FridgeExpiryState.waiting_date)
    await state.update_data(expiry_item_id=item_id)
    await _safe_answer_callback(callback)
    await callback.message.answer(
        "Введи новую дату срока годности в формате <code>ДД.ММ.ГГГГ</code>, <code>ДД.ММ</code> или <code>ГГГГ-ММ-ДД</code> (или <code>нет</code>, чтобы очистить):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Отмена", callback_data="kitchen:fridge_expiry_view")]
        ]),
        parse_mode="HTML",
    )


async def fridge_expiry_custom_input(message: types.Message, state: FSMContext, db):
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    raw = (message.text or "").strip()
    data = await state.get_data()
    item_id = _safe_int(data.get("expiry_item_id"), 0)
    if not item_id:
        await state.clear()
        await send_fridge(message, db)
        return
    parsed_date, err = _parse_expires(raw)
    if err:
        await message.answer(f"Не распознала дату ({err}). Попробуй например <code>15.12.2026</code>.", parse_mode="HTML")
        return
    if parsed_date is None:
        await _hub().repo.update_pantry_item(db, int(user["id"]), item_id, clear_expires=True)
        note = "Срок годности убран."
    else:
        await _hub().repo.update_pantry_item(db, int(user["id"]), item_id, expires_at=parsed_date)
        note = f"✅ Новый срок годности: <b>{format_date_display(parsed_date)}</b>"
    await state.clear()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📅 К срокам", callback_data="kitchen:fridge_expiry_view"),
            InlineKeyboardButton(text="❄️ Холодильник", callback_data="kitchen:fridge"),
        ]
    ])
    await message.answer(note, reply_markup=kb, parse_mode="HTML")


async def _finish_bulk_pantry_message(message: types.Message, state: FSMContext, db, raw_text: str) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    res = await _hub().kitchen_ai.bulk_add_pantry_items(db, user["id"], raw_text)
    await state.clear()
    added = res["added"]
    synced = res["synced_shopping"]
    if not added:
        await message.answer("Не смогла разобрать продукты — напиши через запятую, например: тофу 300 г, гречка, огурцы.")
        return
    lines = [f"🧊 <b>Добавила в холодильник ({len(added)}):</b>"]
    for item in added:
        lines.append(f"• {_h(item['name'])} ({format_quantity(item['amount'], item['unit'])})")
    if synced:
        lines.append(f"\n🗑 Вычеркнула из покупок: {_h(', '.join(synced))}")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="❄️ Холодильник", callback_data="kitchen:fridge"),
            InlineKeyboardButton(text="🍳 Что приготовить?", callback_data="kitchen:quick_pick"),
        ]
    ])
    await message.answer("\n".join(lines), reply_markup=kb, parse_mode="HTML")


async def fridge_bulk_start(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(PantryBulkState.text)
    await callback.message.answer(
        "Пришли продукты одним списком через запятую или с новой строки.\n"
        "Например: <code>Тофу 300 г, гречка 1 кг, огурцы</code>",
        reply_markup=_cancel_fsm_keyboard(),
        parse_mode="HTML",
    )
    await callback.answer()


async def fridge_bulk_handler(message: types.Message, state: FSMContext, db):
    if _is_cancel_text(message.text):
        await state.clear()
        await message.answer("Отменила.", reply_markup=main_menu_keyboard())
        return
    await _finish_bulk_pantry_message(message, state, db, message.text or "")


async def fridge_add_start(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(PantryAddState.name)
    await callback.message.answer(
        "Напиши название продукта (или сразу список через запятую, например «Тофу 300 г, гречка»):",
        reply_markup=_cancel_fsm_keyboard(),
    )
    await callback.answer()


async def fridge_add_name_handler(message: types.Message, state: FSMContext, db):
    if _is_cancel_text(message.text):
        await state.clear()
        await message.answer("Отменила.", reply_markup=main_menu_keyboard())
        return
    txt = (message.text or "").strip()
    if any(sep in txt for sep in (",", ";", "\n")):
        await _finish_bulk_pantry_message(message, state, db, txt)
        return
    await state.update_data(name=txt)
    await state.set_state(PantryAddState.amount)
    await message.answer("Сколько? (например '1 кг')", reply_markup=_cancel_fsm_keyboard())


async def fridge_add_amount_handler(message: types.Message, state: FSMContext):
    if _is_cancel_text(message.text):
        await state.clear()
        await message.answer("Отменила.", reply_markup=main_menu_keyboard())
        return
    amt, unit = _parse_amount_unit(message.text)
    await state.update_data(amount=amt, unit=unit)
    await state.set_state(PantryAddState.category)

    cats = ["крупы", "молочка", "овощи", "фрукты", "мясо/рыба", "прочее"]
    rows = [[InlineKeyboardButton(text=c.capitalize(), callback_data=f"kitchen:cat:{c}") for c in cats[i:i+2]] for i in range(0, len(cats), 2)]
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    await message.answer("Выбери категорию:", reply_markup=kb)


async def fridge_save(callback: types.CallbackQuery, state: FSMContext, db):
    cat = callback.data.split(":")[2]
    data = await state.get_data()
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)

    await _hub().repo.upsert_pantry_item_merged(
        db, user["id"], data["name"], data["amount"], data["unit"], None, cat
    )
    await state.clear()
    await callback.answer("Сохранено!")
    await fridge_view(callback, db)
