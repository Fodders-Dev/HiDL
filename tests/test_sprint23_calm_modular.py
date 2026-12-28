"""Tests for Sprint 23: modular onboarding, adaptive menus, guilt-free /today, and Day Agent anchors."""

from __future__ import annotations

import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiosqlite

from db import repositories as repo
from db.database import init_db
from handlers import day_agent, day_plan, settings, start
from keyboards.common import main_menu_keyboard, more_menu_expanded_keyboard, more_menu_keyboard
from services import day_agent_service
from utils.profile import ALL_MODULES, get_enabled_modules, is_karma_enabled, is_module_enabled
from utils.time import local_date_str, utc_now
from utils.today import render_today
from utils.user import ensure_user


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


class Sprint23CalmModularTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.db.row_factory = aiosqlite.Row
        await init_db(self.db)
        self.addAsyncCleanup(self.db.close)

    async def _add_dated_task(self, uid: int, plan_date: str, title: str, age_days: int) -> int:
        old_dt = (utc_now() - datetime.timedelta(days=age_days)).strftime("%Y-%m-%d %H:%M:%S")
        plan = await repo.get_day_plan(self.db, uid, plan_date)
        pid = int(plan["id"]) if plan else await repo.upsert_day_plan(self.db, uid, plan_date, [])
        cur = await self.db.execute(
            """
            INSERT INTO day_plan_items
            (plan_id, user_id, title, category, is_important, done, synced_to_today, created_at, updated_at)
            VALUES (?, ?, ?, 'misc', 0, 0, 0, ?, ?)
            """,
            (pid, uid, title, old_dt, old_dt),
        )
        await self.db.commit()
        return int(cur.lastrowid)

    async def test_1_modular_start_and_legacy_defaults(self) -> None:
        # Legacy user keeps all modules and karma=1
        legacy_id = await repo.create_user(self.db, 23001, "Олд", "Europe/Moscow", "08:00", "23:30")
        legacy = dict(await repo.get_user(self.db, legacy_id))
        self.assertEqual(get_enabled_modules(legacy), ALL_MODULES)
        self.assertTrue(is_karma_enabled(legacy))

        # New Fast Start -> calm default: ["day", "kitchen"], karma_enabled=0, schedule_style="anchors"
        fsm = _MemFSM()
        cb_fast = _FakeCallback("regfast:start", 23002, "Новичок")
        await start.regfast_start(cb_fast, fsm, self.db)
        fast_user = dict(await repo.get_user_by_telegram_id(self.db, 23002))
        self.assertEqual(get_enabled_modules(fast_user), ("day", "kitchen"))
        self.assertFalse(is_karma_enabled(fast_user))
        fast_prof = await repo.get_or_create_agent_profile(self.db, int(fast_user["id"]))
        self.assertEqual(fast_prof["schedule_style"], "anchors")

        # Custom module picker flow regmod:open -> toggle -> apply
        fsm2 = _MemFSM()
        await start.regmod_callbacks(_FakeCallback("regmod:open", 23003, "Алиса"), fsm2, self.db)
        await start.regmod_callbacks(_FakeCallback("regmod:toggle:home", 23003, "Алиса"), fsm2, self.db)
        await start.regmod_callbacks(_FakeCallback("regmod:toggle:wellness", 23003, "Алиса"), fsm2, self.db)
        await start.regmod_callbacks(_FakeCallback("regmod:apply", 23003, "Алиса"), fsm2, self.db)
        alice = dict(await repo.get_user_by_telegram_id(self.db, 23003))
        self.assertEqual(get_enabled_modules(alice), ("day", "kitchen", "home", "wellness"))
        self.assertFalse(is_karma_enabled(alice))
        alice_prof = await repo.get_or_create_agent_profile(self.db, int(alice["id"]))
        self.assertEqual(alice_prof["schedule_style"], "anchors")

    async def test_2_adaptive_menus_and_settings_toggles(self) -> None:
        uid = await repo.create_user(self.db, 23010, "Миша", "Europe/Moscow", "08:00", "23:30")
        await repo.update_user_modules(self.db, uid, ["day", "kitchen"])
        await repo.update_user_karma_enabled(self.db, uid, False)
        user = dict(await repo.get_user(self.db, uid))

        reply_kb = main_menu_keyboard(user)
        reply_texts = [b.text for row in reply_kb.keyboard for b in row]
        self.assertIn("🍽 Еда и покупки", reply_texts)
        self.assertIn("🎯 План на день", reply_texts)
        self.assertNotIn("🌙 Сон и карма", reply_texts)

        more_kb = more_menu_expanded_keyboard(user)
        more_texts = [b.text for row in more_kb.inline_keyboard for b in row]
        self.assertIn("🧩 Модули", more_texts)
        self.assertNotIn("👗 Гардероб", more_texts)
        self.assertNotIn("🏠 Наш дом (пара)", more_texts)
        self.assertNotIn("💊 Витамины", more_texts)

        # Toggle module via settings UI + apply
        fsm = _MemFSM()
        await settings.settings_select(_FakeCallback("settings:modules", 23010, "Миша"), fsm, self.db)
        await settings.settings_select(_FakeCallback("settings:mod_toggle:home", 23010, "Миша"), fsm, self.db)
        cb_apply = _FakeCallback("settings:modules_apply", 23010, "Миша")
        await settings.settings_select(cb_apply, fsm, self.db)
        updated = dict(await repo.get_user(self.db, uid))
        self.assertTrue(is_module_enabled(updated, "home"))
        self.assertIn("reply_markup", cb_apply.message.answers[-1][1])

        # Toggle karma on/off resets mom strictness cleanly when turned off
        await self.db.execute("UPDATE users SET strictness = 'mom' WHERE id = ?", (uid,))
        await self.db.commit()
        await settings.settings_select(_FakeCallback("settings:karma_toggle", 23010, "Миша"), fsm, self.db)
        after_on = dict(await repo.get_user(self.db, uid))
        self.assertTrue(is_karma_enabled(after_on))
        await settings.settings_select(_FakeCallback("settings:karma_toggle", 23010, "Миша"), fsm, self.db)
        after_off = dict(await repo.get_user(self.db, uid))
        self.assertFalse(is_karma_enabled(after_off))
        self.assertEqual(after_off["strictness"], "neutral")

        # Student mode forces kitchen/home/family off
        await repo.update_user_modules(self.db, uid, ALL_MODULES)
        await repo.update_user_profile_mode(self.db, uid, "student")
        st_user = dict(await repo.get_user(self.db, uid))
        self.assertTrue(is_module_enabled(st_user, "day"))
        self.assertTrue(is_module_enabled(st_user, "wellness"))
        self.assertFalse(is_module_enabled(st_user, "kitchen"))
        self.assertFalse(is_module_enabled(st_user, "home"))
        self.assertFalse(is_module_enabled(st_user, "family"))

    async def test_3_guilt_free_today_freshness_and_amnesty(self) -> None:
        now = utc_now()
        # Calm user with no activity history: no fresh-start banner, no Карма, no Очки, no КБЖУ
        calm_id = await repo.create_user(self.db, 23020, "Тимур", "Europe/Moscow", "08:00", "23:30")
        await repo.update_user_modules(self.db, calm_id, ["day", "kitchen"])
        await repo.update_user_karma_enabled(self.db, calm_id, False)
        await repo.update_user_pulse_flags(self.db, calm_id, pulse_enabled=False)
        calm_u = dict(await repo.get_user(self.db, calm_id))
        txt_new, kb_new = await render_today(self.db, calm_u, now_utc=now)
        self.assertIn("🌿 Спокойный режим", txt_new)
        self.assertNotIn("Карма:", txt_new)
        self.assertNotIn("Очки:", txt_new)
        self.assertNotIn("КБЖУ:", txt_new)
        self.assertNotIn("Регулярка по дому:", txt_new)
        self.assertNotIn("С возвращением", txt_new)

        await repo.update_user_pulse_flags(self.db, calm_id, pulse_enabled=True)
        txt_rhythm, _ = await render_today(self.db, dict(await repo.get_user(self.db, calm_id)), now_utc=now)
        self.assertIn("🌤 Ритм дня:", txt_rhythm)
        self.assertNotIn("Карма:", txt_rhythm)

        # Freshness gate on full user untouched for 10+ days
        full_id = await repo.create_user(self.db, 23021, "Лео", "Europe/Moscow", "08:00", "23:30")
        local_d = local_date_str(now, "Europe/Moscow")
        old_d = (datetime.date.fromisoformat(local_d) - datetime.timedelta(days=12)).isoformat()
        old_ts = f"{old_d} 10:00:00"

        # Stale pantry expired 2 days ago, but pantry untouched for 12 days
        exp_d = (datetime.date.fromisoformat(local_d) - datetime.timedelta(days=2)).isoformat()
        pid = await repo.create_pantry_item(self.db, full_id, "Йогурт старый", 1, "шт", exp_d, "молочное")
        await self.db.execute("UPDATE pantry_items SET updated_at = ? WHERE id = ?", (old_ts, pid))
        # Stale meal log 12 days ago -> 0 today should hide КБЖУ
        ml_id = await repo.add_meal_log(self.db, full_id, old_d, "Старый ужин", kcal=500, protein_g=20)
        await self.db.execute("UPDATE meal_logs SET created_at = ? WHERE id = ?", (old_ts, ml_id))
        # 4 overdue regular tasks with zero recent done date
        for idx in range(1, 5):
            await repo.upsert_regular_task(self.db, full_id, f"Уборка {idx}", 7, None, old_d)
        # Activity 5 days ago triggers fresh start + ancient task (>14d) + stranger task
        five_d = (datetime.date.fromisoformat(local_d) - datetime.timedelta(days=5)).isoformat()
        await repo.create_journal_entry(
            self.db,
            user_id=full_id,
            entry_type="diary",
            entry_date=five_d,
            source="text",
            user_text="Запись 5 дней назад",
            title="Запись",
        )
        ancient_id = await self._add_dated_task(full_id, local_d, "Древний проект 20 дн.", 20)
        stranger_id = await repo.create_user(self.db, 23022, "Чужой", "Europe/Moscow", "08:00", "23:30")
        stranger_task = await self._add_dated_task(stranger_id, local_d, "Чужая древняя задача", 25)
        await repo.update_karma_state(self.db, full_id, score=25)
        await self.db.commit()

        full_u = dict(await repo.get_user(self.db, full_id))
        txt_paused, kb_paused = await render_today(self.db, full_u, now_utc=now)
        self.assertIn("С возвращением", txt_paused)
        self.assertIn("ждут обновления (4)", txt_paused)
        self.assertNotIn("🔁 Регулярка по дому:", txt_paused)
        self.assertNotIn("КБЖУ:", txt_paused)
        self.assertNotIn("Просрочка", txt_paused)
        cbs_paused = [b.callback_data for r in kb_paused.inline_keyboard for b in r]
        self.assertIn("dplan:fresh_start", cbs_paused)
        self.assertIn("dplan:stale_amnesty_ask", cbs_paused)
        self.assertTrue(all(len(r) <= 2 for r in kb_paused.inline_keyboard))

        # Run amnesty ask -> do; only owner's >14d task moves to ideas, stranger's stays intact
        fsm = _MemFSM()
        cb_ask = _FakeCallback("dplan:stale_amnesty_ask", 23021, "Лео")
        await day_plan.day_plan_callbacks(cb_ask, fsm, self.db)
        self.assertIn("Отпустить старые задачи (1 шт.)", cb_ask.message.edits[-1][0])

        cb_do = _FakeCallback("dplan:stale_amnesty_do", 23021, "Лео")
        await day_plan.day_plan_callbacks(cb_do, fsm, self.db)
        self.assertIsNone(await repo.get_day_plan_item(self.db, full_id, ancient_id))
        self.assertIsNotNone(await repo.get_day_plan_item(self.db, stranger_id, stranger_task))
        ideas = await repo.list_journal_entries(self.db, full_id, entry_type="idea", limit=20)
        self.assertTrue(any(e["user_text"] == "Древний проект 20 дн." for e in ideas))

        # Fresh start gently lifts low karma and hides banner on repeat same-day render
        await self._add_dated_task(full_id, local_d, "Ещё один хвост 18 дн.", 18)
        cb_fresh = _FakeCallback("dplan:fresh_start", 23021, "Лео")
        await day_plan.day_plan_callbacks(cb_fresh, fsm, self.db)
        ks_after = await repo.get_or_create_karma_state(self.db, full_id)
        self.assertEqual(int(ks_after["score"]), 70)
        full_u_after = dict(await repo.get_user(self.db, full_id))
        txt_repeat, kb_repeat = await render_today(self.db, full_u_after, now_utc=now)
        self.assertNotIn("С возвращением", txt_repeat)
        self.assertNotIn("dplan:fresh_start", [b.callback_data for r in kb_repeat.inline_keyboard for b in r])

    async def test_4_day_agent_anchors_and_replan_now(self) -> None:
        uid = await repo.create_user(self.db, 23030, "Кира", "Europe/Moscow", "08:00", "23:30")
        await repo.update_user_modules(self.db, uid, ["day", "kitchen"])
        await repo.update_agent_profile(self.db, uid, schedule_style="anchors")
        user = dict(await repo.get_user(self.db, uid))

        now_morning = datetime.datetime(2026, 12, 8, 5, 0, 0)  # 08:00 Moscow
        local_d = local_date_str(now_morning, "Europe/Moscow")
        wd = datetime.date.fromisoformat(local_d).weekday()
        await repo.create_schedule_block(self.db, uid, "Утренний созвон", "09:30", "10:30", str(wd))
        await repo.create_schedule_block(self.db, uid, "Вечерний созвон", "16:00", "17:00", str(wd))
        await repo.add_day_plan_item(self.db, uid, local_d, "Ключевой отчёт", is_important=True)

        plan = await day_agent_service.build_day_schedule(
            self.db, user, local_date=local_d, now_utc=now_morning, use_llm=False
        )
        kinds = {b["block_kind"] for b in plan["blocks"]}
        self.assertIn("event", kinds)
        self.assertIn("task", kinds)
        # Anchors mode does NOT add unsolicited meal, workout, leisure, rest, or chore blocks
        for noisy in ("meal", "workout", "leisure", "rest", "chore"):
            self.assertNotIn(noisy, kinds)

        # Prefs style toggle flips anchors <-> timeline and invalidates planned blocks
        cb_style = _FakeCallback("agent:prefs_style", 23030, "Кира")
        await day_agent.agent_prefs_style_cb(cb_style, self.db)
        prof_toggled = await repo.get_or_create_agent_profile(self.db, uid)
        self.assertEqual(prof_toggled["schedule_style"], "timeline")

        # Switch back to anchors and test replan_now at 12:30 Moscow (09:30 UTC) drops past 09:30-10:30 event
        await repo.update_agent_profile(self.db, uid, schedule_style="anchors")
        now_midday = datetime.datetime(2026, 12, 8, 9, 30, 0)  # 12:30 Moscow
        res_mid = await day_agent_service.build_day_schedule(
            self.db, user, local_date=local_d, now_utc=now_midday, replan_from_now=True, use_llm=False
        )
        titles_mid = [b["title"] for b in res_mid["blocks"]]
        self.assertNotIn("Утренний созвон", titles_mid)
        self.assertIn("Вечерний созвон", titles_mid)
        self.assertIn("Ключевой отчёт", titles_mid)
        for b in res_mid["blocks"]:
            self.assertGreaterEqual(day_agent_service.hhmm_to_minutes(b["start_time"]), 12 * 60 + 30)


if __name__ == "__main__":
    unittest.main()
