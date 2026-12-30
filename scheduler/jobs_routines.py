"""Routine, day-plan, medication, and custom reminder scheduler jobs."""

from __future__ import annotations

from collections import defaultdict
import datetime
import html as _html_mod
from typing import Optional

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from scheduler.helpers import _sleep_window_active
from utils.gender import button_label, done_button_label, g
from utils.logger import log_debug
from utils.profile import is_module_enabled, is_student_mode
from utils.time import format_time_local, local_date_str, parse_hhmm, should_trigger, tzinfo_from_string


def _hub():
    import scheduler.reminder as _mod

    return _mod


class _RoutineJobsMixin:
    async def _tick(self) -> None:
        hub = _hub()
        now_utc = hub.utc_now()
        legacy_cur = await self.conn.execute(
            "SELECT 1 FROM users WHERE COALESCE(legacy_pings_enabled, 0) = 1 LIMIT 1"
        )
        has_legacy = bool(await legacy_cur.fetchone())
        rem_rows = await hub.repo.list_active_custom_reminders_with_users(self.conn)

        if not has_legacy:
            if not rem_rows:
                return
            grouped: dict[int, tuple[dict, list[dict]]] = {}
            for row in rem_rows:
                usr = dict(row["user"])
                uid = int(usr["id"])
                if uid not in grouped:
                    grouped[uid] = (usr, [])
                grouped[uid][1].append(dict(row["reminder"]))
            for user, user_reminders in grouped.values():
                local_date = local_date_str(now_utc, user["timezone"])
                if user["pause_until"] and local_date <= (user["pause_until"] or ""):
                    log_debug(f"[tick] skip user={user['id']} pause_until={user['pause_until']}")
                    continue
                await self._process_custom_reminders(user, user_reminders, now_utc, local_date)
            return

        rems_by_uid: dict[int, list[dict]] = defaultdict(list)
        for row in rem_rows:
            rems_by_uid[int(row["user"]["id"])].append(dict(row["reminder"]))

        users = await hub.repo.list_users(self.conn)
        for user in users:
            user = dict(user)
            uid = int(user["id"])
            local_date = local_date_str(now_utc, user["timezone"])
            if user["pause_until"] and local_date <= (user["pause_until"] or ""):
                log_debug(f"[tick] skip user={user['id']} pause_until={user['pause_until']}")
                continue
            user_reminders = rems_by_uid.get(uid, [])
            if user.get("quiet_mode"):
                await self._process_custom_reminders(user, user_reminders, now_utc, local_date)
                continue
            if _sleep_window_active(user, now_utc):
                await self._process_custom_reminders(user, user_reminders, now_utc, local_date)
                continue
            if self._legacy_pings_active(user):
                await hub.repo.ensure_user_routines(self.conn, user["id"])
                routines = await hub.repo.list_user_routines(self.conn, user["id"])
                for routine in routines:
                    if routine["last_sent_date"] == local_date:
                        log_debug(f"[tick] routine already sent user={user['id']} routine={routine['routine_id']} date={local_date}")
                        continue
                    if not should_trigger(
                        now_utc, user["timezone"], routine["reminder_time"], window_minutes=5
                    ):
                        continue
                    sent = await self._send_routine(user, routine, local_date)
                    if not sent:
                        continue
                    await hub.repo.set_routine_sent(
                        self.conn, user["id"], routine["routine_id"], local_date
                    )
                    await hub.repo.upsert_user_task(
                        self.conn,
                        user["id"],
                        routine["routine_id"],
                        local_date,
                        status="pending",
                        note="",
                    )
            await self._process_custom_reminders(user, user_reminders, now_utc, local_date)

    async def _tick_day_plan(self, now_utc: Optional[datetime.datetime] = None) -> int:
        """Утренний пинг по делам дня (в локальном утреннем окне + автоподтягивание хвостов)."""
        pre = await self.conn.execute(
            "SELECT 1 FROM day_plan_items WHERE COALESCE(done, 0) = 0 LIMIT 1"
        )
        if not await pre.fetchone():
            return 0
        hub = _hub()
        dt_mod = hub.datetime
        now = now_utc or hub.utc_now()
        users = await hub.repo.list_users(self.conn)
        sent_count = 0
        for user_row in users:
            user = dict(user_row)
            if is_student_mode(user):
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

            local_hhmm = format_time_local(now, tz)
            now_t = parse_hhmm(local_hhmm)
            eff_wake, _, _ = hub.pulse_service.get_effective_schedule(user, local_date)
            wake_t = parse_hhmm(eff_wake) or dt_mod.time(8, 0)
            if now_t is None:
                continue
            now_m = now_t.hour * 60 + now_t.minute
            wake_m = wake_t.hour * 60 + wake_t.minute
            if not (0 <= ((now_m - wake_m) % (24 * 60)) <= 180):
                continue

            uid = int(user["id"])
            if (uid, local_date) in self._day_plan_sent_today:
                continue
            existing_plan = await hub.repo.get_day_plan(self.conn, uid, local_date)
            if existing_plan and dict(existing_plan).get("morning_sent") == local_date:
                self._day_plan_sent_today.add((uid, local_date))
                continue

            await hub.repo.sync_overdue_day_plan_items(self.conn, uid, local_date)
            items_rows = await hub.repo.list_day_plan_items(self.conn, uid, local_date)
            open_items = [dict(r) for r in items_rows if not r["done"]]
            if not open_items:
                continue

            plan = existing_plan if existing_plan is not None else await hub.repo.get_day_plan(self.conn, uid, local_date)
            if not plan:
                continue

            lines = [f"📋 <b>Твои дела на сегодня ({len(open_items)}):</b>"]
            for idx, it in enumerate(open_items[:6], 1):
                star = "⭐ " if it.get("is_important") else ""
                lines.append(f"{idx}. {star}{_html_mod.escape(str(it['title']))}")
            if len(open_items) > 6:
                lines.append(f"<i>…и ещё {len(open_items) - 6} в плане дня</i>")
            lines.append("\nОтмечай закрытые прямо кнопками ниже:")

            kb_rows = [
                [
                    InlineKeyboardButton(
                        text=f"✅ {str(it['title'])[:24]}",
                        callback_data=f"dplan:done:{it['id']}:list:0",
                    )
                ]
                for it in open_items[:3]
            ]
            kb_rows.append(
                [
                    InlineKeyboardButton(text="📅 Весь план", callback_data="dplan:list"),
                    InlineKeyboardButton(text="➕ Добавить", callback_data="dplan:add"),
                ]
            )
            sent = await self._safe_send_message(
                user,
                local_date,
                "\n".join(lines),
                reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows),
                parse_mode="HTML",
            )
            if sent:
                self._day_plan_sent_today = {
                    k for k in self._day_plan_sent_today if k[1] == local_date
                }
                self._day_plan_sent_today.add((uid, local_date))
                await hub.repo.mark_day_plan_morning_sent(self.conn, plan["id"], local_date)
                sent_count += 1
                log_debug(f"[day_plan] sent user={uid} items={len(open_items)} date={local_date}")
        return sent_count

    async def _tick_day_plan_evening(self) -> None:
        """Вечернее напоминание о планировании завтрашнего дня."""
        hub = _hub()
        dt_mod = hub.datetime
        now_utc = hub.utc_now()
        users = await hub.repo.list_users(self.conn)
        for user_row in users:
            user = dict(user_row)
            if not is_module_enabled(user, "wellness"):
                continue
            local_date = local_date_str(now_utc, user["timezone"])

            # Проверки паузы
            if user["pause_until"] and local_date <= (user["pause_until"] or ""):
                continue
            if user.get("quiet_mode"):
                continue
            if not self._legacy_pings_active(user):
                continue
            if _sleep_window_active(user, now_utc):
                continue

            # Определяем целевое время (сон - 1 час, дефолт 22:00)
            sleep_time = user.get("sleep_time") or "23:00"
            try:
                dt_sleep = dt_mod.datetime.strptime(sleep_time, "%H:%M")
                dt_target = dt_sleep - dt_mod.timedelta(hours=1)
                target_time = dt_target.strftime("%H:%M")
            except ValueError:
                target_time = "22:00"

            # Проверяем окно времени (15 минут)
            if not should_trigger(now_utc, user["timezone"], target_time, window_minutes=15):
                continue

            # Проверяем, есть ли УЖЕ план на завтра
            local_dt_today = dt_mod.datetime.strptime(local_date, "%Y-%m-%d").date()
            tomorrow_date = (local_dt_today + dt_mod.timedelta(days=1)).isoformat()

            existing_plan = await hub.repo.get_day_plan(self.conn, user["id"], tomorrow_date)
            if existing_plan:
                # План уже есть, не надоедаем
                continue

            # Отправляем напоминание
            text = (
                "🌙 Самое время скинуть мысли из головы и набросать план на завтра.\n"
                "Это поможет спать спокойнее (+1 💎 за планирование)."
            )
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="📝 Спланировать", callback_data="dmenu:plan_tomorrow")]
                ]
            )

            sent = await self._safe_send_message(user, local_date, text, reply_markup=kb)
            if sent:
                log_debug(
                    f"[day_plan_evening] sent prompt user={user['id']} date={local_date}"
                )

    async def _tick_meds(self) -> None:
        """Пинг по витаминам/таблеткам на основе meds/med_logs."""
        pre_cur = await self.conn.execute("SELECT 1 FROM meds WHERE active = 1 LIMIT 1")
        if not await pre_cur.fetchone():
            return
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
            meds = await hub.repo.list_meds(self.conn, user["id"], active_only=True)
            if not meds:
                continue
            wellness_row = await hub.repo.get_wellness(self.conn, user["id"])
            tone = "neutral"
            if wellness_row:
                w = dict(wellness_row)
                tone = w.get("tone", "neutral")
            for med_row in meds:
                med = dict(med_row)
                times_raw = med.get("times", "")
                if not times_raw:
                    continue
                for t in times_raw.split(","):
                    t = t.strip()
                    if not t:
                        continue
                    existing = await hub.repo.get_med_log_by_key(
                        self.conn, user["id"], med["id"], local_date, t
                    )
                    if existing:
                        # уже есть лог (ожидание или отмечено) — не шлём заново
                        continue
                    if not should_trigger(now_utc, user["timezone"], t, window_minutes=2):
                        continue
                    text = (
                        f"💊 Пора «{med['name']}»: {med['dose_text'] or 'принять дозу'}.\n"
                        f"{g(user, 'Ты уже принял?', 'Ты уже приняла?', 'Ты уже принял(а)?')}"
                    )
                    if tone == "soft":
                        text += "\nЕсли сейчас не до этого — можно перенести на позже."
                    keyboard = InlineKeyboardMarkup(
                        inline_keyboard=[
                            [
                                InlineKeyboardButton(
                                    text=button_label(user, "Принял ✅", "Приняла ✅"),
                                    callback_data="",  # будет подставлен после вставки лога
                                ),
                                InlineKeyboardButton(
                                    text="Позже",
                                    callback_data="",
                                ),
                            ]
                        ]
                    )
                    # сначала создаём лог, чтобы знать id
                    log_id = await hub.repo.insert_med_log(
                        self.conn, user["id"], med["id"], local_date, t
                    )
                    keyboard.inline_keyboard[0][0].callback_data = f"medtake:{log_id}"
                    keyboard.inline_keyboard[0][1].callback_data = f"medskip:{log_id}"
                    sent = await self._safe_send_message(
                        user, local_date, text, reply_markup=keyboard
                    )
                    if not sent:
                        await self.conn.execute(
                            "DELETE FROM med_logs WHERE id = ?", (log_id,)
                        )
                        await self.conn.commit()

    async def _tick_custom(
        self, user: dict, now_utc: datetime.datetime, local_date: str
    ) -> None:
        reminders = await _hub().repo.list_custom_reminders(self.conn, user["id"])
        await self._process_custom_reminders(user, reminders, now_utc, local_date)

    async def _process_custom_reminders(
        self, user: dict, reminders: list, now_utc: datetime.datetime, local_date: str
    ) -> None:
        hub = _hub()
        dt_mod = hub.datetime
        for reminder in reminders:
            reminder = dict(reminder)
            if reminder["last_sent_date"] == local_date:
                log_debug(f"[custom] skip already sent user={user['id']} rem={reminder['id']} date={local_date}")
                continue
            if reminder["last_sent_date"]:
                try:
                    last_date = dt_mod.date.fromisoformat(reminder["last_sent_date"])
                    current_date = dt_mod.date.fromisoformat(local_date)
                    delta_days = (current_date - last_date).days
                    if delta_days < reminder["frequency_days"]:
                        log_debug(
                            f"[custom] skip freq user={user['id']} rem={reminder['id']} "
                            f"delta_days={delta_days} freq_days={reminder['frequency_days']}"
                        )
                        continue
                except Exception:
                    pass
            # check weekday constraint if set
            if reminder.get("target_weekday") is not None:
                tz = user["timezone"]
                tzinfo = tzinfo_from_string(tz)
                local_dt = now_utc.replace(tzinfo=dt_mod.timezone.utc).astimezone(tzinfo)
                if local_dt.weekday() != reminder["target_weekday"]:
                    log_debug(
                        f"[custom] skip weekday user={user['id']} rem={reminder['id']} "
                        f"today_wd={local_dt.weekday()} target_wd={reminder['target_weekday']}"
                    )
                    continue
            if not should_trigger(
                now_utc, user["timezone"], reminder["reminder_time"], window_minutes=5
            ):
                log_debug(
                    f"[custom] not in window user={user['id']} rem={reminder['id']} "
                    f"time={reminder['reminder_time']} now_utc={now_utc.isoformat()}"
                )
                continue
            sent = await self._send_custom(user, reminder, local_date)
            if not sent:
                continue
            log_debug(
                f"[custom] send user={user['id']} rem={reminder['id']} time={reminder['reminder_time']} date={local_date}"
            )
            await hub.repo.set_custom_reminder_sent(self.conn, reminder["id"], local_date)
            await hub.repo.log_custom_task(
                self.conn,
                reminder_id=reminder["id"],
                user_id=user["id"],
                reminder_date=local_date,
                status="pending",
            )
            # One-time reminders: hide from list after first send.
            if int(reminder.get("frequency_days") or 1) >= 9999:
                await hub.repo.archive_custom_reminder(self.conn, user["id"], reminder["id"])

    async def _send_routine(
        self, user: dict, routine: dict, local_date: str
    ) -> bool:
        hub = _hub()
        items = await hub.repo.list_routine_steps_for_routine(self.conn, user["id"], routine["routine_id"])
        task = await hub.repo.get_user_task(self.conn, user["id"], routine["routine_id"], local_date)
        done = set()
        if task and task["note"]:
            for part in task["note"].split(","):
                try:
                    done.add(int(part))
                except Exception:
                    continue
        lines = []
        items_list = [dict(i) for i in items]
        id_index = {row["id"]: idx for idx, row in enumerate(items_list)}
        for idx, item in enumerate(items_list):
            trigger_id = item.get("trigger_after_step_id")
            if trigger_id:
                parent_idx = id_index.get(trigger_id)
                if parent_idx is not None and parent_idx not in done:
                    continue
            if idx in done:
                lines.append(f"• <s>{item['title']}</s>")
            else:
                lines.append(f"• {item['title']}")
        task_lines = "\n".join(lines)
        text = (
            f"🕒 {routine['title']} ({routine['reminder_time']} локального времени)\n\n"
            f"Если сил мало — выбери один пункт. Этого уже достаточно.\n\n"
            f"{task_lines}\n\nОтметь статус:"
        )
        rows = [
            [
                InlineKeyboardButton(
                    text=done_button_label(user),
                    callback_data=f"routine:{routine['routine_id']}:{local_date}:done",
                ),
                InlineKeyboardButton(
                    text="Позже",
                    callback_data=f"routine:{routine['routine_id']}:{local_date}:later",
                ),
                InlineKeyboardButton(
                    text="Пропустить",
                    callback_data=f"routine:{routine['routine_id']}:{local_date}:skip",
                ),
            ]
        ]
        for idx, item in enumerate(items_list):
            mark = "☑️" if idx in done else "⬜️"
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"{mark} {item['title'][:24]}",
                        callback_data=f"ritem:{routine['routine_id']}:{local_date}:{idx}",
                    )
                ]
            )
        keyboard = InlineKeyboardMarkup(inline_keyboard=rows)
        return await self._safe_send_message(user, local_date, text, reply_markup=keyboard)

    async def _send_custom(
        self, user: dict, reminder: dict, local_date: str
    ) -> bool:
        text = f"🔔 Напоминание: {reminder['title']}\nВремя: {reminder['reminder_time']} (локально)"
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text=done_button_label(user),
                        callback_data=f"custom:{reminder['id']}:{local_date}:done",
                    ),
                    InlineKeyboardButton(
                        text="Позже",
                        callback_data=f"custom:{reminder['id']}:{local_date}:later",
                    ),
                    InlineKeyboardButton(
                        text="Пропустить",
                        callback_data=f"custom:{reminder['id']}:{local_date}:skip",
                    ),
                ]
            ]
        )
        sent = await self._safe_send_message(user, local_date, text, reply_markup=keyboard)
        if sent:
            log_debug(
                f"[custom] delivered user={user['id']} rem={reminder['id']} time={reminder['reminder_time']} date={local_date}"
            )
        return sent
