import datetime
import html as _html
import re

from aiogram import Router, types
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext

from db import repositories as repo
from handlers.inbox import handle_free_text_inbox
from keyboards.common import main_menu_keyboard
from utils.menu_match import is_single_clause_reminder
from utils.time import local_date_str, utc_now
from utils.user import ensure_user
from utils.nlp import match_simple_intent
from utils.profile import is_student_mode

router = Router()


def _extract_time(text: str):
    m = re.search(r"(\d{1,2}):(\d{2})", text)
    if not m:
        return None
    hh = int(m.group(1))
    mm = int(m.group(2))
    if hh > 23 or mm > 59:
        return None
    return f"{hh:02d}:{mm:02d}"


@router.message(StateFilter(None), lambda m: m.text and not m.text.startswith("/"))
async def natural_handler(message: types.Message, db, state: FSMContext) -> None:
    if await state.get_state():
        return
    text_original = message.text or ""
    text = text_original.lower()
    profile = await ensure_user(db, message.from_user.id, message.from_user.full_name)
    student = is_student_mode(profile)
    # Простые односоставные напоминания уже обработаны в handlers/custom_reminders.py.
    if is_single_clause_reminder(text_original):
        return
    # Если пользователь только что получил уточнение по еде — ответы вида "ок", "ладно", "200 г" ведём в inbox
    if not student and await repo.get_active_pending_meal(db, int(profile["id"])) is not None:
        await handle_free_text_inbox(message, db)
        return
    # Короткое подтверждение или отказ после примерки еды (meal_check: "ок, съел", "полпорции", "не буду")
    if not student:
        norm_confirm = re.sub(r"[^а-яёa-z0-9\s]", " ", text).strip()
        norm_confirm = re.sub(r"\s+", " ", norm_confirm)
        commit_phrases = {
            "ок съел", "ок съела", "ок я съел", "ок я съела", "съел", "съела",
            "я съел", "я съела", "ок беру", "ок буду", "беру", "ем", "буду", "поел", "поела",
            "да", "конечно", "именно", "ага", "ага да", "да конечно", "да именно", "да беру",
        }
        half_phrases = {
            "ок полпорции", "полпорции", "половину", "половина", "съем половину", "возьму половину",
        }
        cancel_phrases = {
            "не буду", "не буду есть", "передумал", "передумала", "пропущу",
        }
        if norm_confirm in (commit_phrases | half_phrases | cancel_phrases):
            check_pending = await repo.get_latest_meal_check(db, int(profile["id"]))
            if check_pending is not None:
                if norm_confirm in cancel_phrases:
                    await repo.resolve_pending_meal(db, int(check_pending["id"]), status="cancelled")
                    await message.answer(
                        f"Окей, «{check_pending.get('title') or 'блюдо'}» не записываю 👍",
                        reply_markup=main_menu_keyboard(profile),
                    )
                    return
                mult = 0.5 if norm_confirm in half_phrases else 1.0
                from services import inbox_service

                res = await inbox_service.commit_pending_meal(db, dict(profile), check_pending, mult=mult)
                rem = (res.get("advice") or {}).get("remaining") or {}
                rem_kcal = rem.get("kcal", "?")
                rem_p = rem.get("protein_g", "?")
                await message.answer(
                    f"🍽 Записала: <b>{_html.escape(str(res['title']))}</b> — ~{res['kcal']} ккал "
                    f"(Б {res['protein_g']:g} / Ж {res['fat_g']:g} / У {res['carbs_g']:g})\n"
                    f"Остаток на сегодня: <b>{rem_kcal} ккал</b> · белка {rem_p} г",
                    parse_mode="HTML",
                    reply_markup=main_menu_keyboard(profile),
                )
                return
    # быстрые намерения (только для legacy-режима; голые "ок"/"ok"/"👍" не перехватываем)
    legacy_pings_on = (
        int(profile.get("pulse_enabled") if profile.get("pulse_enabled") is not None else 1) == 0
        or int(profile.get("legacy_pings_enabled") or 0) == 1
    )
    intent = match_simple_intent(text) if legacy_pings_on and text.strip().lower() not in {"ок", "ok", "👍"} else None
    if intent:
        user = await ensure_user(db, message.from_user.id, message.from_user.full_name)
        today = local_date_str(utc_now(), user["timezone"])
        # пытаемся закрыть рутину
        await repo.ensure_user_tasks_for_date(db, user["id"], today)
        tasks = await repo.get_tasks_for_day(db, user["id"], today)
        target_task = next((t for t in tasks if t["status"] not in {"done", "skip"}), None)
        if target_task:
            status_map = {"done": "done", "skip": "skip", "later": "later"}
            await repo.upsert_user_task(db, user["id"], target_task["routine_id"], today, status=status_map[intent])
            if intent == "done":
                await repo.add_points(db, user["id"], 5, local_date=today)
            await message.answer(f"Отметила рутину как {intent}.", reply_markup=main_menu_keyboard(profile))
            return
        # если нет рутины — пытаемся с напоминаниями
        custom = await repo.list_custom_reminders(db, user["id"])
        status_map = {"done": "done", "skip": "skip", "later": "later"}
        for c in custom:
            await repo.log_custom_task(
                db,
                reminder_id=c["id"],
                user_id=user["id"],
                reminder_date=today,
                status=status_map[intent],
            )
            if intent == "done":
                await repo.add_points(db, user["id"], 3, local_date=today)
            await message.answer(f"Отметила: {c['title']} — {intent}.", reply_markup=main_menu_keyboard(profile))
            return
        # если вообще нечего отмечать — падаем дальше по логике

    # Проверим, не это ли чистое время (HH:MM) - тогда игнорируем (FSM обработает)
    time_only = re.match(r"^\s*\d{1,2}:\d{2}\s*$", text_original)
    if time_only:
        # Это время для какого-то FSM диалога (например, регистрация, настройки)
        # Если FSM не активен, просто сообщим пользователю
        await message.answer(
            "Это похоже на время. Если ты хотела изменить время подъёма/отбоя, зайди в Настройки (⚙️).",
            reply_markup=main_menu_keyboard(profile),
        )
        return

    # Все остальные свободные сообщения (включая покупки в холодильник и траты) разбираем через единый inbox
    await handle_free_text_inbox(message, db)
