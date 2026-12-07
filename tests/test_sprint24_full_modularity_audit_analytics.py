"""Tests for Sprint 24: scheduler gating, /pulse-/week-/help-LLM alignment, inbox self-discovery, compact /today, fridge audit, and retention analytics."""

from __future__ import annotations

import datetime
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiosqlite

from db import repositories as repo
from db.database import init_db
from handlers import kitchen, menu, pulse, settings, start, stats
from scheduler.reminder import ReminderScheduler
from services import (
    analytics_service,
    context_builder,
    day_agent_service,
    inbox_service,
    karma_service,
    weekly_review_service,
)
from utils.profile import is_module_enabled
from utils.time import local_date_str, utc_now
from utils.today import render_today


class _MemFSM:
    def __init__(self) -> None:
        self.state = None
        self.data: dict = {}

    async def set_state(self, state) -> None:
        self.state = state

    async def get_state(self):
        return self.state

    async def update_data(self, **kwargs) -> None:
        self.data.update(kwargs)

    async def get_data(self) -> dict:
        return dict(self.data)

    async def clear(self) -> None:
        self.state = None
        self.data.clear()


class _FakeMessage:
    def __init__(self, tg_id: int, full_name: str, text: str = "") -> None:
        self.from_user = SimpleNamespace(id=tg_id, first_name=full_name, full_name=full_name)
        self.chat = SimpleNamespace(id=tg_id)
        self.text = text
        self.answers: list[tuple[str, dict]] = []
        self.edits: list[tuple[str, dict]] = []

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append((text, kwargs))

    async def edit_text(self, text: str, **kwargs) -> None:
        self.edits.append((text, kwargs))


class _FakeCallback:
    def __init__(self, data: str, tg_id: int, full_name: str) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=tg_id, first_name=full_name, full_name=full_name)
        self.message = _FakeMessage(tg_id, full_name)
        self.bot = None
        self.answered: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False, **kwargs) -> None:
        self.answered.append((text, show_alert))


class Sprint24Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.db.row_factory = aiosqlite.Row
        await init_db(self.db)
        self.addAsyncCleanup(self.db.close)

    async def test_1_scheduler_module_and_karma_gating(self) -> None:
        uid = await repo.create_user(self.db, 24001, "Саша", "UTC", "08:00", "23:00")
        await repo.update_user_modules(self.db, uid, ["day"])
        await repo.update_user_karma_enabled(self.db, uid, False)

        now = utc_now()
        today_s = now.date().isoformat()
        hm_now = now.strftime("%H:%M")

        await repo.upsert_bill(self.db, uid, "Интернет", 700, now.date().day)
        await repo.create_med(self.db, uid, "Магний", "1 таб", "daily", hm_now, None)
        await repo.create_life_vault_item(
            self.db, uid, kind="warranty_sub", title="Гарантия", event_date=today_s
        )

        sched = ReminderScheduler(bot=SimpleNamespace(), db_conn=self.db)
        send_mock = AsyncMock(return_value=True)
        sched._safe_send_message = send_mock  # type: ignore[method-assign]

        await sched._tick_bills()
        await sched._tick_meds()
        await sched._tick_life_vault_alerts(now_utc=now)
        self.assertEqual(send_mock.await_count, 0)

        # Negative karma events are ignored when karma_enabled=0 (no debt or score drop)
        user = dict(await repo.get_user(self.db, uid))
        res = await karma_service.record_karma_event(
            self.db, user, domain="sleep", event_type="checkin_ignored", delta=-15, reason="Пропуск", now_utc=now
        )
        self.assertEqual(res["delta"], 0)
        self.assertEqual(res["score_after"], 70)
        ks = await repo.get_or_create_karma_state(self.db, uid)
        self.assertEqual(int(ks["sleep_debt"]), 0)

        # Enabling home sends bills alert
        await repo.update_user_modules(self.db, uid, ["day", "home"])
        await sched._tick_bills()
        self.assertEqual(send_mock.await_count, 1)

    async def test_2_pulse_evening_week_help_and_llm_context_alignment(self) -> None:
        uid = await repo.create_user(self.db, 24002, "Дина", "Europe/Moscow", "08:00", "23:00")
        await repo.update_user_modules(self.db, uid, ["day"])
        await repo.update_user_karma_enabled(self.db, uid, False)
        user = dict(await repo.get_user(self.db, uid))

        # /pulse
        p_txt, p_kb = await pulse._build_hub_payload(self.db, 24002, "Дина")
        self.assertIn("🌙 Сон и ритм", p_txt)
        self.assertNotIn("Карма", p_txt)
        p_cbs = [b.callback_data for row in p_kb.inline_keyboard for b in row]
        self.assertIn("settings:karma_toggle", p_cbs)
        self.assertNotIn("pulse:history", p_cbs)

        # /evening
        ev = await day_agent_service.build_evening_review(self.db, user)
        self.assertNotIn("КБЖУ за сегодня", ev["text_html"])

        # /week
        wk = await weekly_review_service.build_weekly_review(self.db, user)
        self.assertIn("Спокойный режим", wk["text_html"])
        self.assertNotIn("Карма:", wk["text_html"])
        self.assertNotIn("Питание", wk["text_html"])
        self.assertNotIn("Траты за 7 дн.", wk["text_html"])

        # LLM context
        snap = await context_builder.build_user_day_snapshot(self.db, user)
        llm_ctx = context_builder.format_context_for_llm(snap)
        self.assertIn("карма отключена", llm_ctx)
        self.assertNotIn("Холодильник:", llm_ctx)
        self.assertNotIn("Финансы за месяц:", llm_ctx)

        # /help
        msg_help = _FakeMessage(24002, "Дина", "/help")
        await start.cmd_help(msg_help, self.db)  # type: ignore[arg-type]
        help_txt = msg_help.answers[-1][0]
        self.assertIn("/today", help_txt)
        self.assertIn("/feedback", help_txt)
        self.assertNotIn("/pantry", help_txt)
        self.assertNotIn("/wardrobe", help_txt)
        self.assertNotIn("Сон и карма", help_txt)

    async def test_3_inbox_self_discovery_and_mod_enable(self) -> None:
        uid = await repo.create_user(self.db, 24003, "Егор", "Europe/Moscow", "08:00", "23:30")
        await repo.update_user_modules(self.db, uid, ["day", "kitchen"])
        user = dict(await repo.get_user(self.db, uid))

        kb = inbox_service.build_inbox_keyboard(
            99,
            [{"id": 1, "item_kind": "expense", "status": "active", "payload_json": "{}"}],
            user=user,
        )
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("settings:mod_enable:home", cbs)

        # Tapping mod_enable activates home and sends updated reply keyboard
        cb_en = _FakeCallback("settings:mod_enable:home", 24003, "Егор")
        await settings.settings_select(cb_en, _MemFSM(), self.db)
        user_after = dict(await repo.get_user(self.db, uid))
        self.assertTrue(is_module_enabled(user_after, "home"))
        self.assertIn("Дом и быт", cb_en.message.answers[-1][0])
        self.assertIn("reply_markup", cb_en.message.answers[-1][1])

        # Student user does not receive adult module prompt
        await repo.update_user_profile_mode(self.db, uid, "student")
        st_user = dict(await repo.get_user(self.db, uid))
        kb_st = inbox_service.build_inbox_keyboard(
            100,
            [{"id": 2, "item_kind": "expense", "status": "active", "payload_json": "{}"}],
            user=st_user,
        )
        cbs_st = [b.callback_data for row in kb_st.inline_keyboard for b in row]
        self.assertNotIn("settings:mod_enable:home", cbs_st)

    async def test_4_compact_today_and_toggle(self) -> None:
        uid = await repo.create_user(self.db, 24004, "Вера", "Europe/Moscow", "08:00", "23:30")
        now = utc_now()
        local_d = local_date_str(now, "Europe/Moscow")
        await repo.add_day_plan_item(self.db, uid, local_d, "Сделать презентацию", is_important=True)
        await repo.upsert_regular_task(self.db, uid, "Протереть пыль", 7, None, local_d)

        user = dict(await repo.get_user(self.db, uid))
        txt_full, kb_full = await render_today(self.db, user, now_utc=now, compact=False)
        self.assertIn("Регулярка по дому:", txt_full)
        self.assertIn("today:view:compact", [b.callback_data for r in kb_full.inline_keyboard for b in r])

        txt_short, kb_short = await render_today(self.db, user, now_utc=now, compact=True)
        self.assertIn("🎯 Главное сегодня:", txt_short)
        self.assertIn("Сделать презентацию", txt_short)
        self.assertNotIn("Регулярка по дому:", txt_short)
        short_cbs = [b.callback_data for r in kb_short.inline_keyboard for b in r]
        self.assertIn("today:view:full", short_cbs)
        self.assertTrue(all(len(r) <= 2 for r in kb_short.inline_keyboard))

        cb_comp = _FakeCallback("today:view:compact", 24004, "Вера")
        await menu.today_view_toggle(cb_comp, self.db)
        u_after = dict(await repo.get_user(self.db, uid))
        self.assertEqual(int(u_after["today_compact"]), 1)
        self.assertIn("🎯 Главное сегодня:", cb_comp.message.edits[-1][0])

        cb_full = _FakeCallback("today:view:full", 24004, "Вера")
        await menu.today_view_toggle(cb_full, self.db)
        u_after2 = dict(await repo.get_user(self.db, uid))
        self.assertEqual(int(u_after2["today_compact"]), 0)
        self.assertIn("Регулярка по дому:", cb_full.message.edits[-1][0])

    async def test_5_weekly_fridge_audit_and_isolation(self) -> None:
        uid = await repo.create_user(self.db, 24005, "Олег", "Europe/Moscow", "08:00", "23:30")
        stranger_uid = await repo.create_user(self.db, 24006, "Чужой", "Europe/Moscow", "08:00", "23:30")
        pids = []
        for idx in range(1, 6):
            pid = await repo.create_pantry_item(self.db, uid, f"Продукт {idx}", 1, "шт", None, "продукты")
            old_ts = f"2026-11-0{idx} 10:00:00"
            await self.db.execute("UPDATE pantry_items SET updated_at = ? WHERE id = ?", (old_ts, pid))
            pids.append(pid)
        stranger_pid = await repo.create_pantry_item(self.db, stranger_uid, "Чужой сыр", 1, "шт", None, "молочное")
        await self.db.execute("UPDATE pantry_items SET updated_at = '2026-11-01 09:00:00' WHERE id = ?", (stranger_pid,))
        await self.db.commit()

        # Page 0 shows 4 oldest items (Продукт 1..4)
        cb0 = _FakeCallback("kitchen:fridge_audit:0", 24005, "Олег")
        await kitchen.fridge_audit_cb(cb0, self.db)
        msg0, kw0 = cb0.message.edits[-1]
        self.assertIn("стр. 1/2", msg0)
        self.assertIn("Продукт 1", msg0)
        self.assertNotIn("Продукт 5", msg0)
        self.assertIn("kitchen:audit_all_ok", [b.callback_data for r in kw0["reply_markup"].inline_keyboard for b in r])

        # audit_ok updates updated_at on pids[0]
        await kitchen.fridge_audit_ok_cb(_FakeCallback(f"kitchen:audit_ok:{pids[0]}:0", 24005, "Олег"), self.db)
        row0 = dict(await (await self.db.execute("SELECT updated_at FROM pantry_items WHERE id = ?", (pids[0],))).fetchone())
        self.assertGreater(str(row0["updated_at"]), "2026-12-01")

        # audit_empty soft-deletes pids[1]
        await kitchen.fridge_audit_empty_cb(_FakeCallback(f"kitchen:audit_empty:{pids[1]}:0", 24005, "Олег"), self.db)
        row1 = dict(await (await self.db.execute("SELECT is_active FROM pantry_items WHERE id = ?", (pids[1],))).fetchone())
        self.assertEqual(int(row1["is_active"]), 0)

        # Cross-user isolation: Oleg cannot touch or delete stranger_pid
        await kitchen.fridge_audit_ok_cb(_FakeCallback(f"kitchen:audit_ok:{stranger_pid}:0", 24005, "Олег"), self.db)
        await kitchen.fridge_audit_empty_cb(_FakeCallback(f"kitchen:audit_empty:{stranger_pid}:0", 24005, "Олег"), self.db)
        s_row = dict(await (await self.db.execute("SELECT is_active, updated_at FROM pantry_items WHERE id = ?", (stranger_pid,))).fetchone())
        self.assertEqual(int(s_row["is_active"]), 1)
        self.assertEqual(str(s_row["updated_at"]), "2026-11-01 09:00:00")

        # audit_all_ok refreshes remaining active items
        await kitchen.fridge_audit_all_ok_cb(_FakeCallback("kitchen:audit_all_ok", 24005, "Олег"), self.db)
        row4 = dict(await (await self.db.execute("SELECT updated_at FROM pantry_items WHERE id = ?", (pids[4],))).fetchone())
        self.assertGreater(str(row4["updated_at"]), "2026-12-01")

        # Student mode is blocked
        await repo.update_user_profile_mode(self.db, uid, "student")
        cb_st = _FakeCallback("kitchen:fridge_audit:0", 24005, "Олег")
        await kitchen.fridge_audit_cb(cb_st, self.db)
        self.assertTrue(cb_st.answered[-1][1])

    async def test_6_retention_analytics_and_owner_admin_stats(self) -> None:
        now = utc_now()
        today_d = now.date().isoformat()
        five_ago = (now.date() - datetime.timedelta(days=5)).isoformat()

        u1 = await repo.create_user(self.db, 24010, "Активный", "UTC", "08:00", "23:00")
        await repo.update_user_modules(self.db, u1, ["day", "kitchen"])
        await repo.update_user_karma_enabled(self.db, u1, False)
        await repo.update_user_today_compact(self.db, u1, True)
        await repo.update_agent_profile(self.db, u1, schedule_style="anchors")
        await repo.create_journal_entry(
            self.db,
            user_id=u1,
            entry_type="diary",
            entry_date=today_d,
            source="text",
            user_text="Запись сегодня",
            title="Запись",
        )

        u2 = await repo.create_user(self.db, 24011, "Студент", "UTC", "08:00", "23:00")
        await repo.update_user_profile_mode(self.db, u2, "student")

        await self.db.execute("UPDATE users SET created_at = ? WHERE id IN (?, ?)", (f"{five_ago} 10:00:00", u1, u2))
        await self.db.commit()

        rep = await analytics_service.build_retention_report(self.db, now_utc=now)
        self.assertEqual(rep["total_users"], 2)
        self.assertEqual(rep["adults"], 1)
        self.assertEqual(rep["students"], 1)
        self.assertEqual(rep["dau"], 1)
        self.assertEqual(rep["wau"], 1)
        self.assertEqual(rep["d2_eligible"], 2)
        self.assertEqual(rep["d2_retained"], 1)
        self.assertEqual(rep["compact_on"], 1)
        self.assertEqual(rep["anchors_cnt"], 1)
        self.assertGreaterEqual(rep["volume_7d"]["journal_7d"], 1)

        txt = analytics_service.format_retention_report(rep, use_html=False)
        self.assertIn("DAU = 1 · WAU = 1", txt)
        self.assertIn("Удержание D2: 1/2 (50%)", txt)

        with patch.dict(os.environ, {"OWNER_TELEGRAM_ID": "24010"}):
            msg_other = _FakeMessage(24011, "Студент", "/admin_stats")
            await stats.cmd_admin_stats(msg_other, self.db)  # type: ignore[arg-type]
            self.assertEqual(msg_other.answers, [])

            msg_owner = _FakeMessage(24010, "Активный", "/admin_stats")
            await stats.cmd_admin_stats(msg_owner, self.db)  # type: ignore[arg-type]
            self.assertEqual(len(msg_owner.answers), 1)
            self.assertIn("Аналитика HiDL", msg_owner.answers[0][0])


if __name__ == "__main__":
    unittest.main()
