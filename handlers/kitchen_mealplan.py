from __future__ import annotations

import datetime
from typing import Any, Dict, Tuple

from aiogram import types
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from handlers.kitchen_common import (
    _diet_label,
    _h,
    _hub,
    _safe_answer_callback,
    _safe_int,
)
from utils.profile import is_student_mode
from utils.sender import safe_edit
from utils.time import format_date_display, local_date_str
from utils.user import ensure_user

# --- HANDLERS: 3-4 DAY MEAL PLAN ---
_WEEKDAY_SHORT = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")


def _format_plan_day_header(plan_date: str, start_date: str) -> str:
    try:
        dt = datetime.date.fromisoformat(plan_date)
        base = datetime.date.fromisoformat(start_date)
        diff = (dt - base).days
        wd = _WEEKDAY_SHORT[dt.weekday()]
        dd = format_date_display(plan_date)
        if diff == 0:
            return f"Сегодня ({wd}, {dd})"
        if diff == 1:
            return f"Завтра ({wd}, {dd})"
        return f"{wd}, {dd}"
    except Exception:
        return plan_date


def _render_meal_plan_payload(plan_data: dict) -> Tuple[str, InlineKeyboardMarkup]:
    days = int(plan_data.get("days") or 3)
    profile = str(plan_data.get("meal_profile") or "omnivore")
    start_date = str(plan_data.get("start_date") or "")
    items = list(plan_data.get("items") or [])
    missing = list(plan_data.get("missing_shopping") or [])
    targets = plan_data.get("nutrition_targets") or None
    daily_summary = plan_data.get("daily_summary") or {}
    show_kbju = bool(targets and not targets.get("mindful_mode"))

    header_goal = (
        f" · цель ~<b>{int(targets['kcal'])} ккал · Б {int(targets['protein_g'])}г</b>"
        if show_kbju
        else ""
    )
    lines = [
        f"📅 <b>Меню на {days} дн.</b> · {_diet_label(profile)}{header_goal}",
    ]
    if plan_data.get("is_stale"):
        lines.append("⚠️ <i>Меню собрано раньше или неполное — жми «🔄 Пересобрать меню» ниже.</i>")
    by_date: dict[str, list[dict]] = {}
    for it in items:
        by_date.setdefault(str(it.get("plan_date") or ""), []).append(it)

    slot_icons = {"breakfast": "🥣", "lunch": "🍲", "dinner": "🍽"}
    slot_names = {"breakfast": "Завтрак", "lunch": "Обед", "dinner": "Ужин"}

    for d_str in sorted(by_date.keys()):
        lines.append(f"\n<b>{_h(_format_plan_day_header(d_str, start_date))}</b>")
        for slot in by_date[d_str]:
            ms = str(slot.get("meal_slot") or "lunch")
            icon = "✅" if slot.get("status") == "cooked" else slot_icons.get(ms, "🍽")
            s_lbl = slot_names.get(ms, ms)
            t_min = int(slot.get("time_minutes") or 20)
            est_k = int(slot.get("est_kcal") or 0)
            est_p = int(round(float(slot.get("est_protein_g") or 0)))
            kbju_note = f" · ~{est_k} ккал, Б {est_p}г" if (show_kbju and est_k > 0) else ""
            miss_n = int(slot.get("missing_count") or 0)
            miss_note = f" · ⚠️ нет {miss_n} прод." if (miss_n > 0 and d_str == start_date and slot.get("status") != "cooked") else ""
            prep_note = " · ⏳ заранее" if (slot.get("prep_warning") and slot.get("status") != "cooked") else ""
            lines.append(f"{icon} {s_lbl}: <b>{_h(slot.get('title'))}</b> · {t_min} мин{kbju_note}{miss_note}{prep_note}")
        if show_kbju and d_str in daily_summary:
            ds = daily_summary[d_str]
            p_gap = int(ds.get("target_protein_g") or 0) - int(ds.get("protein_g") or 0)
            gap_note = f", +перекус/протеин ~{p_gap} г Б" if p_gap >= 25 else ""
            lines.append(
                f"   ↳ <i>Итого за день: ~{int(ds['kcal'])}/{int(ds['target_kcal'])} ккал · "
                f"Б ~{int(ds['protein_g'])}/{int(ds['target_protein_g'])} г{gap_note}</i>"
            )

    if missing:
        preview = ", ".join(_h(m["name"]) for m in missing[:7])
        extra = f" и ещё {len(missing) - 7}" if len(missing) > 7 else ""
        lines.append(f"\n🛒 <b>Недостающие продукты ({len(missing)}):</b> {preview}{extra}")
    else:
        lines.append("\n✅ <b>Всё нужное для этого меню уже есть дома или в покупках!</b>")

    kb_rows: list[list[InlineKeyboardButton]] = []
    today_slots = [
        s for s in by_date.get(start_date, [])
        if s.get("status") != "cooked" and s.get("recipe_id")
    ]
    if today_slots:
        cook_row = [
            InlineKeyboardButton(
                text=f"{slot_icons.get(str(s.get('meal_slot')), '🍳')} {slot_names.get(str(s.get('meal_slot')), 'Готовить')}",
                callback_data=f"kitchen:cook_view:{s['recipe_id']}:1:plan:0",
            )
            for s in today_slots[:3]
        ]
        kb_rows.append(cook_row)

    if missing:
        kb_rows.append([
            InlineKeyboardButton(
                text=f"🛒 Докупить ({len(missing)})",
                callback_data=f"kitchen:meal_plan:shop:{days}",
            ),
            InlineKeyboardButton(
                text="📋 Список для доставки",
                callback_data=f"kitchen:meal_plan:export:{days}",
            ),
        ])
    else:
        kb_rows.append([
            InlineKeyboardButton(
                text="📋 Экспорт списка покупок",
                callback_data="kitchen:shop_export:household",
            )
        ])
    other_days = 4 if days == 3 else 3
    if any(s.get("status") != "cooked" for s in items):
        kb_rows.append([
            InlineKeyboardButton(text="✏️ Сменить / убрать блюдо", callback_data=f"kitchen:meal_plan:edit:{days}")
        ])
    kb_rows.append([
        InlineKeyboardButton(text="🔄 Пересобрать меню", callback_data=f"kitchen:meal_plan:gen:{days}"),
        InlineKeyboardButton(text=f"📅 На {other_days} дня", callback_data=f"kitchen:meal_plan:days:{other_days}"),
    ])
    kb_rows.append([
        InlineKeyboardButton(text="🍳 Приготовить сейчас", callback_data="kitchen:quick_pick"),
        InlineKeyboardButton(text="❄️ Холодильник", callback_data="kitchen:fridge"),
    ])
    kb_rows.append([InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)


async def mealplan_cmd(message: types.Message, db):
    parts = (message.text or "").split()
    days = 4 if len(parts) > 1 and parts[1].strip() == "4" else 3
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    plan_data = await _hub().kitchen_ai.get_meal_plan_view(db, user, days=days, auto_generate=True)
    text, kb = _render_meal_plan_payload(plan_data)
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


async def _handle_mealplan_edit(
    callback: types.CallbackQuery,
    db,
    user: Dict[str, Any],
    *,
    start_date: str,
    end_date: str,
    days: int,
) -> None:
    await _hub().repo.archive_stale_meal_plans(db, int(user["id"]), start_date)
    plan_rows = await _hub().repo.list_meal_plans_range(db, user["id"], start_date, end_date)
    plan_rows = await _hub().kitchen_ai.filter_meal_plan_rows_for_user(db, int(user["id"]), plan_rows)
    planned = [r for r in plan_rows if r.get("status") != "cooked"]
    if not planned:
        await safe_edit(
            callback.message,
            "Сейчас нет запланированных слотов для замены или удаления.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔄 Пересобрать меню", callback_data=f"kitchen:meal_plan:gen:{days}")],
                [InlineKeyboardButton(text="⬅️ К меню", callback_data=f"kitchen:meal_plan:view:{days}")],
            ]),
        )
        return
    slot_names = {"breakfast": "Завтрак", "lunch": "Обед", "dinner": "Ужин"}
    rows_ed: list[list[InlineKeyboardButton]] = []
    for s in planned[:12]:
        d_disp = format_date_display(str(s.get("plan_date") or ""))[:5]
        ms_lbl = slot_names.get(str(s.get("meal_slot") or ""), "Приём")
        title_short = str(s.get("title") or "Блюдо")[:20]
        sid = int(s["id"])
        rows_ed.append([
            InlineKeyboardButton(
                text=f"🔄 {d_disp} {ms_lbl}: {title_short}",
                callback_data=f"kitchen:meal_plan:swap:{sid}:{days}",
            ),
            InlineKeyboardButton(
                text="🗑",
                callback_data=f"kitchen:meal_plan:drop:{sid}:{days}",
            ),
        ])
    rows_ed.append([InlineKeyboardButton(text="⬅️ К меню", callback_data=f"kitchen:meal_plan:view:{days}")])
    await safe_edit(
        callback.message,
        "✏️ <b>Сменить или убрать блюдо</b>\nНажми на блюдо, чтобы подобрать замену под холодильник, или 🗑 чтобы убрать слот:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows_ed),
        parse_mode="HTML",
    )


async def _handle_mealplan_swap(
    callback: types.CallbackQuery,
    db,
    user: Dict[str, Any],
    *,
    slot_id: int,
    days: int,
) -> None:
    sw = await _hub().kitchen_ai.swap_meal_plan_slot(db, user, slot_id)
    if not sw.get("ok"):
        err = sw.get("error")
        msg = "Слот не найден." if err == "not_found" else "Нет других подходящих рецептов под профиль."
        await _safe_answer_callback(callback, msg, show_alert=True)
    else:
        new_t = str((sw.get("new_slot") or {}).get("title") or "новое блюдо")
        await _safe_answer_callback(callback, f"🔄 Заменила на «{new_t[:36]}»")
    plan_data = await _hub().kitchen_ai.get_meal_plan_view(db, user, days=days, auto_generate=False)
    text, kb = _render_meal_plan_payload(plan_data)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")


async def _handle_mealplan_drop(
    callback: types.CallbackQuery,
    db,
    user: Dict[str, Any],
    *,
    slot_id: int,
    days: int,
) -> None:
    deleted = await _hub().repo.delete_meal_plan_slot(db, int(user["id"]), slot_id)
    await _safe_answer_callback(callback, "🗑 Слот убран из меню" if deleted else "Слот уже убран")
    plan_data = await _hub().kitchen_ai.get_meal_plan_view(db, user, days=days, auto_generate=False)
    text, kb = _render_meal_plan_payload(plan_data)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")


async def _handle_mealplan_shop(
    callback: types.CallbackQuery,
    db,
    user: Dict[str, Any],
    *,
    start_date: str,
    end_date: str,
    days: int,
) -> Dict[str, Any]:
    plan_rows = await _hub().repo.list_meal_plans_range(db, user["id"], start_date, end_date)
    plan_rows = await _hub().kitchen_ai.filter_meal_plan_rows_for_user(db, int(user["id"]), plan_rows)
    missing = await _hub().kitchen_ai.compute_meal_plan_missing_shopping(db, user, plan_rows, local_today=start_date)
    res = await _hub().kitchen_ai.add_missing_ingredients_to_shopping(db, user["id"], missing, scope="household")
    added_cnt = len(res["added"])
    await _safe_answer_callback(
        callback,
        f"🛒 Добавила в список покупок: {added_cnt} поз." if added_cnt else "Всё уже в покупках 👍",
        show_alert=True,
    )
    return await _hub().kitchen_ai.get_meal_plan_view(db, user, days=days, auto_generate=True)


async def _handle_mealplan_export(
    callback: types.CallbackQuery,
    db,
    user: Dict[str, Any],
    *,
    start_date: str,
    end_date: str,
    days: int,
    include_active: bool,
) -> None:
    plan_rows = await _hub().repo.list_meal_plans_range(db, user["id"], start_date, end_date)
    plan_rows = await _hub().kitchen_ai.filter_meal_plan_rows_for_user(db, int(user["id"]), plan_rows)
    if not plan_rows:
        plan_data = await _hub().kitchen_ai.get_meal_plan_view(db, user, days=days, auto_generate=True)
        plan_rows = list(plan_data.get("items") or [])
    exp = await _hub().kitchen_ai.build_meal_plan_shopping_export(
        db, user, plan_rows, include_active_shopping=include_active
    )
    if exp["total_items"] == 0:
        kb_empty = InlineKeyboardMarkup(inline_keyboard=[
            [
                InlineKeyboardButton(text="⬅️ К меню", callback_data=f"kitchen:meal_plan:view:{days}"),
                InlineKeyboardButton(text="🛒 Покупки", callback_data="kitchen:shoplist:household"),
            ]
        ])
        await safe_edit(
            callback.message,
            "✅ Всё нужное для этого меню уже есть дома или в списке покупок!",
            reply_markup=kb_empty,
        )
        return

    plain = exp["plain_text"][:3600]
    exp_text = (
        "📋 <b>Список продуктов для доставки / ИИ</b>\n"
        "<i>Нажми на блок ниже, чтобы скопировать и вставить в Перекрёсток, Ленту или чат-помощник:</i>\n\n"
        f"<pre>{_h(plain)}</pre>"
    )
    exp_rows: list[list[InlineKeyboardButton]] = []
    if exp["missing_count"] > 0:
        exp_rows.append([
            InlineKeyboardButton(
                text=f"🛒 Добавить недостающее в список ({exp['missing_count']})",
                callback_data=f"kitchen:meal_plan:shop:{days}",
            )
        ])
    toggle_btn = (
        InlineKeyboardButton(text="📅 Только под меню", callback_data=f"kitchen:meal_plan:export:{days}")
        if include_active
        else InlineKeyboardButton(text="📦 + Текущий список покупок", callback_data=f"kitchen:meal_plan:export_all:{days}")
    )
    exp_rows.append([toggle_btn])
    exp_rows.append([
        InlineKeyboardButton(text="⬅️ К меню", callback_data=f"kitchen:meal_plan:view:{days}"),
        InlineKeyboardButton(text="🛒 Покупки", callback_data="kitchen:shoplist:household"),
    ])
    await safe_edit(callback.message, exp_text, reply_markup=InlineKeyboardMarkup(inline_keyboard=exp_rows), parse_mode="HTML")


async def mealplan_callbacks(callback: types.CallbackQuery, db):
    parts = (callback.data or "").split(":")
    action = parts[2] if len(parts) > 2 else "view"
    if action in {"swap", "drop"}:
        slot_id = _safe_int(parts[3], 0) if len(parts) > 3 else 0
        days = _safe_int(parts[4], 3) if len(parts) > 4 else 3
    else:
        slot_id = 0
        days = _safe_int(parts[3], 3) if len(parts) > 3 else 3
    days = 4 if days == 4 else 3

    if action not in {"shop", "swap", "drop"}:
        early_toast = {
            "gen": "Меню обновлено ✨",
            "days": f"Собрала меню на {days} дн. 📅",
        }.get(action)
        await _safe_answer_callback(callback, early_toast)

    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    tz = user.get("timezone") or "UTC"
    start_date = local_date_str(_hub().utc_now(), tz)
    end_date = (datetime.date.fromisoformat(start_date) + datetime.timedelta(days=days - 1)).isoformat()

    if is_student_mode(user):
        await _safe_answer_callback(callback, "В режиме «Ученик» меню кухни скрыто.", show_alert=True)
        return

    if action == "edit":
        await _handle_mealplan_edit(callback, db, user, start_date=start_date, end_date=end_date, days=days)
        return
    if action == "swap":
        await _handle_mealplan_swap(callback, db, user, slot_id=slot_id, days=days)
        return
    if action == "drop":
        await _handle_mealplan_drop(callback, db, user, slot_id=slot_id, days=days)
        return
    if action in {"export", "export_all"}:
        await _handle_mealplan_export(
            callback,
            db,
            user,
            start_date=start_date,
            end_date=end_date,
            days=days,
            include_active=(action == "export_all"),
        )
        return

    if action == "shop":
        plan_data = await _handle_mealplan_shop(
            callback, db, user, start_date=start_date, end_date=end_date, days=days
        )
    elif action == "gen":
        cur_rows = await _hub().repo.list_meal_plans_range(db, user["id"], start_date, end_date)
        cur_rows = await _hub().kitchen_ai.filter_meal_plan_rows_for_user(db, int(user["id"]), cur_rows)
        excl = [str(r.get("recipe_id") or "") for r in cur_rows if r.get("recipe_id")]
        plan_data = await _hub().kitchen_ai.generate_meal_plan(db, user, days=days, exclude_ids=excl)
    elif action == "days":
        plan_data = await _hub().kitchen_ai.generate_meal_plan(db, user, days=days)
    else:
        plan_data = await _hub().kitchen_ai.get_meal_plan_view(db, user, days=days, auto_generate=True)

    text, kb = _render_meal_plan_payload(plan_data)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
