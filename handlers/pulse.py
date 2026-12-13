"""Хендлеры экрана «🌙 Сон и карма», чек-инов Пульса дня и заморозки ЧП."""

from __future__ import annotations

import datetime
import html
from typing import Any, Dict, Tuple

from aiogram import Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from db import repositories as repo
from keyboards.common import main_menu_keyboard
from services import context_builder, fitness_nutrition, karma_service, kitchen_ai, pulse_service
from utils.menu_match import match_menu_label
from utils.profile import TOGGLEABLE_PULSE_SLOTS, get_disabled_pulse_slots, is_student_mode
from utils.rows import rows_to_dicts
from utils.sender import safe_delete_or_clear_markup, safe_edit
from utils.time import local_date_str, parse_hhmm, utc_now
from utils.user import ensure_user

router = Router()


def _message_pair(chat_id, message_id) -> tuple[int, int] | None:
    if chat_id is None or message_id is None:
        return None
    try:
        return int(chat_id), int(message_id)
    except (TypeError, ValueError):
        return None


def _callback_pair(callback: types.CallbackQuery) -> tuple[int, int] | None:
    message = getattr(callback, "message", None)
    chat = getattr(message, "chat", None)
    return _message_pair(getattr(chat, "id", None), getattr(message, "message_id", None))


async def _clear_callback_markup(callback: types.CallbackQuery) -> None:
    message = getattr(callback, "message", None)
    edit_markup = getattr(message, "edit_reply_markup", None)
    if not callable(edit_markup):
        return
    try:
        await edit_markup(reply_markup=None)
    except Exception:
        pass


def _has_wake_checklist(message) -> bool:
    markup = getattr(message, "reply_markup", None)
    rows = getattr(markup, "inline_keyboard", None) or []
    return any(
        str(getattr(button, "callback_data", "") or "").startswith("pulse:hygiene:")
        for row in rows
        for button in row
    )


async def _handle_already_resolved(
    callback: types.CallbackQuery,
    result: dict[str, Any],
    *,
    preserve_hub: bool = False,
) -> bool:
    if not result.get("already_resolved"):
        return False
    checkin = result.get("checkin") or {}
    current_pair = _callback_pair(callback)
    stored_pair = _message_pair(checkin.get("card_chat_id"), checkin.get("card_message_id"))
    preserve_wake = (
        result.get("status") == "done"
        and checkin.get("slot_key") == "wake"
        and (current_pair == stored_pair or _has_wake_checklist(callback.message))
    )
    ans_text = (
        "Поздний подъём отмечен, ночной режим снят"
        if result.get("late_wake_recorded")
        else "Карточка уже закрыта ✅"
    )
    await callback.answer(ans_text)
    if not preserve_hub and not preserve_wake:
        await _clear_callback_markup(callback)
    return True


async def _cleanup_previous_card(callback: types.CallbackQuery, result: dict[str, Any]) -> None:
    previous = result.get("previous_card")
    if not isinstance(previous, (tuple, list)) or len(previous) != 2:
        return
    previous_pair = _message_pair(previous[0], previous[1])
    if previous_pair is None or previous_pair == _callback_pair(callback):
        return
    bot = getattr(getattr(callback, "message", None), "bot", None)
    if bot is not None:
        await safe_delete_or_clear_markup(bot, *previous_pair)


async def _rebind_closed_card_reference(
    db,
    callback: types.CallbackQuery,
    result: dict[str, Any],
    *,
    keep_current: bool,
) -> None:
    previous = result.get("previous_card")
    if not isinstance(previous, (tuple, list)) or len(previous) != 2:
        return
    old_pair = _message_pair(previous[0], previous[1])
    current_pair = _callback_pair(callback)
    if old_pair is None or old_pair == current_pair:
        return
    checkin = result.get("checkin") or {}
    checkin_id = checkin.get("id")
    checkin_user_id = checkin.get("user_id")
    if checkin_id is None or checkin_user_id is None:
        return
    await repo.transition_pulse_checkin(
        db,
        int(checkin_id),
        allowed_statuses=(str(checkin.get("status") or ""),),
        user_id=int(checkin_user_id),
        expected_fields={"card_chat_id": old_pair[0], "card_message_id": old_pair[1]},
        card_chat_id=current_pair[0] if keep_current and current_pair else None,
        card_message_id=current_pair[1] if keep_current and current_pair else None,
    )


class PulseScheduleState(StatesGroup):
    wd_wake = State()
    wd_sleep = State()
    we_wake = State()
    we_sleep = State()


def _hub_keyboard(*, score: Optional[int] = None, karma_enabled: bool = True) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    if karma_enabled and score is not None and int(score) <= 10:
        rows.append([InlineKeyboardButton(text="🌱 Начать с чистого листа (50/100)", callback_data="pulse:fresh_start")])
    rows.extend([
        [
            InlineKeyboardButton(text="🌙 Ложусь спать", callback_data="pulse:manual_bedtime"),
            InlineKeyboardButton(text="☀️ Я встал", callback_data="pulse:manual_wake"),
        ],
        [
            InlineKeyboardButton(text="⏰ Будни / Выходные", callback_data="pulse:schedule_menu"),
            InlineKeyboardButton(text="🤒 Болею 24ч", callback_data="pulse:sick:prompt"),
        ],
        [
            InlineKeyboardButton(text="🔔 Настройки пульса" if karma_enabled else "🔔 Настройки ритма", callback_data="pulse:toggles_menu"),
            InlineKeyboardButton(text="⚙️ Слоты дня", callback_data="pulse:slots_menu"),
        ],
        [
            InlineKeyboardButton(text="📜 История кармы", callback_data="pulse:history")
            if karma_enabled
            else InlineKeyboardButton(text="🎮 Включить карму", callback_data="settings:karma_toggle"),
            InlineKeyboardButton(text="🧠 Портрет привычек", callback_data="pulse:portrait"),
        ],
        [
            InlineKeyboardButton(text="💡 Совет сейчас", callback_data="advice:more"),
            InlineKeyboardButton(text="🧪 Пробный пинг", callback_data="pulse:test_ping"),
        ],
        [
            InlineKeyboardButton(text="📅 Сегодня", callback_data="today:menu"),
        ],
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="pulse:cancel_fsm")]]
    )


async def _build_hub_payload(
    db, tg_user_id: int, tg_full_name: str
) -> Tuple[str, InlineKeyboardMarkup]:
    user = await ensure_user(db, tg_user_id, tg_full_name)
    now = utc_now()
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    state = await repo.get_or_create_karma_state(db, int(user["id"]))
    events = await repo.list_karma_events(db, int(user["id"]), limit=5)
    checkins = await repo.list_pulse_checkins_for_date(db, int(user["id"]), local_date)
    eff = pulse_service.get_effective_schedule(user, local_date)
    text = karma_service.format_karma_screen(
        user,
        state,
        events,
        checkins,
        now_utc=now,
        effective_schedule=eff,
    )
    from utils.profile import is_karma_enabled

    score = int(state.get("score") if state.get("score") is not None else 70)
    return text, _hub_keyboard(score=score, karma_enabled=is_karma_enabled(user))


async def send_pulse_hub(
    message: types.Message,
    db,
    *,
    tg_user_id: int | None = None,
    tg_full_name: str | None = None,
) -> None:
    """Открыть экран «🌙 Сон и карма» из reply-меню или команды."""
    uid = tg_user_id if tg_user_id is not None else message.from_user.id
    fname = tg_full_name if tg_full_name is not None else message.from_user.full_name
    text, kb = await _build_hub_payload(db, uid, fname)
    await message.answer(text, reply_markup=kb)


@router.message(Command("karma"))
@router.message(Command("pulse"))
@router.message(lambda m: match_menu_label(m.text, {"сон и карма", "сон и ритм", "карма", "пульс"}))
async def cmd_pulse_hub(message: types.Message, state: FSMContext, db) -> None:
    await state.clear()
    await send_pulse_hub(message, db)


@router.message(Command("sick"))
async def cmd_sick(message: types.Message, state: FSMContext, db) -> None:
    await state.clear()
    user = await ensure_user(db, message.from_user.id, message.from_user.full_name)
    text, kb = _build_sick_prompt(user)
    await message.answer(text, reply_markup=kb)


def _build_sick_prompt(
    user: Dict[str, Any], origin: str = "hub"
) -> Tuple[str, InlineKeyboardMarkup]:
    back_cb = "more:menu" if origin == "more" else "pulse:hub"
    confirm_cb = f"pulse:sick:confirm:{origin}" if origin == "more" else "pulse:sick:confirm"
    now = utc_now()
    if karma_service.is_sick_freeze_active(user, now):
        text = (
            "🤒 <b>Заморозка «Болею / форс-мажор» уже активна.</b>\n"
            "Штрафы кармы и жёсткие дожимы временно отключены на 24 часа."
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)]]
        )
        return text, kb

    used, limit = karma_service.sick_freeze_remaining_uses(user, now)
    rem = max(0, limit - used)
    if rem <= 0:
        text = (
            f"🚫 Лимит заморозки на этот месяц исчерпан ({used}/{limit}).\n"
            "Используй честные переносы или 🔕 Тихий режим в настройках."
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)]]
        )
        return text, kb

    text = (
        "🤒 <b>Включить заморозку «Болею / форс-мажор» на 24 часа?</b>\n\n"
        "• На 24 часа отключаются все штрафы кармы и эскалация 2/3 уровня.\n"
        "• Сохраняются только мягкие первые касания и личные лекарства.\n"
        f"• Доступно в этом месяце: <b>{rem} из {limit}</b>."
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Включить на 24 часа", callback_data=confirm_cb)],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cb)],
        ]
    )
    return text, kb


@router.callback_query(lambda c: c.data == "pulse:hub")
async def cb_pulse_hub(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    text, kb = await _build_hub_payload(db, callback.from_user.id, callback.from_user.full_name)
    await safe_edit(callback.message, text, reply_markup=kb)
    await callback.answer()


@router.callback_query(lambda c: c.data == "pulse:cancel_fsm")
async def cb_pulse_cancel_fsm(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    text, kb = await _build_hub_payload(db, callback.from_user.id, callback.from_user.full_name)
    await safe_edit(callback.message, text, reply_markup=kb)
    await callback.answer("Отменено.")


@router.callback_query(lambda c: c.data and c.data.startswith("pulse:done:"))
async def cb_pulse_done(callback: types.CallbackQuery, db) -> None:
    cid = int(callback.data.split(":")[2])
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    res = await pulse_service.complete_checkin(db, user, cid)
    if not res.get("ok"):
        await callback.answer(res.get("error", "Не найден чек-ин"), show_alert=True)
        return
    if await _handle_already_resolved(callback, res):
        return
    await _cleanup_previous_card(callback, res)

    karma = res["karma"]
    score = int(karma.get("score_after") or 70)
    delta = int(karma.get("delta") or 0)
    mode = karma.get("mode") or karma_service.get_karma_mode(score, user)
    sign = f"+{delta}" if delta > 0 else str(delta)

    if res.get("is_wake"):
        meta = pulse_service._load_meta(res["checkin"])  # noqa: SLF001
        kb = pulse_service.build_wake_checklist_keyboard(cid, meta, is_student=is_student_mode(user))
        bf_note = (
            f"\n🥣 Про завтрак мягко напомню в <b>{res['breakfast_scheduled_hhmm']}</b> (или запиши сразу кнопкой ниже)."
            if res.get("breakfast_scheduled_hhmm")
            else ""
        )
        p_tasks = list(res.get("pending_tasks") or [])
        tasks_note = (
            "\n\n📋 <b>Задачи на сегодня:</b>\n" + "\n".join(f"• {html.escape(t)}" for t in p_tasks[:4])
            if p_tasks
            else ""
        )
        text = (
            f"☀️ <b>Добро пожаловать в день!</b>\n"
            f"Карма: <b>{sign}</b> → {mode['emoji']} <b>{score}/100</b> ({html.escape(mode['label'])})\n\n"
            f"Добей быстрый утренний минимум в 1 тап:{bf_note}{tasks_note}"
        )
        await safe_edit(callback.message, text, reply_markup=kb)
        await _rebind_closed_card_reference(db, callback, res, keep_current=True)
        await callback.answer("Подъём отмечен!")
        return

    slot_key = str((res.get("checkin") or {}).get("slot_key") or "")
    title = pulse_service.SLOT_TITLES.get(slot_key, "Чек-ин")
    text = (
        f"✅ <b>Закрыто: {html.escape(title)}</b>\n"
        f"Карма: <b>{sign}</b> → {mode['emoji']} <b>{score}/100</b> ({html.escape(mode['label'])})"
    )
    kb_rows = []
    if slot_key in {"breakfast", "lunch", "dinner"} and not is_student_mode(user):
        local_d = str(
            (res.get("checkin") or {}).get("local_date")
            or local_date_str(utc_now(), user.get("timezone") or "UTC")
        )
        logs = rows_to_dicts(await repo.list_meal_logs(db, int(user["id"]), local_d))
        already_logged = any(str(lg.get("meal_slot") or "") == slot_key for lg in logs)
        if already_logged:
            text += "\n\n✅ Приём пищи за этот слот уже учтён в КБЖУ."
        else:
            raw_plan_rows = await repo.get_meal_plan_for_date(db, int(user["id"]), local_d)
            plan_rows = await kitchen_ai.filter_meal_plan_rows_for_user(
                db, int(user["id"]), raw_plan_rows
            )
            plan_match = next(
                (
                    p
                    for p in plan_rows
                    if str(p.get("meal_slot") or "") == slot_key
                    and str(p.get("status") or "") != "cooked"
                    and p.get("id") is not None
                ),
                None,
            )
            if plan_match is not None:
                p_title = str(plan_match.get("title") or "Блюдо по плану").strip()
                kb_rows.append(
                    [
                        InlineKeyboardButton(
                            text=f"🍽 По плану: {p_title[:26]}",
                            callback_data=f"pulse:log_plan:{int(plan_match['id'])}",
                        )
                    ]
                )
                kb_rows.append([InlineKeyboardButton(text="➕ Записать другое в КБЖУ", callback_data="kbju:add")])
            else:
                kb_rows.append([InlineKeyboardButton(text="➕ Записать в КБЖУ (фото / текст)", callback_data="kbju:add")])
    kb_rows.append([InlineKeyboardButton(text="🌙 Сон и карма", callback_data="pulse:hub")])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
    await safe_edit(callback.message, text, reply_markup=kb)
    await _rebind_closed_card_reference(db, callback, res, keep_current=False)
    await callback.answer("Отмечено!")


@router.callback_query(lambda c: c.data and c.data.startswith("pulse:log_plan:"))
async def cb_pulse_log_plan(callback: types.CallbackQuery, db) -> None:
    """В 1 тап записать запланированный приём пищи из Пульса в КБЖУ."""
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.answer("Недоступно в текущем режиме.", show_alert=True)
        return
    try:
        plan_id = int((callback.data or "").split(":")[2])
    except (IndexError, ValueError):
        await callback.answer("Некорректный слот меню.", show_alert=True)
        return

    plan = await repo.get_meal_plan_by_id(db, int(user["id"]), plan_id)
    if not plan:
        await callback.answer("Слот меню не найден.", show_alert=True)
        return

    plan_date = str(plan.get("plan_date") or local_date_str(utc_now(), user.get("timezone") or "UTC"))
    slot_key = str(plan.get("meal_slot") or "lunch")
    plan_title = str(plan.get("title") or "Блюдо по плану").strip()
    recipe_id = str(plan.get("recipe_id") or "").strip()

    now_utc = utc_now()
    recent_logs = rows_to_dicts(await repo.list_meal_logs(db, int(user["id"]), plan_date))
    for prev in recent_logs:
        if str(prev.get("meal_slot") or "") == slot_key and (
            (recipe_id and str(prev.get("recipe_id") or "") == recipe_id)
            or str(prev.get("title") or "").strip().casefold() == plan_title.casefold()
        ):
            await callback.answer("Уже учтено в КБЖУ 👌")
            return
        if str(prev.get("meal_slot") or "") == slot_key and prev.get("created_at"):
            try:
                created_dt = datetime.datetime.fromisoformat(str(prev["created_at"]).replace("Z", ""))
                if abs((now_utc - created_dt).total_seconds()) <= 300:
                    await callback.answer("Этот приём пищи уже записан 👌")
                    return
            except Exception:
                pass

    kcal = 0.0
    protein_g = 0.0
    fat_g = 0.0
    carbs_g = 0.0
    recipe = await kitchen_ai.get_recipe_for_user(db, int(user["id"]), recipe_id) if recipe_id else None
    if recipe:
        nutr = fitness_nutrition.estimate_recipe_nutrition(recipe)
        kcal = float(nutr.get("kcal") or 0)
        protein_g = float(nutr.get("protein_g") or 0)
        fat_g = float(nutr.get("fat_g") or 0)
        carbs_g = float(nutr.get("carbs_g") or 0)
    else:
        parsed = await fitness_nutrition.parse_meal_input(
            raw_text=plan_title,
            db=db,
            user_id=int(user["id"]),
            allow_clarification=False,
            allow_web_lookup=False,
            meal_slot_hint=slot_key,
        )
        kcal = float(parsed.get("kcal") or 350)
        protein_g = float(parsed.get("protein_g") or 12.0)
        fat_g = float(parsed.get("fat_g") or 10.0)
        carbs_g = float(parsed.get("carbs_g") or 45.0)

    await repo.add_meal_log(
        db,
        int(user["id"]),
        plan_date,
        plan_title,
        meal_slot=slot_key,
        recipe_id=recipe_id,
        servings=1.0,
        kcal=round(kcal),
        protein_g=round(protein_g, 1),
        fat_g=round(fat_g, 1),
        carbs_g=round(carbs_g, 1),
        source="meal_plan",
    )
    await repo.mark_meal_plan_status(db, int(plan["user_id"]), plan_date, slot_key, "cooked")

    advice = await fitness_nutrition.get_daily_nutrition_advice(db, user, now_utc=now_utc)
    rem_line = ""
    if not advice["targets"].get("mindful_mode"):
        rem = advice["remaining"]
        rem_line = f"\nОстаток дня: <b>{rem['kcal']} ккал</b> · белок +{rem['protein_g']} г"

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today"),
                InlineKeyboardButton(text="🌙 Сон и карма", callback_data="pulse:hub"),
            ]
        ]
    )
    await safe_edit(
        callback.message,
        (
            f"✅ <b>Записала в КБЖУ по плану:</b> {html.escape(plan_title)}\n"
            f"🔥 <b>{round(kcal)} ккал</b> (Б {protein_g:g}/Ж {fat_g:g}/У {carbs_g:g}){rem_line}"
        ),
        reply_markup=kb,
    )
    await callback.answer("Записано в КБЖУ!")


@router.callback_query(lambda c: c.data and (c.data.startswith("pulse:bedtime_ok:") or c.data == "pulse:manual_bedtime"))
async def cb_pulse_bedtime(callback: types.CallbackQuery, db) -> None:
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    cid = int(callback.data.split(":")[2]) if callback.data.startswith("pulse:bedtime_ok:") else None
    res = await pulse_service.confirm_bedtime(db, user, checkin_id=cid)
    if not res.get("ok"):
        await callback.answer(res.get("error", "Не удалось закрыть чек-ин"), show_alert=True)
        return
    if await _handle_already_resolved(callback, res, preserve_hub=callback.data == "pulse:manual_bedtime"):
        return
    await _cleanup_previous_card(callback, res)
    karma = res["karma"]
    score = int(karma.get("score_after") or 70)
    delta = int(karma.get("delta") or 0)
    delta_txt = f"+{delta}" if delta > 0 else str(delta)
    text = (
        "🌙 <b>Приняла: телефон убран, отбой подтверждён.</b>\n"
        f"Карма: <b>{delta_txt}</b> → <b>{score}/100</b>.\n\n"
        "До самого утра пингами тревожить не буду."
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🌙 Сон и карма", callback_data="pulse:hub")]]
    )
    await safe_edit(callback.message, text, reply_markup=kb)
    await _rebind_closed_card_reference(db, callback, res, keep_current=False)
    await callback.answer("Спокойной ночи!")


@router.callback_query(lambda c: c.data == "pulse:manual_wake")
async def cb_pulse_manual_wake(callback: types.CallbackQuery, db) -> None:
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    now = utc_now()
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    checkin = await repo.get_pulse_checkin(db, int(user["id"]), local_date, "wake")
    if checkin is None:
        checkin = await repo.upsert_pulse_checkin(
            db,
            int(user["id"]),
            local_date,
            "wake",
            "sleep",
            now.isoformat(),
            now.isoformat(),
        )
    res = await pulse_service.complete_checkin(db, user, int(checkin["id"]), now_utc=now)
    if not res.get("ok"):
        await callback.answer(res.get("error", "Не удалось закрыть чек-ин"), show_alert=True)
        return
    if await _handle_already_resolved(callback, res, preserve_hub=True):
        return
    await _cleanup_previous_card(callback, res)
    karma = res["karma"]
    score = int(karma.get("score_after") or 70)
    delta = int(karma.get("delta") or 0)
    sign = f"+{delta}" if delta > 0 else str(delta)
    meta = pulse_service._load_meta(res["checkin"])  # noqa: SLF001
    kb = pulse_service.build_wake_checklist_keyboard(int(checkin["id"]), meta, is_student=is_student_mode(user))
    bf_note = (
        f"\n🥣 Про завтрак мягко напомню в <b>{res['breakfast_scheduled_hhmm']}</b> (или запиши сразу кнопкой ниже)."
        if res.get("breakfast_scheduled_hhmm")
        else ""
    )
    p_tasks = list(res.get("pending_tasks") or [])
    tasks_note = (
        "\n\n📋 <b>Задачи на сегодня:</b>\n" + "\n".join(f"• {html.escape(t)}" for t in p_tasks[:4])
        if p_tasks
        else ""
    )
    text = (
        f"☀️ <b>Доброе утро! Подъём отмечен.</b>\n"
        f"Карма: <b>{sign}</b> → <b>{score}/100</b>.\n\n"
        f"Отметь воду и зубы:{bf_note}{tasks_note}"
    )
    await safe_edit(callback.message, text, reply_markup=kb)
    await _rebind_closed_card_reference(db, callback, res, keep_current=True)
    await callback.answer("Подъём отмечен!")


@router.callback_query(lambda c: c.data and c.data.startswith("pulse:snooze:"))
async def cb_pulse_snooze(callback: types.CallbackQuery, db) -> None:
    parts = callback.data.split(":")
    cid = int(parts[2])
    mins = int(parts[3]) if len(parts) > 3 else 15
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    current_pair = _callback_pair(callback)
    res = await pulse_service.snooze_checkin(
        db,
        user,
        cid,
        mins,
        card_chat_id=current_pair[0] if current_pair else None,
        card_message_id=current_pair[1] if current_pair else None,
    )
    if not res.get("ok"):
        await callback.answer(res.get("error", "Не найден чек-ин"), show_alert=True)
        return
    if await _handle_already_resolved(callback, res):
        return
    await _cleanup_previous_card(callback, res)
    karma = res["karma"]
    delta = int(karma.get("delta") or 0)
    penalty_note = (
        f"\n⚠️ Повторный перенос: <b>{delta} кармы</b> → {karma['score_after']}/100."
        if delta < 0
        else "\nПервый перенос без штрафа — но я реально вернусь в это время."
    )
    text = (
        f"⏰ <b>Ок, поставила честный таймер на +{res['minutes']} мин</b> (напомню в <b>{res['next_local_hhmm']}</b>)."
        f"{penalty_note}"
    )
    await safe_edit(callback.message, text, reply_markup=None)
    await callback.answer(f"Напомню в {res['next_local_hhmm']}")


@router.callback_query(lambda c: c.data and c.data.startswith("pulse:skip:"))
async def cb_pulse_skip(callback: types.CallbackQuery, db) -> None:
    cid = int(callback.data.split(":")[2])
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    res = await pulse_service.skip_checkin(db, user, cid)
    if not res.get("ok"):
        await callback.answer(res.get("error", "Не найден чек-ин"), show_alert=True)
        return
    if await _handle_already_resolved(callback, res):
        return
    await _cleanup_previous_card(callback, res)
    karma = res["karma"]
    text = (
        f"⏭ <b>Пропуск засчитан честно.</b>\n"
        f"Карма: <b>{karma['delta']}</b> → <b>{karma['score_after']}/100</b> (меньше штрафа, чем за полный игнор)."
    )
    await safe_edit(callback.message, text, reply_markup=None)
    await _rebind_closed_card_reference(db, callback, res, keep_current=False)
    await callback.answer("Пропущено.")


@router.callback_query(lambda c: c.data and c.data.startswith("pulse:hygiene:"))
async def cb_pulse_hygiene(callback: types.CallbackQuery, db) -> None:
    parts = callback.data.split(":")
    cid = int(parts[2])
    kind = parts[3] if len(parts) > 3 else "water"
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    res = await pulse_service.record_hygiene_tick(db, user, cid, kind)
    if not res.get("ok"):
        await callback.answer(res.get("error", "Ошибка"), show_alert=True)
        return

    checkin = await repo.get_pulse_checkin_by_id(db, cid)
    if checkin and checkin.get("slot_key") == "wake":
        kb = pulse_service.build_wake_checklist_keyboard(
            cid,
            res["meta"],
            is_student=is_student_mode(user),
        )
        try:
            await callback.message.edit_reply_markup(reply_markup=kb)
        except Exception:
            pass
    if res.get("already_marked"):
        await callback.answer("Уже отмечено ✅")
    else:
        await callback.answer(f"+{res['delta']} кармы ({res['score_after']}/100)!")


@router.callback_query(lambda c: c.data and c.data.startswith("pulse:rollover:"))
async def cb_pulse_rollover(callback: types.CallbackQuery, db) -> None:
    cid = int(callback.data.split(":")[2])
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    now = utc_now()
    tz = user.get("timezone") or "UTC"
    checkin = await repo.get_pulse_checkin_by_id(db, cid)
    from_date = str((checkin or {}).get("local_date") or local_date_str(now, tz))
    to_date = (datetime.date.fromisoformat(from_date) + datetime.timedelta(days=1)).isoformat()

    moved = await repo.rollover_unfinished_day_plan_items(db, int(user["id"]), from_date, to_date)
    await repo.transition_pulse_checkin(
        db,
        cid,
        user_id=int(user["id"]),
        allowed_statuses=("pending", "snoozed"),
        status="done",
        resolved_at_utc=now.isoformat(),
    )
    if moved > 0:
        await karma_service.record_karma_event(
            db,
            user,
            domain="tasks",
            event_type="rollover",
            delta=2,
            reason=f"Аккуратно перенесены хвосты на завтра ({moved} шт.)",
            now_utc=now,
        )
        text = f"➡️ <b>Перенесла на завтра незавершённых дел: {moved}.</b>\nГолова чище — можешь спокойно сворачивать день."
        toast = f"Перенесено: {moved}"
    else:
        text = "✅ Незавершённых дел на сегодня уже не осталось."
        toast = "Хвостов нет"

    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🌙 Сон и карма", callback_data="pulse:hub")]]
    )
    await safe_edit(callback.message, text, reply_markup=kb)
    await callback.answer(toast)


@router.callback_query(lambda c: c.data and (c.data == "pulse:sick:prompt" or c.data.startswith("pulse:sick:prompt:")))
async def cb_pulse_sick_prompt(callback: types.CallbackQuery, db) -> None:
    parts = callback.data.split(":")
    origin = parts[3] if len(parts) > 3 else "hub"
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    text, kb = _build_sick_prompt(user, origin=origin)
    await safe_edit(callback.message, text, reply_markup=kb)
    await callback.answer()


@router.callback_query(lambda c: c.data and (c.data == "pulse:sick:confirm" or c.data.startswith("pulse:sick:confirm:")))
async def cb_pulse_sick_confirm(callback: types.CallbackQuery, db) -> None:
    parts = callback.data.split(":")
    origin = parts[3] if len(parts) > 3 else "hub"
    back_cb = "more:menu" if origin == "more" else "pulse:hub"
    back_label = "⬅️ Назад" if origin == "more" else "⬅️ В «Сон и карма»"
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    res = await karma_service.activate_sick_freeze(db, user)
    if not res.get("ok"):
        if res.get("limit_reached"):
            text = f"🚫 Лимит заморозки на этот месяц исчерпан ({res['used']}/{res['limit']})."
        else:
            text = f"🤒 Заморозка уже активна до {res.get('until_local') or 'завтра'}."
    else:
        text = (
            f"🤒 <b>Заморозка ЧП включена на 24 часа (до {res['until_local']}).</b>\n"
            f"Штрафы кармы и эскалация приостановлены. Осталось использований в этом месяце: {res['remaining']}/{res['limit']}."
        )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=back_label, callback_data=back_cb)]]
    )
    await safe_edit(callback.message, text, reply_markup=kb)
    await callback.answer("Обновлено.")


def _schedule_menu_payload(user: Dict[str, Any]) -> Tuple[str, InlineKeyboardMarkup]:
    wd_w = pulse_service._normalize_hhmm(user.get("wake_up_time"), "08:00")  # noqa: SLF001
    wd_s = pulse_service._normalize_hhmm(user.get("sleep_time"), "23:00")  # noqa: SLF001
    we_w_raw = str(user.get("weekend_wake_up_time") or "").strip()
    we_s_raw = str(user.get("weekend_sleep_time") or "").strip()
    we_line = (
        f"• Выходные: подъём <b>{we_w_raw}</b> · отбой <b>{we_s_raw}</b>"
        if we_w_raw and we_s_raw
        else "• Выходные: совпадают с буднями"
    )
    extra_lines: list[str] = []
    day_off = str(user.get("day_off_date") or "").strip()
    if day_off:
        extra_lines.append(f"• 🛌 Выходной (без будильника): <b>{day_off}</b>")
    s_ov_d = str(user.get("sleep_override_date") or "").strip()
    s_ov_t = str(user.get("sleep_override_time") or "").strip()
    if s_ov_d and s_ov_t:
        extra_lines.append(f"• 🌙 Разовый сдвиг отбоя ({s_ov_d}): <b>{s_ov_t}</b>")
    extra_txt = ("\n" + "\n".join(extra_lines)) if extra_lines else ""
    text = (
        "<b>⏰ Расписание сна и подъёма</b>\n\n"
        f"• Будни: подъём <b>{wd_w}</b> · отбой <b>{wd_s}</b>\n"
        f"{we_line}{extra_txt}\n\n"
        "Пульс дня автоматически ставит подъём и протокол отбоя (-60м и -15м) по этому графику."
    )
    rows = [
        [InlineKeyboardButton(text="✏️ Изменить будни и выходные", callback_data="pulse:schedule_edit")],
        [
            InlineKeyboardButton(text="🛌 Завтра без будильника", callback_data="pulse:dayoff:tomorrow"),
            InlineKeyboardButton(text="🛌 Сегодня выходной", callback_data="pulse:dayoff:today"),
        ],
    ]
    if day_off:
        rows.append([InlineKeyboardButton(text="🔄 Снять выходной", callback_data="pulse:dayoff:clear")])
    if we_w_raw and we_s_raw:
        rows.append([InlineKeyboardButton(text="🔄 Сбросить выходные (= будни)", callback_data="pulse:schedule_clear_we")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="pulse:hub")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(lambda c: c.data and c.data.startswith("pulse:dayoff:"))
async def cb_pulse_dayoff(callback: types.CallbackQuery, db) -> None:
    mode = callback.data.split(":", 2)[2]
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    now = utc_now()
    tz = user.get("timezone") or "UTC"
    today_d = local_date_str(now, tz)
    if mode == "clear":
        await repo.set_user_day_off(db, int(user["id"]), "")
        toast = "Выходной снят."
    elif mode == "today":
        await repo.set_user_day_off(db, int(user["id"]), today_d)
        toast = f"Сегодня ({today_d}) без будильника."
    else:
        tom_d = (datetime.date.fromisoformat(today_d) + datetime.timedelta(days=1)).isoformat()
        await repo.set_user_day_off(db, int(user["id"]), tom_d)
        toast = f"Завтра ({tom_d}) без будильника."
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    text, kb = _schedule_menu_payload(user)
    await safe_edit(callback.message, text, reply_markup=kb)
    await callback.answer(toast)


@router.callback_query(lambda c: c.data == "pulse:schedule_menu")
async def cb_pulse_schedule_menu(callback: types.CallbackQuery, db) -> None:
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    text, kb = _schedule_menu_payload(user)
    await safe_edit(callback.message, text, reply_markup=kb)
    await callback.answer()


@router.callback_query(lambda c: c.data == "pulse:schedule_clear_we")
async def cb_pulse_schedule_clear_we(callback: types.CallbackQuery, db) -> None:
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    await repo.update_user_weekend_schedule(db, int(user["id"]), "", "")
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    text, kb = _schedule_menu_payload(user)
    await safe_edit(callback.message, text, reply_markup=kb)
    await callback.answer("Выходные сброшены.")


@router.callback_query(lambda c: c.data == "pulse:schedule_edit")
async def cb_pulse_schedule_edit(callback: types.CallbackQuery, state: FSMContext) -> None:
    await state.set_state(PulseScheduleState.wd_wake)
    await callback.message.answer(
        "Во сколько подъём в <b>будни</b>? (формат HH:MM, например 07:00)",
        reply_markup=_cancel_kb(),
    )
    await callback.answer()


async def _check_schedule_cancel(message: types.Message, state: FSMContext) -> bool:
    if (message.text or "").strip().lower() in {"отмена", "назад"}:
        await state.clear()
        await message.answer("Отменено.", reply_markup=main_menu_keyboard())
        return True
    return False


@router.message(PulseScheduleState.wd_wake, lambda m: bool(m.text and not m.text.startswith("/")))
async def fsm_wd_wake(message: types.Message, state: FSMContext) -> None:
    if await _check_schedule_cancel(message, state):
        return
    parsed = parse_hhmm((message.text or "").strip())
    if not parsed:
        await message.answer("Нужно время в формате HH:MM (например 07:30).", reply_markup=_cancel_kb())
        return
    await state.update_data(wd_wake=parsed.strftime("%H:%M"))
    await state.set_state(PulseScheduleState.wd_sleep)
    await message.answer("Во сколько отбой в <b>будни</b>? (формат HH:MM, например 23:30)", reply_markup=_cancel_kb())


@router.message(PulseScheduleState.wd_sleep, lambda m: bool(m.text and not m.text.startswith("/")))
async def fsm_wd_sleep(message: types.Message, state: FSMContext) -> None:
    if await _check_schedule_cancel(message, state):
        return
    parsed = parse_hhmm((message.text or "").strip())
    if not parsed:
        await message.answer("Нужно время в формате HH:MM (например 23:30).", reply_markup=_cancel_kb())
        return
    await state.update_data(wd_sleep=parsed.strftime("%H:%M"))
    await state.set_state(PulseScheduleState.we_wake)
    await message.answer(
        "Во сколько подъём в <b>выходные</b>? (HH:MM или напиши «как в будни»)",
        reply_markup=_cancel_kb(),
    )


@router.message(PulseScheduleState.we_wake, lambda m: bool(m.text and not m.text.startswith("/")))
async def fsm_we_wake(message: types.Message, state: FSMContext, db) -> None:
    if await _check_schedule_cancel(message, state):
        return
    raw = (message.text or "").strip()
    if raw.lower() in {"как в будни", "нет", "совпадает"}:
        data = await state.get_data()
        user = await ensure_user(db, message.from_user.id, message.from_user.full_name)
        await repo.update_user_schedule(db, int(user["id"]), data["wd_wake"], data["wd_sleep"])
        await repo.update_user_weekend_schedule(db, int(user["id"]), "", "")
        await state.clear()
        await message.answer("Сохранила график (выходные как будни).", reply_markup=main_menu_keyboard())
        await send_pulse_hub(message, db)
        return
    parsed = parse_hhmm(raw)
    if not parsed:
        await message.answer("Нужно время в формате HH:MM или «как в будни».", reply_markup=_cancel_kb())
        return
    await state.update_data(we_wake=parsed.strftime("%H:%M"))
    await state.set_state(PulseScheduleState.we_sleep)
    await message.answer("Во сколько отбой в <b>выходные</b>? (формат HH:MM, например 00:30)", reply_markup=_cancel_kb())


@router.message(PulseScheduleState.we_sleep, lambda m: bool(m.text and not m.text.startswith("/")))
async def fsm_we_sleep(message: types.Message, state: FSMContext, db) -> None:
    if await _check_schedule_cancel(message, state):
        return
    parsed = parse_hhmm((message.text or "").strip())
    if not parsed:
        await message.answer("Нужно время в формате HH:MM (например 00:30).", reply_markup=_cancel_kb())
        return
    data = await state.get_data()
    user = await ensure_user(db, message.from_user.id, message.from_user.full_name)
    await repo.update_user_schedule(db, int(user["id"]), data["wd_wake"], data["wd_sleep"])
    await repo.update_user_weekend_schedule(db, int(user["id"]), data["we_wake"], parsed.strftime("%H:%M"))
    await state.clear()
    await message.answer("График будней и выходных сохранён!", reply_markup=main_menu_keyboard())
    await send_pulse_hub(message, db)


def _toggles_payload(user: Dict[str, Any]) -> Tuple[str, InlineKeyboardMarkup]:
    pulse_on = bool(user.get("pulse_enabled", 1))
    legacy_on = bool(user.get("legacy_pings_enabled", 0))
    text = (
        "<b>🔔 Настройки Пульса дня</b>\n\n"
        f"• Единый Пульс дня (5 чекпоинтов + эскалация + карма): {'✅ Включён' if pulse_on else '⏸ Выключен'}\n"
        f"• Старые авто-пинги (аффирмации, щётка, отдельные вода/еда): {'✅ Включены' if legacy_on else '🔕 Выключены'}\n\n"
        "<i>Личные /custom напоминания, лекарства, счета и фокус-сессии работают всегда независимо от этих флагов.</i>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"{'⏸ Выключить' if pulse_on else '✅ Включить'} Пульс дня",
                    callback_data="pulse:toggle:pulse",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"{'🔕 Выключить' if legacy_on else '🔔 Включить'} старые пинги",
                    callback_data="pulse:toggle:legacy",
                )
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="pulse:hub")],
        ]
    )
    return text, kb


def _slots_menu_payload(user: Dict[str, Any]) -> Tuple[str, InlineKeyboardMarkup]:
    disabled = get_disabled_pulse_slots(user)
    student = is_student_mode(user)
    slot_keys = [
        k for k in TOGGLEABLE_PULSE_SLOTS
        if not (student and k in {"breakfast", "lunch", "dinner"})
    ]
    lines = [
        "<b>⚙️ Слоты дня в Пульсе и плане</b>\n",
        "Отключи слоты, которые тебе не нужны (например «Обед», если ты не обедаешь) — бот перестанет присылать чек-ины и учитывать их в графике.\n",
    ]
    rows: List[List[InlineKeyboardButton]] = []
    cur_row: List[InlineKeyboardButton] = []
    for sk in slot_keys:
        title = pulse_service.SLOT_TITLES.get(sk, sk)
        is_on = sk not in disabled
        mark = "✅" if is_on else "❌"
        cur_row.append(InlineKeyboardButton(text=f"{mark} {title}", callback_data=f"pulse:slot_toggle:{sk}"))
        if len(cur_row) == 2:
            rows.append(cur_row)
            cur_row = []
    if cur_row:
        rows.append(cur_row)
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="pulse:hub")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(lambda c: c.data == "pulse:slots_menu")
async def cb_pulse_slots_menu(callback: types.CallbackQuery, db) -> None:
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    text, kb = _slots_menu_payload(dict(user))
    await safe_edit(callback.message, text, reply_markup=kb)
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("pulse:slot_toggle:"))
async def cb_pulse_slot_toggle(callback: types.CallbackQuery, db) -> None:
    slot_key = callback.data.split(":", 2)[2].strip().lower()
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    disabled = get_disabled_pulse_slots(user)
    new_enabled = slot_key in disabled
    res = await pulse_service.set_pulse_slot_enabled(db, user, slot_key, new_enabled)
    if not res.get("ok"):
        await callback.answer("Неизвестный слот", show_alert=True)
        return
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    text, kb = _slots_menu_payload(user)
    await safe_edit(callback.message, text, reply_markup=kb)
    title = res.get("title", slot_key)
    await callback.answer(f"✅ «{title}» включён" if new_enabled else f"🚫 «{title}» отключён")


@router.callback_query(lambda c: c.data and c.data.startswith("pulse:slot_off:"))
async def cb_pulse_slot_off(callback: types.CallbackQuery, db) -> None:
    slot_key = callback.data.split(":", 2)[2].strip().lower()
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    res = await pulse_service.set_pulse_slot_enabled(db, user, slot_key, False)
    if not res.get("ok"):
        await callback.answer("Неизвестный слот", show_alert=True)
        return
    title = str(res.get("title") or slot_key)

    msg = getattr(callback, "message", None)
    markup = getattr(msg, "reply_markup", None)
    rows = getattr(markup, "inline_keyboard", None) or []
    all_cbs = {
        str(getattr(btn, "callback_data", "") or "")
        for row in rows
        for btn in row
    }
    msg_text = str(getattr(msg, "text", "") or getattr(msg, "html_text", "") or "")
    is_weekly_review = bool(
        {"agent:tomorrow", "stats:view", "agent:hub", "main:menu"} & all_cbs
        or "Итоги недели" in msg_text
    )
    if is_weekly_review:
        new_rows = [
            [
                btn for btn in row
                if str(getattr(btn, "callback_data", "") or "") != f"pulse:slot_off:{slot_key}"
            ]
            for row in rows
        ]
        new_rows = [r for r in new_rows if r]
        edit_markup = getattr(msg, "edit_reply_markup", None)
        if callable(edit_markup):
            try:
                await edit_markup(
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=new_rows) if new_rows else None
                )
            except Exception:
                pass
        await callback.answer(f"🔕 Слот «{title}» отключён")
        return

    text = (
        f"🔕 <b>Слот «{html.escape(title)}» отключён.</b>\n"
        "Чек-ины по этому слоту больше приходить не будут.\n"
        "Вернуть можно в <b>🌙 Сон и карма → ⚙️ Слоты дня</b> или фразой в чат."
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⚙️ Слоты дня", callback_data="pulse:slots_menu")]]
    )
    await safe_edit(msg, text, reply_markup=kb)
    await callback.answer(f"🔕 Слот «{title}» отключён")


@router.callback_query(lambda c: c.data == "pulse:toggles_menu")
async def cb_pulse_toggles_menu(callback: types.CallbackQuery, db) -> None:
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    text, kb = _toggles_payload(user)
    await safe_edit(callback.message, text, reply_markup=kb)
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("pulse:toggle:"))
async def cb_pulse_toggle(callback: types.CallbackQuery, db) -> None:
    which = callback.data.split(":")[2]
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    if which == "pulse":
        new_val = not bool(user.get("pulse_enabled", 1))
        await repo.update_user_pulse_flags(db, int(user["id"]), pulse_enabled=new_val)
    elif which == "legacy":
        new_val = not bool(user.get("legacy_pings_enabled", 0))
        await repo.update_user_pulse_flags(db, int(user["id"]), legacy_pings_enabled=new_val)
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    text, kb = _toggles_payload(user)
    await safe_edit(callback.message, text, reply_markup=kb)
    await callback.answer("Обновлено.")


@router.callback_query(lambda c: c.data == "pulse:history")
async def cb_pulse_history(callback: types.CallbackQuery, db) -> None:
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    events = await repo.list_karma_events(db, int(user["id"]), limit=10)
    if not events:
        text = "<b>📜 История кармы</b>\n\nПока событий ещё нет — закрой первый чек-ин!"
    else:
        lines = ["<b>📜 Последние события кармы</b>\n"]
        for ev in events:
            delta = int(ev.get("delta") or 0)
            sign = f"{delta:+d}" if delta != 0 else "0"
            lines.append(
                f"• {html.escape(str(ev.get('local_date') or ''))} · <code>{sign}</code> "
                f"{html.escape(str(ev.get('reason') or ''))} → <b>{int(ev.get('score_after') or 0)}/100</b>"
            )
        text = "\n".join(lines)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад", callback_data="pulse:hub")]]
    )
    await safe_edit(callback.message, text, reply_markup=kb)
    await callback.answer()


@router.callback_query(lambda c: c.data == "pulse:test_ping")
async def cb_pulse_test_ping(callback: types.CallbackQuery, db) -> None:
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    result = await pulse_service.send_test_pulse_ping(db, callback.message.bot, user)
    if isinstance(result, dict) and result.get("sent") is False:
        await callback.answer("Не удалось отправить пробный пинг.", show_alert=True)
        return
    await callback.answer("Пробный пинг отправлен!")


@router.callback_query(lambda c: c.data in {"pulse:portrait", "pulse:portrait_refresh"})
async def cb_pulse_portrait(callback: types.CallbackQuery, db) -> None:
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    force = callback.data == "pulse:portrait_refresh"
    memory = await context_builder.refresh_user_portrait_if_needed(db, user, force=force)
    karma_state = await repo.get_or_create_karma_state(db, int(user["id"]))
    text = context_builder.format_portrait_card(user, memory, karma_state)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 Обновить портрет", callback_data="pulse:portrait_refresh"),
                InlineKeyboardButton(text="💡 Совет сейчас", callback_data="advice:more"),
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="pulse:hub")],
        ]
    )
    await safe_edit(callback.message, text, reply_markup=kb)
    await callback.answer("Портрет обновлён." if force else "")


@router.callback_query(lambda c: c.data == "pulse:fresh_start")
async def cb_pulse_fresh_start(callback: types.CallbackQuery, db) -> None:
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    res = await karma_service.reset_karma_fresh_start(db, int(user["id"]))
    if not res.get("ok"):
        msg = (
            "Мягкий сброс доступен не чаще раза в 14 дней."
            if res.get("reason") == "cooldown"
            else "Сейчас карма выше порога сброса — всё под контролем!"
        )
        await callback.answer(msg, show_alert=True)
        return
    text, kb = await _build_hub_payload(db, callback.from_user.id, callback.from_user.full_name)
    await safe_edit(callback.message, text, reply_markup=kb)
    await callback.answer("Стартуем с чистого листа: 50/100 🌱")
