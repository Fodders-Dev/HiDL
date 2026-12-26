"""Regression & scenario tests for Sprint 27: auto-quiet, slot collapse, travel pause, hygiene, log noise filter."""

from __future__ import annotations

import datetime
import logging
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiosqlite

import main as bot_main
from db import repositories as repo
from db.database import init_db
from handlers import pause as pause_handler
from scheduler.reminder import ReminderScheduler
from services import inbox_parser, inbox_service, pulse_service


class _FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self._mid = 100

    async def send_message(self, chat_id, text, reply_markup=None, parse_mode=None, **kwargs):
        self._mid += 1
        self.sent.append(
            {
                "chat_id": chat_id,
                "text": text,
                "reply_markup": reply_markup,
                "message_id": self._mid,
            }
        )
        return SimpleNamespace(chat=SimpleNamespace(id=chat_id), message_id=self._mid)

    async def edit_message_reply_markup(self, **kwargs):
        return None


class Sprint27QuietHygieneTravelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.db.row_factory = aiosqlite.Row
        await init_db(self.db)
        self.addAsyncCleanup(self.db.close)
        self.uid = await repo.create_user(
            self.db, 777001, "TestUser", "Europe/Moscow", "06:30", "23:30"
        )
        self.user = dict(await repo.get_user(self.db, self.uid))
        self.bot = _FakeBot()

    async def test_overlap_collapse_skips_late_dinner_when_winddown_arrived(self) -> None:
        # 2026-12-25 incident: dinner scheduled 17:30 UTC (20:30 MSK), winddown 19:30 UTC (22:30 MSK)
        await repo.upsert_pulse_checkin(
            self.db,
            self.uid,
            "2026-12-25",
            "dinner",
            "food",
            "2026-12-25T17:30:00",
            "2026-12-25T17:30:00",
        )
        await repo.upsert_pulse_checkin(
            self.db,
            self.uid,
            "2026-12-25",
            "winddown",
            "tasks",
            "2026-12-25T19:30:00",
            "2026-12-25T19:30:00",
        )
        cur = await self.db.execute(
            "SELECT * FROM pulse_checkins WHERE user_id=? AND slot_key='dinner'", (self.uid,)
        )
        dinner = dict(await cur.fetchone())
        now = datetime.datetime(2026, 12, 25, 20, 12, 0)
        res = await pulse_service._process_due_pulse_checkin(
            self.db, self.bot, dinner, {self.uid: dict(self.user)}, now
        )
        self.assertEqual(res, 0)
        self.assertEqual(self.bot.sent, [])
        cur2 = await self.db.execute(
            "SELECT status FROM pulse_checkins WHERE id=?", (dinner["id"],)
        )
        self.assertEqual((await cur2.fetchone())["status"], "skipped")

    async def test_auto_quiet_pauses_after_4_ignores_across_2_days(self) -> None:
        # Seed 3 ignored checkins (2 yesterday, 1 today) and 1 pending slot about to hit ignore 3/3.
        for d, sk, ts in [
            ("2026-12-25", "wake", "2026-12-25T03:30:00"),
            ("2026-12-25", "lunch", "2026-12-25T09:30:00"),
            ("2026-12-26", "wake", "2026-12-26T03:30:00"),
        ]:
            await self.db.execute(
                """
                INSERT INTO pulse_checkins
                  (user_id, local_date, slot_key, domain, scheduled_at_utc, next_ping_at_utc, status, ping_count, created_at, updated_at)
                VALUES (?, ?, ?, 'food', ?, ?, 'ignored', 3, ?, ?)
                """,
                (self.uid, d, sk, ts, ts, ts, ts),
            )
        await self.db.execute(
            """
            INSERT INTO pulse_checkins
              (user_id, local_date, slot_key, domain, scheduled_at_utc, next_ping_at_utc, status, ping_count, created_at, updated_at)
            VALUES (?, '2026-12-26', 'lunch', 'food', '2026-12-26T09:30:00', '2026-12-26T10:30:00', 'pending', 3, '2026-12-26T09:30:00', '2026-12-26T10:30:00')
            """,
            (self.uid,),
        )
        await self.db.commit()
        cur = await self.db.execute(
            "SELECT * FROM pulse_checkins WHERE user_id=? AND local_date='2026-12-26' AND slot_key='lunch'",
            (self.uid,),
        )
        lunch = dict(await cur.fetchone())
        k_before = await repo.get_or_create_karma_state(self.db, self.uid)
        now = datetime.datetime(2026, 12, 26, 11, 0, 0)
        res = await pulse_service._process_due_pulse_checkin(
            self.db, self.bot, lunch, {self.uid: dict(self.user)}, now
        )
        self.assertEqual(res, 1)
        u_after = dict(await repo.get_user(self.db, self.uid))
        self.assertEqual(u_after["pause_until"], "2027-01-02")
        k_after = await repo.get_or_create_karma_state(self.db, self.uid)
        self.assertEqual(k_after["score"], k_before["score"])
        self.assertEqual(len(self.bot.sent), 1)
        self.assertIn("тихую паузу", self.bot.sent[0]["text"])
        cb_data = [
            btn.callback_data
            for row in self.bot.sent[0]["reply_markup"].inline_keyboard
            for btn in row
        ]
        self.assertIn("pause:resume", cb_data)

    async def test_weight_prompt_skipped_during_silence(self) -> None:
        await self.db.execute(
            "UPDATE users SET height_cm=180, weight_goal='loss' WHERE id=?", (self.uid,)
        )
        for d, sk, ts in [
            ("2026-12-25", "wake", "2026-12-25T03:30:00"),
            ("2026-12-25", "lunch", "2026-12-25T09:30:00"),
            ("2026-12-26", "wake", "2026-12-26T03:30:00"),
            ("2026-12-26", "lunch", "2026-12-26T09:30:00"),
        ]:
            await self.db.execute(
                """
                INSERT INTO pulse_checkins
                  (user_id, local_date, slot_key, domain, scheduled_at_utc, next_ping_at_utc, status, ping_count, created_at, updated_at)
                VALUES (?, ?, ?, 'food', ?, ?, 'ignored', 3, ?, ?)
                """,
                (self.uid, d, sk, ts, ts, ts, ts),
            )
        await self.db.commit()
        sched = ReminderScheduler(self.bot, self.db)
        now = datetime.datetime(2026, 12, 26, 4, 30, 0)  # 07:30 MSK
        sent = await sched._tick_weight_prompt(now_utc=now)
        self.assertEqual(sent, 0)
        self.assertEqual(self.bot.sent, [])

    async def test_disrupted_routine_signal_and_quick_pause_buttons(self) -> None:
        self.assertTrue(
            inbox_parser.is_disrupted_routine_signal("я сегодня на самолет, так что режим сбит")
        )
        self.assertTrue(inbox_parser.is_disrupted_routine_signal("В дороге весь день"))
        self.assertFalse(inbox_parser.is_disrupted_routine_signal("режим не сбит"))
        self.assertFalse(inbox_parser.is_disrupted_routine_signal("у тебя самолет?"))

        kb = inbox_service.build_inbox_keyboard(
            1,
            [],
            intent="capture",
            raw_text="я сегодня на самолет, так что режим сбит",
            user=self.user,
        )
        callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("pause:quick:1", callbacks)
        self.assertIn("pause:quick:2", callbacks)

        paused_user = dict(self.user, pause_until="2099-01-01")
        kb_paused = inbox_service.build_inbox_keyboard(
            1,
            [],
            intent="capture",
            raw_text="я сегодня на самолет, так что режим сбит",
            user=paused_user,
        )
        cb_paused = [b.callback_data for row in kb_paused.inline_keyboard for b in row]
        self.assertNotIn("pause:quick:1", cb_paused)

        msg = SimpleNamespace(answer=AsyncMock())
        cb = SimpleNamespace(
            data="pause:quick:2",
            from_user=SimpleNamespace(id=777001, full_name="TestUser"),
            message=msg,
            answer=AsyncMock(),
        )
        await pause_handler.pause_quick_action(cb, self.db)
        u_after = dict(await repo.get_user(self.db, self.uid))
        self.assertTrue(bool(u_after["pause_until"]))
        msg.answer.assert_awaited_once()
        cb.answer.assert_awaited_once()

    async def test_hygiene_archives_stale_meal_plans_only(self) -> None:
        today = datetime.date.today().isoformat()
        old_d = (datetime.date.today() - datetime.timedelta(days=10)).isoformat()
        fut_d = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
        await repo.upsert_meal_plan_slot(
            self.db, self.uid, old_d, "lunch", title="Старый суп"
        )
        await repo.upsert_meal_plan_slot(
            self.db, self.uid, today, "lunch", title="Сегодняшний суп"
        )
        await repo.upsert_meal_plan_slot(
            self.db, self.uid, fut_d, "dinner", title="Завтрашний салат"
        )
        sched = ReminderScheduler(self.bot, self.db)
        await sched._tick_regular_tasks_hygiene()
        cur = await self.db.execute(
            "SELECT plan_date, status FROM meal_plans WHERE user_id=? ORDER BY plan_date",
            (self.uid,),
        )
        rows = {r["plan_date"]: r["status"] for r in await cur.fetchall()}
        self.assertEqual(rows[old_d], "expired")
        self.assertEqual(rows[today], "planned")
        self.assertEqual(rows[fut_d], "planned")

    def test_polling_noise_filter_rate_limits_transient_only(self) -> None:
        flt = bot_main._TelegramPollingNoiseFilter(cooldown_sec=600.0)
        make_rec = lambda msg: logging.LogRecord(  # noqa: E731
            "aiogram.dispatcher", logging.ERROR, "", 0, msg, (), None
        )
        r1 = make_rec("Failed to fetch updates - TelegramServerError: Bad Gateway")
        r2 = make_rec("Failed to fetch updates - TelegramServerError: Bad Gateway")
        r_conflict = make_rec("Failed to fetch updates - TelegramConflictError: terminated")
        self.assertTrue(flt.filter(r1))
        self.assertFalse(flt.filter(r2))
        self.assertTrue(flt.filter(r_conflict))


if __name__ == "__main__":
    unittest.main()
