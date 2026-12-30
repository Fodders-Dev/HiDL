"""Proactive scheduler jobs: sleep mode, daily brief, pending meals, nutrition evening, vault alerts, day agent, weekly review."""

from __future__ import annotations

import datetime
import html as _html_mod
from typing import Optional, Tuple

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from scheduler.helpers import (
    VAULT_KIND_ICONS,
    _delta_minutes,
    _hhmm_to_min,
    _min_to_hhmm,
    _sleep_window_active,
    in_evening_window,
)
from utils.profile import is_module_enabled, is_student_mode
from utils.time import format_time_local, local_date_str, parse_hhmm, should_trigger


def _hub():
    import scheduler.reminder as _mod

    return _mod


class _ProactiveJobsMixin:
    async def _maybe_shift_sleep(self, user: dict, local_date: str) -> None:
        hub = _hub()
        dt_mod = hub.datetime
        target_sleep = user.get("sleep_target_sleep")
        target_wake = user.get("sleep_target_wake")
        if not target_sleep or not target_wake:
            return
        shift_step = int(user.get("sleep_shift_step") or 30)
        shift_every = max(1, int(user.get("sleep_shift_every") or 2))
        last_shift = user.get("sleep_last_shift_date") or ""
        if last_shift:
            try:
                last_dt = dt_mod.date.fromisoformat(last_shift)
                current_dt = dt_mod.date.fromisoformat(local_date)
                if (current_dt - last_dt).days < shift_every:
                    return
            except Exception:
                pass

        current_sleep = user.get("sleep_time") or target_sleep
        current_wake = user.get("wake_up_time") or target_wake
        cur_sleep_min = _hhmm_to_min(current_sleep)
        cur_wake_min = _hhmm_to_min(current_wake)
        tgt_sleep_min = _hhmm_to_min(target_sleep)
        tgt_wake_min = _hhmm_to_min(target_wake)
        if None in (cur_sleep_min, cur_wake_min, tgt_sleep_min, tgt_wake_min):
            return

        delta_sleep = _delta_minutes(cur_sleep_min, tgt_sleep_min)
        delta_wake = _delta_minutes(cur_wake_min, tgt_wake_min)
        if delta_sleep == 0 and delta_wake == 0:
            return

        step_sleep = max(-shift_step, min(shift_step, delta_sleep))
        step_wake = max(-shift_step, min(shift_step, delta_wake))
        new_sleep = _min_to_hhmm(cur_sleep_min + step_sleep)
        new_wake = _min_to_hhmm(cur_wake_min + step_wake)

        await hub.repo.update_user_schedule(self.conn, user["id"], new_wake, new_sleep)
        await hub.repo.update_sleep_last_shift(self.conn, user["id"], local_date)

    async def _tick_sleep_mode(self) -> None:
        hub = _hub()
        dt_mod = hub.datetime
        now_utc = hub.utc_now()
        users = await hub.repo.list_users(self.conn)
        for user_row in users:
            user = dict(user_row)
            if not user.get("sleep_mode_enabled") or not is_module_enabled(user, "wellness"):
                continue
            local_date = local_date_str(now_utc, user["timezone"])
            if user["pause_until"] and local_date <= (user["pause_until"] or ""):
                continue
            if user.get("quiet_mode"):
                continue
            if not self._legacy_pings_active(user):
                continue

            await self._maybe_shift_sleep(user, local_date)

            target_sleep = user.get("sleep_target_sleep") or user.get("sleep_time") or "23:00"
            target_wake = user.get("sleep_target_wake") or user.get("wake_up_time") or "08:00"

            evening_sent = user.get("sleep_last_evening_date") == local_date
            if not evening_sent:
                try:
                    dt_sleep = dt_mod.datetime.strptime(target_sleep, "%H:%M")
                    dt_target = dt_sleep - dt_mod.timedelta(minutes=75)
                    target_time = dt_target.strftime("%H:%M")
                except Exception:
                    target_time = "21:30"
                if should_trigger(now_utc, user["timezone"], target_time, window_minutes=10):
                    text = "🌙 Время замедляться. Давай мягко свернем день, чтобы уснуть вовремя."
                    kb = InlineKeyboardMarkup(
                        inline_keyboard=[
                            [
                                InlineKeyboardButton(text="Ок, начинаю", callback_data="sleep:evening:ok"),
                                InlineKeyboardButton(text="Сегодня позже", callback_data="sleep:evening:later"),
                            ]
                        ]
                    )
                    sent = await self._safe_send_message(user, local_date, text, reply_markup=kb)
                    if sent:
                        await hub.repo.update_sleep_ping(self.conn, user["id"], "evening", local_date)

            morning_sent = user.get("sleep_last_morning_date") == local_date
            if not morning_sent and should_trigger(now_utc, user["timezone"], target_wake, window_minutes=15):
                text = "☀️ Доброе утро. Мягкий старт: вода + свет/движение 2 минуты."
                kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(text="Я встал(а)", callback_data="sleep:morning:up"),
                            InlineKeyboardButton(text="Ещё 10 мин", callback_data="sleep:morning:snooze"),
                        ]
                    ]
                )
                sent = await self._safe_send_message(user, local_date, text, reply_markup=kb)
                if sent:
                    await hub.repo.update_sleep_ping(self.conn, user["id"], "morning", local_date)

    async def _tick_daily_brief(self) -> None:
        hub = _hub()
        now_utc = hub.utc_now()
        users = await hub.repo.list_users(self.conn)
        for user_row in users:
            user = dict(user_row)
            if not is_module_enabled(user, "wellness"):
                continue
            local_date = local_date_str(now_utc, user["timezone"])
            if user["pause_until"] and local_date <= (user["pause_until"] or ""):
                continue
            if user.get("quiet_mode"):
                continue
            if not self._legacy_pings_active(user):
                continue
            if _sleep_window_active(user, now_utc):
                continue
            if user.get("daily_brief_last_date") == local_date:
                continue

            wake_time = user.get("wake_up_time") or "08:00"
            if not should_trigger(now_utc, user["timezone"], wake_time, window_minutes=30):
                continue

            plan = await hub.repo.get_day_plan(self.conn, user["id"], local_date)
            if plan:
                # если у пользователя уже есть план, он получит отдельный утренний пинг
                continue

            morning = await hub.repo.get_routine_by_key(self.conn, "morning")
            steps = []
            if morning:
                steps_rows = await hub.repo.list_routine_steps_for_routine(
                    self.conn, user["id"], morning["id"]
                )
                steps = [dict(r).get("title") for r in steps_rows if dict(r).get("title")]
            if not steps:
                steps = [
                    "Стакан воды",
                    "Открыть окно на 2–5 минут",
                    "Выбрать 1 главное дело на сегодня",
                ]

            focus_steps = steps[:3]
            micro = focus_steps[0] if focus_steps else "Сделать один маленький шаг"
            lines = ["☀️ Коротко на сегодня:"]
            for item in focus_steps:
                lines.append(f"• {item}")
            lines.append(f"Микро‑шаг: {micro}")

            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="📅 Сегодня", callback_data="today:menu")],
                ]
            )

            sent = await self._safe_send_message(user, local_date, "\n".join(lines), reply_markup=kb)
            if sent:
                await hub.repo.update_daily_brief_sent(self.conn, user["id"], local_date)

    async def _tick_pending_meals(self, now_utc: Optional[datetime.datetime] = None) -> int:
        """Тихо зафиксировать просроченные черновики КБЖУ, если пользователь не стал уточнять."""
        hub = _hub()
        now = now_utc or hub.utc_now()
        due_rows = await hub.repo.list_due_pending_meals(self.conn, now_utc=now)
        if not due_rows:
            return 0
        users_map = await hub.repo.list_users_by_ids(
            self.conn, [int(r["user_id"]) for r in due_rows]
        )
        committed = 0
        for row in due_rows:
            uid = int(row["user_id"])
            user_row = users_map.get(uid)
            if not user_row or is_student_mode(user_row) or not (
                is_module_enabled(user_row, "kitchen") or is_module_enabled(user_row, "wellness")
            ):
                await hub.repo.resolve_pending_meal(self.conn, int(row["id"]), status="cancelled")
                continue
            await hub.inbox_service.commit_pending_meal(
                self.conn,
                dict(user_row),
                row,
                mult=1.0,
                status="auto_committed",
                now_utc=now,
            )
            committed += 1
        return committed

    async def _tick_nutrition_evening(self, now_utc: Optional[datetime.datetime] = None) -> int:
        """Один короткий вечерний разбор дня по КБЖУ, цели и движению (не чаще 1 раза/день)."""
        hub = _hub()
        now = now_utc or hub.utc_now()
        users = await hub.repo.list_users(self.conn)
        sent_count = 0
        for user_row in users:
            user = dict(user_row)
            if is_student_mode(user) or not is_module_enabled(user, "wellness"):
                continue
            if not int(user.get("nutrition_checkin_enabled", 1)):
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
            if str(user.get("nutrition_checkin_last_date") or "") == local_date:
                continue
            if _sleep_window_active(user, now) or hub.pulse_service._confirmed_sleep_active(user, now):
                continue

            local_hhmm = format_time_local(now, tz)
            now_t = parse_hhmm(local_hhmm)
            _, eff_sleep, _ = hub.pulse_service.get_effective_schedule(user, local_date)
            sleep_t = parse_hhmm(eff_sleep)
            if now_t is None or sleep_t is None:
                continue
            now_m = now_t.hour * 60 + now_t.minute
            sleep_m = sleep_t.hour * 60 + sleep_t.minute
            if sleep_m < now_m and sleep_m <= 360:
                sleep_m += 24 * 60
            mins_left = sleep_m - now_m
            if not (60 <= mins_left <= 135):
                continue

            uid = int(user["id"])
            advice = await hub.fitness_nutrition.get_daily_nutrition_advice(self.conn, user, now_utc=now)
            week = await hub.repo.workout_stats_week(self.conn, uid, local_date)
            meals_cnt = int(advice["eaten"].get("meals_count") or 0)
            kcal_burned_today = int(week.get("today_kcal_burned") or 0)
            if meals_cnt == 0 and kcal_burned_today == 0 and advice["targets"].get("is_estimated", True):
                continue

            tgt = advice["targets"]
            eat = advice["eaten"]
            rem = advice["remaining"]
            coach = str(user.get("coach_mode") or "balanced").strip().lower()

            if coach == "gentle":
                tail = (
                    f"Остаток ~{rem['kcal']} ккал — если голодно, выбери спокойный лёгкий перекус."
                    if meals_cnt > 0
                    else "Если забылось отметить еду — ничего страшного, главное высыпайся!"
                )
                head = "🌙 <b>Мягкий вечерний итог дня</b>"
            elif coach == "strict":
                p_miss = int(rem["protein_g"])
                tail = (
                    f"По белку недобор {p_miss} г — завтра докинь белка в первый приём пищи!"
                    if p_miss >= 25
                    else "По КБЖУ и белку держишь хороший ориентир, так держать!"
                )
                head = "🔥 <b>Вечерний чекпоинт тренера</b>"
            else:
                tail = advice["summary_line"]
                head = "🎯 <b>Вечерний разбор дня</b>"

            late_night = now_t.hour >= 21 or now_t.hour < 5
            mov_txt = (
                f"Движение сегодня: ~{kcal_burned_today} ккал"
                if kcal_burned_today > 0
                else (
                    "Движение: на сегодня фокус на сон, 3-мин старт перенеси на завтра утром"
                    if late_night
                    else "Движение: ещё можно успеть 3-минутный микро-старт"
                )
            )
            karma_note = ""
            karma_event_spec: Optional[Tuple[str, str, int, str]] = None
            k_state_now = await hub.repo.get_or_create_karma_state(self.conn, uid)
            cur_score = int(k_state_now.get("score") if k_state_now.get("score") is not None else 70)
            sick_now = hub.karma_service.is_sick_freeze_active(user, now)
            if meals_cnt > 0 and float(eat.get("protein_g") or 0) >= float(tgt["protein_g"]) * 0.8 and int(eat["kcal"]) <= int(tgt["kcal"]) + 150:
                if not await hub.repo.has_karma_event_today(self.conn, uid, local_date, "nutrition_on_track"):
                    karma_event_spec = ("food", "nutrition_on_track", 3, "Точный день по КБЖУ")
                    preview_after = cur_score if sick_now else min(100, cur_score + 3)
                    karma_note = f"\n✨ <b>+3 кармы за точный день по КБЖУ</b> ({preview_after}/100)"
            elif coach == "strict" and int(week.get("count") or 0) == 0 and (
                int(eat["kcal"]) > int(tgt["kcal"]) + 250 or (meals_cnt == 0 and not tgt.get("is_estimated", True))
            ):
                if not sick_now and not await hub.repo.has_karma_event_today(
                    self.conn, uid, local_date, "fitness_discipline_miss"
                ):
                    karma_event_spec = ("tasks", "fitness_discipline_miss", -4, "Сбой режима питания/движения")
                    preview_after = max(0, cur_score - 4)
                    karma_note = (
                        f"\n⚠️ <b>Карма -4 → {preview_after}/100:</b> "
                        "завтра правило «Никогда не пропускай дважды» — начни с 3-мин старта и белковой еды."
                    )

            wellness_row = await hub.repo.get_wellness(self.conn, uid)
            meal_prof = str((dict(wellness_row) if wellness_row else {}).get("meal_profile") or "")
            cards = hub.coach_knowledge.select_coach_principles(
                {
                    "week_workouts": week,
                    "nutrition_advice": advice,
                    "meal_profile": meal_prof,
                    "weight_goal": goal,
                },
                limit=1,
            )
            coach_tip = f"\n📚 <i>{_html_mod.escape(cards[0]['action_rule'])}</i>" if cards else ""

            msg = (
                f"{head}\n"
                f"🍽 КБЖУ: <b>{eat['kcal']}</b> / {tgt['kcal']} ккал (Б {eat['protein_g']:g}/{tgt['protein_g']}г)\n"
                f"🏃 {mov_txt}\n"
                f"💡 {tail}{karma_note}{coach_tip}"
            )
            second_btn = (
                InlineKeyboardButton(text="🌙 Сон и карма", callback_data="pulse:hub")
                if late_night
                else InlineKeyboardButton(text="🫠 3 мин сейчас", callback_data="fit:lazy")
            )
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today"),
                        second_btn,
                    ]
                ]
            )
            sent = await self._safe_send_message(user, local_date, msg, reply_markup=kb, parse_mode="HTML")
            if sent:
                if karma_event_spec is not None:
                    ev_dom, ev_type, ev_delta, ev_reason = karma_event_spec
                    if ev_delta > 0:
                        await hub.repo.add_points(self.conn, uid, ev_delta, local_date=local_date)
                    await hub.karma_service.record_karma_event(
                        self.conn,
                        user,
                        domain=ev_dom,
                        event_type=ev_type,
                        delta=ev_delta,
                        reason=ev_reason,
                        now_utc=now,
                    )
                await hub.repo.update_user_coach_settings(
                    self.conn, uid, nutrition_checkin_last_date=local_date
                )
                sent_count += 1
        return sent_count

    async def _tick_life_vault_alerts(self, now_utc: Optional[datetime.datetime] = None) -> int:
        """Ежечасный тик предупреждений «Памяти жизни» (гарантии, подписки, аптечка, ДР) за 14/3/0 дней."""
        hub = _hub()
        dt_mod = hub.datetime
        now = now_utc or hub.utc_now()
        now_naive = now.astimezone(dt_mod.timezone.utc).replace(tzinfo=None) if now.tzinfo else now
        cur = await self.conn.execute(
            "SELECT 1 FROM life_vault_items WHERE status = 'active' AND event_date <> '' LIMIT 1"
        )
        if not await cur.fetchone():
            return 0
        today_utc = now_naive.date()
        until_utc = today_utc + dt_mod.timedelta(days=14)
        rows = await hub.repo.list_upcoming_vault_alerts(
            self.conn,
            today_str=today_utc.isoformat(),
            until_str=(until_utc + dt_mod.timedelta(days=1)).isoformat(),
            limit=50,
        )
        users_map = (
            await hub.repo.list_users_by_ids(self.conn, [int(r["user_id"]) for r in rows])
            if rows
            else {}
        )
        sent_count = 0
        for row in rows:
            kind = str(row.get("kind") or "place")
            u_row = users_map.get(int(row["user_id"]))
            if u_row and not (
                is_module_enabled(u_row, "home")
                or (kind == "health_doc" and is_module_enabled(u_row, "wellness"))
            ):
                continue
            tz = str(row.get("timezone") or "UTC")
            local_today = local_date_str(now_naive, tz)
            ev_date = str(row.get("event_date") or "").strip()
            if not ev_date:
                continue
            try:
                days_left = (dt_mod.date.fromisoformat(ev_date) - dt_mod.date.fromisoformat(local_today)).days
            except ValueError:
                continue
            if days_left < 0 or days_left > 14:
                continue
            if days_left == 0:
                horizon = "today"
                when_txt = "сегодня"
            elif days_left <= 3:
                horizon = "3d"
                when_txt = f"через {days_left} дн."
            else:
                horizon = "14d"
                when_txt = f"через {days_left} дн."
            alert_key = f"{ev_date}:{horizon}"
            meta = dict(row.get("meta") or {})
            if meta.get("alert_sent_key") == alert_key:
                continue
            if (row.get("pause_until") and local_today <= str(row["pause_until"])) or row.get("quiet_mode"):
                continue

            kind = str(row.get("kind") or "place")
            head = VAULT_KIND_ICONS.get(kind, "🧠 Память жизни")
            sub = f" ({_html_mod.escape(str(row['subject']))})" if row.get("subject") else ""
            msg = (
                f"{head}: <b>{_html_mod.escape(str(row.get('title') or ''))}</b>{sub}\n"
                f"📅 Дата: {ev_date} ({when_txt})."
            )
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="🏠 Открыть запись", callback_data=f"vault:view:{int(row['id'])}:{kind}:0")],
                ]
            )
            user_stub = {"id": int(row["user_id"]), "telegram_id": int(row["telegram_id"])}
            sent = await self._safe_send_message(user_stub, local_today, msg, reply_markup=kb, parse_mode="HTML")
            if sent:
                await hub.repo.mark_vault_alert_sent(self.conn, int(row["id"]), alert_key)
                sent_count += 1
        return sent_count

    async def _tick_day_agent(self, now_utc: Optional[datetime.datetime] = None) -> int:
        """Проактивные пинки Личного Агента дня: утренний график + старт каждого блока."""
        pre = await self.conn.execute(
            "SELECT 1 FROM agent_profiles WHERE enabled = 1 AND proactive_enabled = 1 LIMIT 1"
        )
        if not await pre.fetchone():
            return 0
        hub = _hub()
        now = now_utc or hub.utc_now()
        user_ids = await hub.repo.list_proactive_agent_user_ids(self.conn)
        if not user_ids:
            return 0
        users_map = await hub.repo.list_users_by_ids(self.conn, user_ids)
        sent_count = 0

        for uid in user_ids:
            user_row = users_map.get(int(uid))
            if not user_row:
                continue
            user = dict(user_row)
            tz = str(user.get("timezone") or "UTC")
            local_today = local_date_str(now, tz)
            if user.get("quiet_mode") or (user.get("pause_until") and local_today <= str(user["pause_until"])):
                continue
            if _sleep_window_active(user, now):
                continue

            now_hhmm = format_time_local(now, tz)
            now_m = hub.day_agent_service.hhmm_to_minutes(now_hhmm, 12 * 60)

            # Не дёргаем во время активной занятой встречи календаря
            busy_now = False
            try:
                events = await hub.calendar_service.get_unified_events_for_date(self.conn, uid, local_today)
                for ev in events:
                    if ev.get("is_all_day") or not ev.get("is_busy", 1):
                        continue
                    s_m = hub.day_agent_service.hhmm_to_minutes(ev.get("start_time"), -1)
                    e_m = hub.day_agent_service.hhmm_to_minutes(ev.get("end_time"), -1)
                    if 0 <= s_m <= now_m < e_m:
                        busy_now = True
                        break
            except Exception:
                busy_now = False
            if busy_now:
                continue

            profile = await hub.repo.get_or_create_agent_profile(self.conn, uid)
            wake_str, sleep_str, _ = hub.pulse_service.get_effective_schedule(user, local_today)

            # 1. Утренний брифинг дня (1 раз за день после подъёма)
            if (
                str(profile.get("last_morning_brief_date") or "") != local_today
                and should_trigger(now, tz, wake_str, window_minutes=15)
            ):
                from handlers.day_agent import render_agent_hub

                txt, kb = await render_agent_hub(self.conn, user, now_utc=now)
                sent = await self._safe_send_message(user, local_today, txt, reply_markup=kb, parse_mode="HTML")
                if sent:
                    await hub.repo.update_agent_profile(self.conn, uid, last_morning_brief_date=local_today)
                    sent_count += 1
                    continue

            # 1b. Вечернее закрытие дня (за 45–15 мин до отбоя, 1 раз за день)
            sleep_m = hub.day_agent_service.hhmm_to_minutes(sleep_str, 23 * 60)
            if in_evening_window(now_m, sleep_m) and str(profile.get("last_evening_review_date") or "") != local_today:
                from handlers.day_agent import render_evening_review_view

                ev_txt, ev_kb = await render_evening_review_view(self.conn, user, now_utc=now)
                sent_ev = await self._safe_send_message(
                    user, local_today, ev_txt, reply_markup=ev_kb, parse_mode="HTML"
                )
                if sent_ev:
                    await hub.repo.update_agent_profile(self.conn, uid, last_evening_review_date=local_today)
                    sent_count += 1
                    continue

            # 2. Старт-коуч для запланированных блоков (в окне 0..5 мин от start_time)
            blocks = await hub.repo.list_agent_blocks(self.conn, uid, local_today)
            for blk in blocks:
                if blk.get("status") != "planned" or str(blk.get("notified_at") or "").strip():
                    continue
                b_start = hub.day_agent_service.hhmm_to_minutes(blk.get("start_time"), -1)
                if b_start < 0 or not (0 <= now_m - b_start <= 5):
                    continue
                pb = await hub.day_agent_service.get_or_build_playbook(self.conn, user, blk)
                bid = int(blk["id"])
                k_icon = hub.day_agent_service.KIND_ICONS.get(str(blk.get("block_kind")), "🎯")
                msg_txt = (
                    f"🎬 <b>Пора вкатиться ({_html_mod.escape(str(blk['start_time']))}–{_html_mod.escape(str(blk['end_time']))}):</b>\n"
                    f"{k_icon} <b>{_html_mod.escape(str(blk['title']))}</b>\n\n"
                    f"🚀 <b>Старт за 2 мин:</b> {_html_mod.escape(str(pb.get('start_step') or ''))}"
                )
                kb = InlineKeyboardMarkup(inline_keyboard=[
                    [
                        InlineKeyboardButton(text="▶️ Вкатываюсь", callback_data=f"agent:start:{bid}"),
                        InlineKeyboardButton(text="✅ Готово", callback_data=f"agent:done:{bid}"),
                    ],
                    [
                        InlineKeyboardButton(text="⏰ +15 мин", callback_data=f"agent:shift:{bid}:15"),
                        InlineKeyboardButton(text="📋 Шаги 100%", callback_data=f"agent:view:{bid}"),
                    ],
                ])
                sent = await self._safe_send_message(user, local_today, msg_txt, reply_markup=kb, parse_mode="HTML")
                if sent:
                    await hub.repo.mark_agent_block_notified(self.conn, uid, bid)
                    sent_count += 1
                break
        return sent_count

    async def _tick_weekly_review(self, now_utc: Optional[datetime.datetime] = None) -> int:
        """Воскресный дайджест итогов недели (19:00–21:00 локально) для всех взрослых (и проактивных учеников)."""
        hub = _hub()
        dt_mod = hub.datetime
        now = now_utc or hub.utc_now()
        users = await hub.repo.list_users(self.conn)
        if not users:
            return 0
        from services import weekly_review_service
        from handlers.stats import _weekly_review_keyboard

        proactive_ids = set(await hub.repo.list_proactive_agent_user_ids(self.conn))
        sent_count = 0
        for user_row in users:
            user = dict(user_row)
            uid = int(user["id"])
            student = is_student_mode(user)
            if student and uid not in proactive_ids:
                continue
            if int(user.get("weekly_digest_enabled", 1) if user.get("weekly_digest_enabled") is not None else 1) == 0:
                continue
            tz = str(user.get("timezone") or "UTC")
            local_today = local_date_str(now, tz)
            if user.get("quiet_mode") or (user.get("pause_until") and local_today <= str(user["pause_until"])):
                continue
            if _sleep_window_active(user, now):
                continue
            d_local = dt_mod.date.fromisoformat(local_today)
            if d_local.weekday() != 6:
                continue
            now_hhmm = format_time_local(now, tz)
            now_m = hub.day_agent_service.hhmm_to_minutes(now_hhmm, 12 * 60)
            if not (19 * 60 <= now_m < 21 * 60):
                continue
            iso_y, iso_w, _ = d_local.isocalendar()
            week_key = f"{iso_y}-W{iso_w:02d}"
            profile = await hub.repo.get_or_create_agent_profile(self.conn, uid)
            if str(profile.get("last_weekly_review_week") or "") == week_key:
                continue
            res = await weekly_review_service.build_weekly_review(self.conn, user, now_utc=now)
            kb = _weekly_review_keyboard(
                has_stale=bool(res.get("has_stale")),
                mod_kitchen=bool(res.get("mod_kitchen")),
                student=student,
            )
            sent = await self._safe_send_message(
                user,
                local_today,
                str(res["text_html"]),
                reply_markup=kb,
                parse_mode="HTML",
            )
            if sent:
                await hub.repo.update_agent_profile(self.conn, uid, last_weekly_review_week=week_key)
                sent_count += 1
        return sent_count
