"""Tests for Milestone M2: scheduler, Pulse, context_builder, /today, and day_agent_service."""

from __future__ import annotations

import datetime
import json
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiosqlite

from db import repositories as repo
from db.database import init_db
from scheduler.reminder import ReminderScheduler
from services import context_builder, day_agent_service, pulse_service
from utils.today import render_today
from utils.user import ensure_user


def _count_sql(sql_log: list[str]) -> dict[str, int]:
    non_tx = [
        s.strip()
        for s in sql_log
        if s.strip()
        and not s.strip().upper().startswith(("BEGIN", "SAVEPOINT", "RELEASE", "ROLLBACK"))
    ]
    writes = [
        s
        for s in non_tx
        if s.upper().startswith(("INSERT", "UPDATE", "DELETE", "COMMIT"))
    ]
    return {"total": len(non_tx), "writes": len(writes)}


class _FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.deleted: list[dict] = []
        self._seq = 100

    async def send_message(self, chat_id: int, text: str, reply_markup=None, **kwargs):
        self._seq += 1
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup, **kwargs})
        return SimpleNamespace(chat=SimpleNamespace(id=chat_id), message_id=self._seq)

    async def delete_message(self, chat_id: int, message_id: int):
        self.deleted.append({"chat_id": chat_id, "message_id": message_id})
        return True

    async def edit_message_reply_markup(self, **kwargs):
        return True


class RefactorM2HotpathsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)

        self.user = dict(await ensure_user(self.db, 920001, "Алексей"))
        await self.db.execute(
            "UPDATE users SET timezone = 'Europe/Moscow', wake_up_time = '08:00', sleep_time = '23:00' WHERE id = ?",
            (int(self.user["id"]),),
        )
        await self.db.commit()
        self.user = dict(await repo.get_user(self.db, int(self.user["id"])))

        self.student = dict(await ensure_user(self.db, 920002, "Маша"))
        await self.db.execute(
            "UPDATE users SET timezone = 'Europe/Moscow', profile_mode = 'student', wake_up_time = '08:00', sleep_time = '23:00' WHERE id = ?",
            (int(self.student["id"]),),
        )
        await self.db.commit()
        self.student = dict(await repo.get_user(self.db, int(self.student["id"])))

        self.now_utc = datetime.datetime(2026, 12, 6, 7, 0, 0)  # 10:00 MSK, Sunday
        self.local_date = "2026-12-06"

    async def test_pulse_service_stays_aiogram_free_at_module_import(self) -> None:
        root = Path(__file__).resolve().parents[1]
        subprocess.check_call(
            [sys.executable, "-c", "import sys, services.pulse_service; assert 'aiogram' not in sys.modules"],
            cwd=str(root),
        )

    async def test_render_today_adult_med_logs_regression_and_student_modes(self) -> None:
        uid = int(self.user["id"])
        await repo.ensure_user_routines(self.db, uid)
        await repo.ensure_user_tasks_for_date(self.db, uid, self.local_date)
        await repo.ensure_regular_tasks(self.db, uid, self.local_date)
        await self.db.execute(
            "UPDATE regular_tasks SET next_due_date = ? WHERE id = (SELECT id FROM regular_tasks WHERE user_id = ? LIMIT 1)",
            (self.local_date, uid),
        )
        await self.db.commit()
        await repo.create_custom_reminder(self.db, uid, "Полить цветы", "18:00")
        await repo.upsert_bill(self.db, uid, "Интернет", 850.0, 7)
        await repo.add_day_plan_item(self.db, uid, self.local_date, "Закрыть отчёт", is_important=True)
        await repo.create_schedule_event(self.db, uid, self.local_date, "11:00", "12:00", "Планёрка")
        await repo.create_pantry_item(self.db, uid, "Кефир", 1.0, "л", self.local_date, "молочное")
        await repo.upsert_meal_plan_slot(
            self.db, uid, self.local_date, "lunch", title="Борщ", recipe_id="borscht", time_minutes=30
        )
        await repo.add_meal_log(
            self.db, uid, self.local_date, "Овсянка", meal_slot="breakfast", kcal=350, protein_g=12, fat_g=6, carbs_g=58
        )
        await repo.create_agent_block(
            self.db,
            uid,
            self.local_date,
            start_time="09:30",
            end_time="10:30",
            duration_min=60,
            block_kind="task",
            title="Глубокая работа",
        )
        # Regression test for utils/today.py:294 (med_logs on today used sqlite3.Row.get -> AttributeError)
        med_id = await repo.create_med(self.db, uid, "Витамин D", "2000 МЕ", "daily", "10:00,20:00", None)
        await repo.insert_med_log(self.db, uid, med_id, self.local_date, "10:00")
        log2_id = await repo.insert_med_log(self.db, uid, med_id, self.local_date, "20:00")
        await repo.set_med_taken(self.db, log2_id, self.now_utc.isoformat())

        # Old stale task (> 5 days ago)
        old_dt = (self.now_utc - datetime.timedelta(days=7)).isoformat()
        old_item_id = await repo.add_day_plan_item(self.db, uid, "2026-11-28", "Разобрать шкаф")
        await self.db.execute("UPDATE day_plan_items SET created_at = ? WHERE id = ?", (old_dt, old_item_id))
        await self.db.commit()

        await repo.add_points(self.db, uid, 10, local_date=self.local_date)
        await repo.upsert_wellness(self.db, uid, affirm_mode="morning")

        text, kb = await render_today(self.db, self.user, now_utc=self.now_utc)
        for expected in (
            "План на",
            "Карма:",
            "Пульс дня:",
            "Меню дня:",
            "КБЖУ:",
            "План на день:",
            "Сейчас (09:30–10:30): Глубокая работа",
            "Продукты:",
            "Таблетки: сегодня 2 напоминаний, уже отмечено 1/2.",
            "10:00 — Витамин D",
            "Рутины:",
            "Свои напоминания:",
            "Регулярка по дому:",
            "Счета в ближайшие дни:",
            "Календарь на сегодня:",
            "Висяк",
            "Очки: 10 сегодня / 10 за неделю",
        ):
            self.assertIn(expected, text)

        cb_datas = [btn.callback_data for row in kb.inline_keyboard for btn in row]
        for expected_cb in ("pulse:hub", "advice:more", "dplan:list", "rem:list", "meds:today", "pantry:expiring", "agent:hub"):
            self.assertIn(expected_cb, cb_datas)

        # Student mode renders student headings & hides adult sections
        sid = int(self.student["id"])
        hw_id = await repo.add_day_plan_item(self.db, sid, self.local_date, "Решить тест по алгебре")
        await self.db.execute(
            "UPDATE day_plan_items SET external_key = ?, external_url = ? WHERE id = ?",
            ("desk:hw:hw1", "https://example.com/hw1", hw_id),
        )
        await self.db.commit()
        await repo.add_day_plan_item(self.db, sid, self.local_date, "Собрать рюкзак")
        st_text, st_kb = await render_today(self.db, self.student, now_utc=self.now_utc)
        self.assertIn("План дня", st_text)
        self.assertIn("Занятия и ДЗ:", st_text)
        self.assertIn("Домашние задания Desk:", st_text)
        self.assertNotIn("Регулярка по дому:", st_text)
        self.assertNotIn("КБЖУ:", st_text)
        st_cbs = [btn.callback_data for row in st_kb.inline_keyboard for btn in row]
        self.assertIn("desk:main", st_cbs)
        self.assertNotIn("pulse:hub", st_cbs)

    async def test_context_builder_snapshot_cold_warm_and_format(self) -> None:
        uid = int(self.user["id"])
        await repo.add_day_plan_item(self.db, uid, self.local_date, "Дописать модуль", is_important=True)
        await repo.create_journal_entry(
            self.db,
            user_id=uid,
            entry_type="idea",
            entry_date=self.local_date,
            source="text",
            user_text="Автоматизировать бэкапы",
            title="Автоматизировать бэкапы",
        )
        await repo.create_journal_entry(
            self.db,
            user_id=uid,
            entry_type="diary",
            entry_date=self.local_date,
            source="text",
            user_text="Хороший спокойный старт дня",
            title="Хороший спокойный старт дня",
        )
        await repo.create_pantry_item(self.db, uid, "Гречка", 500, "г", None, "крупы")
        await repo.add_meal_log(
            self.db, uid, self.local_date, "Сырники", meal_slot="breakfast", kcal=420, protein_g=24, fat_g=16, carbs_g=40
        )
        await repo.add_weight(self.db, uid, 78.4, body_fat_pct=18.2, muscle_mass_kg=36.1)
        await repo.create_schedule_event(self.db, uid, "2026-12-07", "08:30", "09:15", "Ранний созвон")

        # Cold portrait refresh reuses preloaded data cleanly
        snap_cold = await context_builder.build_user_day_snapshot(self.db, self.user, now_utc=self.now_utc)
        self.assertTrue(snap_cold["portrait_text"])
        self.assertEqual(snap_cold["active_ideas"], ["Автоматизировать бэкапы"])
        self.assertEqual(snap_cold["today_diary"], ["Хороший спокойный старт дня"])

        # Add >=25 diary entries so combined query hits limit and triggers safe fallback for ideas
        for idx in range(26):
            await repo.create_journal_entry(
                self.db,
                user_id=uid,
                entry_type="diary",
                entry_date=self.local_date,
                source="text",
                user_text=f"Запись дневника #{idx}",
                title=f"Запись дневника #{idx}",
            )
        snap_fallback = await context_builder.build_user_day_snapshot(self.db, self.user, now_utc=self.now_utc)
        self.assertEqual(snap_fallback["active_ideas"], ["Автоматизировать бэкапы"])

        llm_txt = context_builder.format_context_for_llm(snap_fallback)
        for marker in (
            "=== Снимок дня пользователя ===",
            "КБЖУ сегодня:",
            "Тело/весы:",
            "Календарь завтра:",
            "Раннее событие завтра:",
            "Портрет привычек:",
            "Активные идеи и цели пользователя:",
        ):
            self.assertIn(marker, llm_txt)

        # Warm SQL count for adult snapshot (single workout_stats_week and single get_latest_weight)
        sqls: list[str] = []
        await self.db.set_trace_callback(lambda s: sqls.append(s))
        with (
            patch.object(repo, "workout_stats_week", wraps=repo.workout_stats_week) as ws_spy,
            patch.object(repo, "get_latest_weight", wraps=repo.get_latest_weight) as lw_spy,
        ):
            await context_builder.build_user_day_snapshot(self.db, self.user, now_utc=self.now_utc)
        await self.db.set_trace_callback(None)
        self.assertEqual(ws_spy.await_count, 1)
        self.assertEqual(lw_spy.await_count, 0)
        self.assertLessEqual(_count_sql(sqls)["total"], 27)

    async def test_day_agent_service_hhmm_to_minutes_and_build_schedule(self) -> None:
        self.assertEqual(day_agent_service.hhmm_to_minutes("08:30"), 510)
        self.assertEqual(day_agent_service.hhmm_to_minutes(datetime.time(14, 15)), 855)
        self.assertEqual(day_agent_service.hhmm_to_minutes("invalid", 123), 123)
        self.assertIs(day_agent_service._to_min, day_agent_service.hhmm_to_minutes)

        uid = int(self.user["id"])
        await repo.add_day_plan_item(self.db, uid, self.local_date, "Проверить тесты", is_important=True)
        await repo.create_schedule_event(self.db, uid, self.local_date, "11:00", "12:00", "Командный синк")
        plan = await day_agent_service.build_day_schedule(
            self.db,
            self.user,
            local_date=self.local_date,
            now_utc=datetime.datetime(2026, 12, 6, 5, 10, 0),
            force_rebuild=True,
        )
        kinds = {b["block_kind"] for b in plan["blocks"]}
        self.assertTrue({"event", "meal", "task", "workout", "leisure", "rest"}.issubset(kinds))

    async def test_process_pulse_tick_zero_writes_on_repeat_and_wellness_mock_fallback(self) -> None:
        bot = _FakeBot()
        # 10:00 MSK = 07:00 UTC -> wake was 08:00 MSK (within 120-min window)
        first = await pulse_service.process_pulse_tick(self.db, bot, now_utc=self.now_utc)
        self.assertGreaterEqual(first, 1)

        # Immediate repeat tick within the same 120-min window (with next_ping_at_utc in future): 0 writes!
        sqls: list[str] = []
        await self.db.set_trace_callback(lambda s: sqls.append(s))
        second = await pulse_service.process_pulse_tick(self.db, bot, now_utc=self.now_utc + datetime.timedelta(minutes=1))
        await self.db.set_trace_callback(None)
        self.assertEqual(second, 0)
        self.assertEqual(_count_sql(sqls)["writes"], 0)

        # Mocked repo.get_wellness fallback keeps working
        mock_get_wellness = AsyncMock(return_value={"meal_times": "09:00,13:00,19:00", "water_times": "11:00,16:00"})
        with patch.object(repo, "get_wellness", new=mock_get_wellness):
            await pulse_service.process_pulse_tick(self.db, bot, now_utc=self.now_utc + datetime.timedelta(minutes=2))
        self.assertGreaterEqual(mock_get_wellness.await_count, 1)

    async def test_scheduler_hot_paths_filter_order_and_batching(self) -> None:
        bot = _FakeBot()
        sched = ReminderScheduler(bot, self.db)

        # Create 48 passive users + active reminders/wellness/day_plan
        for i in range(48):
            await ensure_user(self.db, 930000 + i, f"Passive{i}")

        uid = int(self.user["id"])
        rem_id = await repo.create_custom_reminder(self.db, uid, "Витамин C", "10:00")
        await repo.upsert_wellness(
            self.db,
            uid,
            water_enabled=1,
            water_times="10:00",
            affirm_enabled=1,
            affirm_mode="morning",
            affirm_hours="[10]",
        )
        await repo.add_day_plan_item(self.db, uid, self.local_date, "Утренняя задача")

        # 1. _tick fast path (no legacy_pings_enabled): fires custom reminder at 10:00 MSK (07:00 UTC)
        with patch("scheduler.reminder.utc_now", return_value=self.now_utc):
            sqls_tick: list[str] = []
            await self.db.set_trace_callback(lambda s: sqls_tick.append(s))
            await sched._tick()
            await self.db.set_trace_callback(None)
        self.assertTrue(any("Витамин C" in m["text"] for m in bot.sent))
        # Fast path should not execute 50 N+1 SELECTs
        self.assertLess(_count_sql(sqls_tick)["total"], 15)

        # Verify quiet_mode still sends custom reminders while pause_until skips them
        rem2_id = await repo.create_custom_reminder(self.db, uid, "Тихое напоминание", "10:02")
        await self.db.execute("UPDATE users SET quiet_mode = 1 WHERE id = ?", (uid,))
        await self.db.commit()
        with patch("scheduler.reminder.utc_now", return_value=self.now_utc + datetime.timedelta(minutes=2)):
            await sched._tick()
        self.assertTrue(any("Тихое напоминание" in m["text"] for m in bot.sent))

        rem3_id = await repo.create_custom_reminder(self.db, uid, "На паузе", "10:03")
        await repo.set_user_pause(self.db, uid, self.local_date)
        with patch("scheduler.reminder.utc_now", return_value=self.now_utc + datetime.timedelta(minutes=3)):
            await sched._tick()
        self.assertFalse(any("На паузе" in m["text"] for m in bot.sent))
        await repo.set_user_pause(self.db, uid, "")
        await self.db.execute("UPDATE users SET quiet_mode = 0 WHERE id = ?", (uid,))
        await self.db.commit()
        await repo.delete_custom_reminder(self.db, uid, rem_id)
        await repo.delete_custom_reminder(self.db, uid, rem2_id)
        await repo.delete_custom_reminder(self.db, uid, rem3_id)

        # 2. _tick_wellness uses batch list_wellness_users and updates local dict without get_wellness
        bot.sent.clear()
        with (
            patch("scheduler.reminder.utc_now", return_value=self.now_utc),
            patch.object(repo, "get_wellness", side_effect=AssertionError("N+1 get_wellness forbidden")),
        ):
            await sched._tick_wellness()
        self.assertTrue(any("стакан воды" in m["text"] for m in bot.sent))

        # 3. _tick_affirmations uses batch list_wellness_users(require_affirm=True)
        bot.sent.clear()
        with (
            patch("scheduler.reminder.utc_now", return_value=self.now_utc),
            patch.object(repo, "get_wellness", side_effect=AssertionError("N+1 get_wellness forbidden")),
        ):
            await sched._tick_affirmations()
        self.assertEqual(len(bot.sent), 1)

        # 4. _tick_day_plan pre-flight + no duplicate get_day_plan
        bot.sent.clear()
        with patch.object(repo, "get_day_plan", wraps=repo.get_day_plan) as gdp_spy:
            sent_dp = await sched._tick_day_plan(now_utc=self.now_utc)
        self.assertEqual(sent_dp, 1)
        # Only 1 get_day_plan call for the matching user (none duplicated after list_day_plan_items)
        user_calls = [c for c in gdp_spy.call_args_list if c.args[1] == uid]
        self.assertEqual(len(user_calls), 1)

        # Pre-flight exits before list_users when all day_plan_items are done
        await self.db.execute("UPDATE day_plan_items SET done = 1")
        await self.db.commit()
        with patch.object(repo, "list_users", side_effect=AssertionError("Pre-flight should skip list_users")):
            self.assertEqual(await sched._tick_day_plan(now_utc=self.now_utc), 0)

        # 5. _tick_weekly_finance uses list_category_expense_sums_map (case-insensitive)
        bot.sent.clear()
        await repo.upsert_budget_category(self.db, uid, "Кофе", 300.0)
        await repo.add_expense(self.db, uid, 500.0, "кофе")
        with (
            patch("scheduler.reminder.utc_now", return_value=self.now_utc),
            patch.object(repo, "category_expense_sum", side_effect=AssertionError("N+1 category_expense_sum forbidden")),
        ):
            await sched._tick_weekly_finance()
        self.assertTrue(any("⚠️Кофе: 500/300" in m["text"] for m in bot.sent))

        # 6. _tick_focus & _tick_pending_meals batch-load users via list_users_by_ids
        await repo.create_focus_session(
            self.db,
            uid,
            "Фокус-задача",
            25,
            (self.now_utc - datetime.timedelta(minutes=20)).isoformat(),
            (self.now_utc - datetime.timedelta(minutes=5)).isoformat(),
            (self.now_utc + datetime.timedelta(minutes=5)).isoformat(),
        )
        with (
            patch("scheduler.reminder.utc_now", return_value=self.now_utc),
            patch.object(repo, "get_user", side_effect=AssertionError("N+1 get_user forbidden in _tick_focus")),
        ):
            await sched._tick_focus()
        self.assertTrue(any("Середина сессии" in m["text"] for m in bot.sent))

        await repo.create_pending_meal_clarification(
            self.db,
            uid,
            int(self.user["telegram_id"]),
            self.local_date,
            "съел банан",
            "Банан",
            "snack",
            {"kcal": 95, "protein_g": 1.2, "fat_g": 0.3, "carbs_g": 22.0},
            "Какой размер?",
            auto_commit_minutes=10,
            now_utc=self.now_utc - datetime.timedelta(minutes=15),
        )
        with patch.object(repo, "get_user", side_effect=AssertionError("N+1 get_user forbidden in _tick_pending_meals")):
            committed = await sched._tick_pending_meals(now_utc=self.now_utc)
        self.assertEqual(committed, 1)

        # 7. _tick_life_vault_alerts works with naive utc_now()
        await repo.create_life_vault_item(
            self.db,
            uid,
            kind="warranty_sub",
            title="Подписка на облако",
            event_date=self.local_date,
        )
        bot.sent.clear()
        vault_sent = await sched._tick_life_vault_alerts(now_utc=self.now_utc)
        self.assertEqual(vault_sent, 1)
        self.assertTrue(any("Подписка на облако" in m["text"] for m in bot.sent))


if __name__ == "__main__":
    unittest.main()
