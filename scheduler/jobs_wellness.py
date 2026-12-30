"""Wellness, finance, care, weight, home-plan, affirmation, and focus scheduler jobs."""

from __future__ import annotations

from collections import defaultdict
import datetime
import html as _html_mod
import json
from typing import Optional

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from scheduler.helpers import CARE_ITEMS_SPEC, _sleep_window_active
from utils.gender import button_label, done_button_label
from utils.logger import log_debug
from utils.profile import is_module_enabled, is_student_mode
from utils.time import format_date_display, format_time_local, local_date_str, parse_hhmm, should_trigger, tzinfo_from_string


def _hub():
    import scheduler.reminder as _mod

    return _mod


class _WellnessJobsMixin:
    async def _tick_wellness(self) -> None:
        hub = _hub()
        now_utc = hub.utc_now()
        rows = await hub.repo.list_wellness_users(self.conn, require_water_or_meal=True)
        if not rows:
            return
        for row in rows:
            user = dict(row["user"])
            wellness = dict(row["wellness"])
            student_mode = is_student_mode(user)
            local_date = local_date_str(now_utc, user["timezone"])
            if user["pause_until"] and local_date <= (user["pause_until"] or ""):
                continue
            if user.get("quiet_mode"):
                continue
            if _sleep_window_active(user, now_utc):
                continue
            water_times = (
                wellness.get("water_times", "11:00,16:00").split(",")
                if wellness.get("water_times")
                else []
            )
            meal_times = (
                wellness.get("meal_times", "13:00,19:00").split(",")
                if wellness.get("meal_times")
                else []
            )
            # Water reminders
            if wellness["water_enabled"] and is_module_enabled(user, "wellness"):
                for t in water_times:
                    key = f"{local_date}-{t}"
                    if wellness.get("water_last_key") == key:
                        continue
                    if should_trigger(now_utc, user["timezone"], t, window_minutes=2):
                        text = "💧 Напоминание: выпей стакан воды."
                        if wellness and wellness.get("tone") == "soft":
                            text += " Даже пару глотков — уже хорошо."
                        if wellness and wellness.get("tone") == "pushy":
                            text += " Сделай это сейчас."
                        keyboard = InlineKeyboardMarkup(
                            inline_keyboard=[
                                [
                                    InlineKeyboardButton(
                                        text="💧 Выпил!",
                                        callback_data=f"waterconfirm:{local_date}:yes",
                                    ),
                                    InlineKeyboardButton(
                                        text="⏰ Позже",
                                        callback_data=f"waterconfirm:{local_date}:later",
                                    ),
                                ]
                            ]
                        )
                        sent = await self._safe_send_message(
                            user, local_date, text, reply_markup=keyboard
                        )
                        if sent:
                            await hub.repo.upsert_wellness(
                                self.conn, user["id"], water_last_key=key
                            )
                            wellness["water_last_key"] = key
            # Meal reminders (only when legacy pings active; water works regardless)
            if wellness.get("meal_enabled") and not student_mode and self._legacy_pings_active(user) and (
                is_module_enabled(user, "kitchen") or is_module_enabled(user, "wellness")
            ):
                for t in meal_times:
                    key = f"{local_date}-{t}"
                    if wellness.get("meal_last_key") == key:
                        continue
                    if should_trigger(now_utc, user["timezone"], t, window_minutes=2):
                        # Персонализация по полу
                        gender = user.get("gender", "neutral")
                        if gender == "female":
                            ate_word = "ела"
                        elif gender == "male":
                            ate_word = "ел"
                        else:
                            ate_word = "ел(а)"

                        text = f"🍽 Привет! Ты {ate_word} за последние пару часов?\nДаже небольшой перекус даст тебе энергии 💪"
                        if wellness and wellness.get("tone") == "soft":
                            text += "\n\nЕсли сейчас не до этого — можно напомнить попозже."
                        if wellness and wellness.get("tone") == "pushy":
                            text += "\n\nНе откладывай — организму нужна энергия!"

                        keyboard = InlineKeyboardMarkup(
                            inline_keyboard=[
                                [
                                    InlineKeyboardButton(
                                        text="✅ Да!",
                                        callback_data=f"mealconfirm:{local_date}:yes",
                                    ),
                                    InlineKeyboardButton(
                                        text="⏰ Напомни попозже",
                                        callback_data=f"mealconfirm:{local_date}:later",
                                    ),
                                ]
                            ]
                        )
                        sent = await self._safe_send_message(
                            user, local_date, text, reply_markup=keyboard
                        )
                        if sent:
                            await hub.repo.upsert_wellness(
                                self.conn, user["id"], meal_last_key=key
                            )
                            wellness["meal_last_key"] = key

    async def _tick_bills(self) -> None:
        hub = _hub()
        users = await hub.repo.list_users(self.conn)
        now_utc = hub.utc_now()
        for user in users:
            user = dict(user)
            if is_student_mode(user) or not is_module_enabled(user, "home"):
                continue
            local_date = local_date_str(now_utc, user["timezone"])
            if user.get("pause_until") and local_date <= (user["pause_until"] or ""):
                continue
            if user.get("quiet_mode"):
                continue
            if _sleep_window_active(user, now_utc):
                continue
            bills = await hub.repo.bills_due_soon(self.conn, user["id"], local_date, days_ahead=3)
            if not bills:
                continue
            lines = [f"{b['title']}: до {b['due_date']} (~{b['amount']:.0f} ₽)" for b in bills]
            text = "📅 Счета скоро к оплате:\n" + "\n".join(lines)
            await self._safe_send_message(user, local_date, text)

    async def _tick_weekly_finance(self) -> None:
        """Раз в день в 09:00 UTC: если у пользователя сегодня воскресенье (локально), отправить недельный отчёт."""
        hub = _hub()
        dt_mod = hub.datetime
        now_utc = hub.utc_now()
        users = await hub.repo.list_users(self.conn)
        for user in users:
            user = dict(user)
            if is_student_mode(user) or not is_module_enabled(user, "home"):
                continue
            local_date = local_date_str(now_utc, user["timezone"])
            if user.get("pause_until") and local_date <= (user["pause_until"] or ""):
                continue
            if user.get("quiet_mode"):
                continue
            if _sleep_window_active(user, now_utc):
                continue
            tzinfo = tzinfo_from_string(user["timezone"])
            local_dt = now_utc.replace(tzinfo=dt_mod.timezone.utc).astimezone(tzinfo)
            # воскресенье локально
            if local_dt.weekday() != 6:
                continue
            expenses = await hub.repo.expenses_last_days(self.conn, user["id"], days=7)
            per_cat = defaultdict(float)
            total = 0.0
            for e in expenses:
                per_cat[e["category"]] += e["amount"]
                total += e["amount"]
            budget = await hub.repo.get_budget(self.conn, user["id"])
            month_total = await hub.repo.monthly_expense_sum(self.conn, user["id"])
            cat_limits = await hub.repo.list_budget_categories(self.conn, user["id"])
            cat_lines = []
            if cat_limits:
                spent_by_cat = await hub.repo.list_category_expense_sums_map(self.conn, user["id"], days=30)
                for c in cat_limits:
                    spent_cat = float(spent_by_cat.get(str(c["category"] or "").strip().lower(), 0.0))
                    over = "⚠️" if spent_cat > c["limit_amount"] > 0 else ""
                    cat_lines.append(f"{over}{c['category']}: {spent_cat:.0f}/{c['limit_amount']:.0f}")
            text = "Недельный отчёт по деньгам:\n"
            if total == 0:
                text += "Нет записей за 7 дней.\n"
            else:
                text += f"Всего за 7 дней: {total:.0f}\n" + "\n".join(f"- {cat}: {amt:.0f}" for cat, amt in per_cat.items())
            text += f"\nМесяц: {month_total:.0f}"
            if budget and budget["monthly_limit"] > 0:
                text += f" / лимит {budget['monthly_limit']:.0f}"
                if month_total > budget["monthly_limit"]:
                    text += " ⚠️ превысил лимит"
            if cat_lines:
                text += "\nКатегории:\n" + "\n".join(cat_lines)
            await self._safe_send_message(user, local_date, text)

    async def _reset_points_month(self) -> None:
        """Первое число — обнулить помесячные очки."""
        hub = _hub()
        current_month = hub.utc_now().strftime("%Y-%m")
        await hub.repo.reset_month_points(self.conn, current_month)

    async def _tick_care(self) -> None:
        """Раз в день напоминаем про здоровье/бумажки по интервалам."""
        hub = _hub()
        dt_mod = hub.datetime
        now_utc = hub.utc_now()
        users = await hub.repo.list_users(self.conn)
        for user in users:
            user = dict(user)
            if is_student_mode(user) or not is_module_enabled(user, "home"):
                continue
            local_date = local_date_str(now_utc, user["timezone"])
            if user.get("pause_until") and local_date <= (user["pause_until"] or ""):
                continue
            if user.get("quiet_mode"):
                continue
            if not self._legacy_pings_active(user):
                continue
            if _sleep_window_active(user, now_utc):
                continue
            today = dt_mod.date.fromisoformat(local_date)
            tzinfo = tzinfo_from_string(user["timezone"])
            if now_utc.replace(tzinfo=dt_mod.timezone.utc).astimezone(tzinfo).weekday() != 0:
                continue
            for col, days, text in CARE_ITEMS_SPEC:
                last = user.get(col) or ""
                due = True
                if last:
                    try:
                        last_dt = dt_mod.date.fromisoformat(last)
                        due = (today - last_dt).days >= days
                    except Exception:
                        due = True
                if due:
                    note_date = format_date_display(local_date)
                    kb = InlineKeyboardMarkup(
                        inline_keyboard=[
                            [InlineKeyboardButton(text="Отметить сделанным", callback_data=f"care:{col}:{local_date}")]
                        ]
                    )
                    await self._safe_send_message(
                        user, local_date, f"{text}\nДата сегодня: {note_date}", reply_markup=kb
                    )

    async def _tick_weight_prompt(self, now_utc: Optional[datetime.datetime] = None) -> int:
        """Утренние умные напоминания взвеситься + контроль пропусков в локальном окне подъёма."""
        hub = _hub()
        dt_mod = hub.datetime
        now = now_utc or hub.utc_now()
        users = await hub.repo.list_users(self.conn)
        sent_count = 0
        for user_row in users:
            user = dict(user_row)
            if is_student_mode(user) or not is_module_enabled(user, "wellness"):
                continue
            goal = str(user.get("weight_goal") or "loss").strip().lower()
            if goal == "mindful":
                continue
            tz = str(user.get("timezone") or "UTC")
            local_date = local_date_str(now, tz)
            if user.get("pause_until") and local_date <= (user["pause_until"] or ""):
                continue
            if user.get("quiet_mode"):
                continue
            if _sleep_window_active(user, now) or hub.pulse_service._confirmed_sleep_active(user, now):
                continue
            if hub.pulse_service.is_day_off(user, local_date):
                continue
            if str(user.get("weight_skip_until") or "").strip() >= local_date:
                continue

            last = str(user.get("last_weight_prompt") or "").strip()
            if last == local_date:
                continue

            local_hhmm = format_time_local(now, tz)
            now_t = parse_hhmm(local_hhmm)
            eff_wake, _, _ = hub.pulse_service.get_effective_schedule(user, local_date)
            wake_t = parse_hhmm(eff_wake) or dt_mod.time(8, 0)
            if now_t is None:
                continue
            now_m = now_t.hour * 60 + now_t.minute
            wake_m = wake_t.hour * 60 + wake_t.minute
            if not (0 <= ((now_m - wake_m) % (24 * 60)) <= 150):
                continue

            uid = int(user["id"])
            if await hub.pulse_service.is_user_in_pulse_silence(self.conn, uid, local_date):
                continue
            today_d = dt_mod.date.fromisoformat(local_date)
            latest = await hub.repo.get_latest_weight(self.conn, uid)
            days_since: Optional[int] = None
            if latest is None:
                eq = hub.repo.get_user_equipment(user)
                has_profile = ("smart_scales" in eq) or float(user.get("height_cm") or 0) > 0
                if not has_profile:
                    continue
                if last:
                    try:
                        if (today_d - dt_mod.date.fromisoformat(last)).days < 7:
                            continue
                    except Exception:
                        pass
            else:
                raw_c = str(latest.get("created_at") or "").strip().rstrip("Z")
                try:
                    c_dt = dt_mod.datetime.fromisoformat(raw_c)
                    if c_dt.tzinfo is not None:
                        c_dt = c_dt.astimezone(dt_mod.timezone.utc).replace(tzinfo=None)
                    latest_local = local_date_str(c_dt, tz)
                    days_since = (today_d - dt_mod.date.fromisoformat(latest_local)).days
                except Exception:
                    days_since = 3
                if days_since < 3:
                    continue

            coach = str(user.get("coach_mode") or "balanced").strip().lower()
            cards = hub.coach_knowledge.select_coach_principles(
                {"missed_weigh_in": True, "weight_goal": goal},
                "взвешивание весы",
                limit=1,
            )
            tip_line = f"\n\n<i>💡 {_html_mod.escape(cards[0]['action_rule'])}</i>" if cards else ""

            since_7d = (today_d - dt_mod.timedelta(days=6)).isoformat()
            already_fined_7d = (
                await hub.repo.has_karma_event_recent(self.conn, uid, "weigh_in_missed", since_7d)
                if (days_since is not None and days_since >= 7 and coach != "gentle")
                else True
            )
            should_fine = days_since is not None and days_since >= 7 and coach != "gentle" and not already_fined_7d
            if days_since is not None and days_since >= 7 and coach != "gentle":
                k_state_now = await hub.repo.get_or_create_karma_state(self.conn, uid)
                cur_score = int(k_state_now.get("score") if k_state_now.get("score") is not None else 70)
                if cur_score <= 0:
                    should_fine = False
                if should_fine:
                    sick_now = hub.karma_service.is_sick_freeze_active(user, now)
                    karma_line = (
                        "<b>(заморозка ЧП защитила карму)</b> "
                        if sick_now
                        else f"<b>Карма -5 → {max(0, cur_score - 5)}/100.</b> "
                    )
                else:
                    karma_line = ""
                msg = (
                    f"⚖ <b>Неделя без весов ({days_since} дн.)!</b>\n"
                    f"{karma_line}Когда прячешься от цифр, легко незаметно откатиться на пару кг.\n"
                    "Встань на весы натощак и скинь скрин/файл Xiaomi прямо сюда в чат."
                    f"{tip_line}"
                )
            elif days_since is None:
                msg = (
                    "⚖ <b>Утренний чекпоинт весов</b>\n"
                    "Сделай первый замер натощак и пришли скрин/файл из Xiaomi (или число) — "
                    "я пересчитаю КБЖУ под реальный состав тела."
                    f"{tip_line}"
                )
            else:
                msg = (
                    f"⚖ <b>Утреннее взвешивание</b> (прошло {days_since} дн.)\n"
                    "Утром натощак — самая честная цифра. Скинь отчёт/скрин Xiaomi прямо сюда, "
                    "чтобы сверить тренд жира, воды и мышц."
                    f"{tip_line}"
                )

            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text="📸 Загрузить весы", callback_data="fit:scale_add"),
                        InlineKeyboardButton(text="⏭ Позже", callback_data="fit:weigh_skip"),
                    ]
                ]
            )
            sent = await self._safe_send_message(
                user,
                local_date,
                msg,
                reply_markup=kb,
                parse_mode="HTML",
            )
            if sent:
                if should_fine:
                    await hub.karma_service.record_karma_event(
                        self.conn,
                        user,
                        domain="tasks",
                        event_type="weigh_in_missed",
                        delta=-5,
                        reason="Пропуск весов 7+ дней",
                        now_utc=now,
                    )
                await hub.repo.update_weight_prompt(self.conn, uid, local_date)
                sent_count += 1
        return sent_count

    async def _weekly_home_plan(self, now_utc: Optional[datetime.datetime] = None) -> None:
        """По воскресеньям присылать план по дому на неделю."""
        hub = _hub()
        dt_mod = hub.datetime
        now = now_utc or hub.utc_now()
        users = await hub.repo.list_users(self.conn)
        for user in users:
            user = dict(user)
            if is_student_mode(user):
                continue
            today = local_date_str(now, user["timezone"])
            if user.get("pause_until") and today <= (user["pause_until"] or ""):
                continue
            if user.get("quiet_mode"):
                continue
            tzinfo = tzinfo_from_string(user["timezone"])
            local_dt = now.replace(tzinfo=dt_mod.timezone.utc).astimezone(tzinfo)
            if local_dt.weekday() != 6:
                continue
            if is_module_enabled(user, "home"):
                await hub.repo.fast_forward_stale_regular_tasks(
                    self.conn,
                    int(user["id"]),
                    today,
                    max_overdue_days=30,
                    reset_to_frequency=True,
                )
            await hub.repo.ensure_regular_tasks(self.conn, user["id"], today)
            tasks = await hub.repo.list_regular_tasks(self.conn, user["id"], due_only=False)
            ideas = [
                dict(r)
                for r in await hub.repo.list_journal_entries(self.conn, user["id"], entry_type="idea", limit=4)
            ]
            if not tasks and not ideas:
                continue
            lines: list[str] = []
            if tasks:
                lines.append("🏠 <b>План по дому на неделю:</b>")
                for t in tasks:
                    lines.append(f"• {_html_mod.escape(str(t['title']))} — до {t['next_due_date']}")
            if ideas:
                if lines:
                    lines.append("")
                lines.append("💡 <b>Твои идеи и цели (перевести в задачу на неделю?):</b>")
                for idx, idea in enumerate(ideas, 1):
                    txt = str(idea.get("title") or idea.get("user_text") or "").strip()
                    if txt:
                        lines.append(f"{idx}. {_html_mod.escape(txt)}")
            kb_rows = [
                [
                    InlineKeyboardButton(
                        text=f"➡️ В задачу: {str(idea.get('title') or idea.get('user_text') or 'Идея')[:22]}",
                        callback_data=f"diary:to_task:{idea['id']}",
                    )
                ]
                for idea in ideas[:3]
            ]
            kb = InlineKeyboardMarkup(inline_keyboard=kb_rows) if kb_rows else None
            await self._safe_send_message(user, today, "\n".join(lines), reply_markup=kb, parse_mode="HTML")

    async def _tick_affirmations(self) -> None:
        """Отправка аффирмаций по расписанию пользователя."""
        from services.knowledge import get_knowledge_service

        hub = _hub()
        dt_mod = hub.datetime
        now_utc = hub.utc_now()
        rows = await hub.repo.list_wellness_users(self.conn, require_affirm=True)
        if not rows:
            return

        for row in rows:
            user = dict(row["user"])
            wellness = dict(row["wellness"])
            local_date = local_date_str(now_utc, user["timezone"])

            # Проверяем паузу
            if user["pause_until"] and local_date <= (user["pause_until"] or ""):
                continue
            if user.get("quiet_mode"):
                continue
            if _sleep_window_active(user, now_utc):
                continue

            # Проверяем включены ли аффирмации и не выключен ли affirm_mode
            if not wellness.get("affirm_enabled", 0):
                continue
            affirm_mode = str(wellness.get("affirm_mode") or "off").strip().lower()
            if affirm_mode == "off":
                continue
            if await hub.pulse_service.is_user_in_pulse_silence(self.conn, int(user["id"]), local_date):
                continue

            # Получаем часы отправки
            affirm_hours_raw = wellness.get("affirm_hours", "[9]")
            try:
                affirm_hours = json.loads(affirm_hours_raw) if affirm_hours_raw else [9]
            except Exception:
                affirm_hours = [9]

            # Проверяем локальное время
            tzinfo = tzinfo_from_string(user["timezone"])
            local_dt = now_utc.replace(tzinfo=dt_mod.timezone.utc).astimezone(tzinfo)
            current_hour = local_dt.hour

            # Проверяем попадает ли час в список
            if current_hour not in affirm_hours:
                continue

            # Создаём ключ для предотвращения повторной отправки
            affirm_key = f"affirm:{local_date}:{current_hour}"
            last_key = wellness.get("affirm_last_key", "")
            if last_key == affirm_key:
                continue

            # Получаем категории
            categories_raw = wellness.get("affirm_categories", '["motivation","calm"]')
            try:
                categories = json.loads(categories_raw) if categories_raw else ["motivation", "calm"]
            except Exception:
                categories = ["motivation", "calm"]

            # Получаем аффирмацию
            ks = get_knowledge_service()
            affirmation = ks.get_random_affirmation(categories=categories)

            if not affirmation:
                continue

            # Отправляем
            keyboard = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text="🌟 Ещё одну", callback_data="affirm:more"),
                        InlineKeyboardButton(text="💚 Спасибо", callback_data="affirm:thanks"),
                    ]
                ]
            )

            sent = await self._safe_send_message(
                user, local_date, affirmation, reply_markup=keyboard
            )
            if not sent:
                continue

            # Сохраняем ключ
            await hub.repo.upsert_wellness(self.conn, user["id"], affirm_last_key=affirm_key)
            log_debug(
                f"[affirmations] sent to user={user['id']} hour={current_hour} date={local_date}"
            )

    async def _tick_focus(self) -> None:
        hub = _hub()
        dt_mod = hub.datetime
        now_utc = hub.utc_now()
        sessions = await hub.repo.list_active_focus_sessions(self.conn)
        if not sessions:
            return
        users_map = await hub.repo.list_users_by_ids(
            self.conn, [int(s["user_id"]) for s in sessions]
        )
        for session in sessions:
            user_row = users_map.get(int(session["user_id"]))
            if not user_row:
                continue
            user = dict(user_row)
            local_date = local_date_str(now_utc, user["timezone"])
            if user["pause_until"] and local_date <= (user["pause_until"] or ""):
                continue
            try:
                checkin_ts = dt_mod.datetime.fromisoformat(session["checkin_ts"])
                end_ts = dt_mod.datetime.fromisoformat(session["end_ts"])
            except Exception:
                continue

            if not session.get("checkin_sent") and now_utc >= checkin_ts:
                text = f"Середина сессии «{session['task_title']}». Ты в плане?"
                keyboard = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(
                                text=button_label(user, "✅ В плане", "✅ В плане", "✅ В плане"),
                                callback_data=f"cafe:checkin:ok:{session['id']}",
                            ),
                            InlineKeyboardButton(
                                text=button_label(user, "⚠️ Сбился", "⚠️ Сбилась", "⚠️ Сбился(ась)"),
                                callback_data=f"cafe:checkin:off:{session['id']}",
                            ),
                        ]
                    ]
                )
                sent = await self._safe_send_message(
                    user, local_date, text, reply_markup=keyboard
                )
                if sent:
                    await hub.repo.mark_focus_checkin_sent(self.conn, session["id"])

            if not session.get("end_sent") and now_utc >= end_ts:
                text = f"Время вышло. Как итог по «{session['task_title']}»?"
                keyboard = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(
                                text=done_button_label(user),
                                callback_data=f"cafe:finish:done:{session['id']}",
                            ),
                            InlineKeyboardButton(
                                text=button_label(user, "🟡 Частично", "🟡 Частично", "🟡 Частично"),
                                callback_data=f"cafe:finish:partial:{session['id']}",
                            ),
                        ],
                        [
                            InlineKeyboardButton(
                                text=button_label(user, "❌ Не сделал", "❌ Не сделала", "❌ Не сделал(а)"),
                                callback_data=f"cafe:finish:fail:{session['id']}",
                            )
                        ],
                    ]
                )
                sent = await self._safe_send_message(
                    user, local_date, text, reply_markup=keyboard
                )
                if sent:
                    await hub.repo.mark_focus_end_sent(self.conn, session["id"])

            if session.get("end_sent") and not session.get("result"):
                grace = end_ts + dt_mod.timedelta(minutes=30)
                if now_utc >= grace:
                    await hub.repo.complete_focus_session(self.conn, session["id"], "missed")
                    strikes = await hub.repo.update_focus_strikes(self.conn, user["id"], 1)
                    if strikes >= 2:
                        cooldown_until = (
                            now_utc + dt_mod.timedelta(hours=6)
                        ).isoformat()
                        await hub.repo.set_focus_cooldown(
                            self.conn, user["id"], cooldown_until
                        )
