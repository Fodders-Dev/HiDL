"""Milestone M5 tests: Pulse stale guard (#10892), biological windows (#10884/#116),
fair karma & dynamic grace refund, 3-miss slot_off, student isolation, menu/today/settings UX, and MCP shutdown."""

from __future__ import annotations

import datetime
import json
import unittest
import warnings
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiosqlite
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiohttp.test_utils import TestClient, TestServer

from config import MCPSettings
from db import repositories as repo
from db.database import init_db
from handlers import menu, pulse, settings as settings_handler
from mcp_server.app import create_mcp_app
from mcp_server.tools import call_mcp_tool
from services import karma_service, pulse_service
from utils.profile import get_disabled_pulse_slots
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
    def __init__(
        self,
        tg_id: int,
        full_name: str,
        text: str = "",
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> None:
        self.from_user = SimpleNamespace(id=tg_id, first_name=full_name, full_name=full_name)
        self.chat = SimpleNamespace(id=tg_id)
        self.message_id = 5001
        self.text = text
        self.html_text = text
        self.reply_markup = reply_markup
        self.bot = None
        self.answers: list[tuple[str, dict]] = []
        self.edits: list[tuple[str, dict]] = []
        self.markup_edits: list[object] = []

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append((text, kwargs))

    async def edit_text(self, text: str, **kwargs) -> None:
        self.edits.append((text, kwargs))
        if "reply_markup" in kwargs:
            self.reply_markup = kwargs["reply_markup"]

    async def edit_reply_markup(self, reply_markup=None, **kwargs) -> None:
        self.reply_markup = reply_markup
        self.markup_edits.append(reply_markup)


class _FakeCallback:
    def __init__(
        self,
        data: str,
        tg_id: int,
        full_name: str,
        *,
        text: str = "",
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=tg_id, first_name=full_name, full_name=full_name)
        self.message = _FakeMessage(tg_id, full_name, text=text, reply_markup=reply_markup)
        self.bot = None
        self.answered: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False, **kwargs) -> None:
        self.answered.append((text, show_alert))


class _FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.deleted: list[tuple[int, int]] = []
        self.cleared_markup: list[tuple[int, int]] = []

    async def send_message(self, chat_id: int, text: str, reply_markup=None, **kwargs):
        mid = len(self.sent) + 100
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup, "message_id": mid})
        return SimpleNamespace(chat=SimpleNamespace(id=chat_id), message_id=mid)

    async def delete_message(self, chat_id: int, message_id: int, **kwargs):
        self.deleted.append((chat_id, message_id))
        return True

    async def edit_message_reply_markup(self, chat_id: int, message_id: int, reply_markup=None, **kwargs):
        self.cleared_markup.append((chat_id, message_id))
        return True


class M5PulseUxMcpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)
        self.addAsyncCleanup(self.db.close)

    async def test_1_10892_same_day_stale_wake_and_slot_max_age_silent_skip(self) -> None:
        # User in Asia/Novosibirsk (UTC+7): wake 06:30 local on 2026-12-13 == 2026-12-12T23:30:00 UTC.
        # Evaluated at 16:12 local on the SAME local_date (2026-12-13T09:12:00 UTC -> +9h42m > 4h SLOT_MAX_AGE).
        uid = await repo.create_user(self.db, 50001, "Наталья", "Asia/Novosibirsk", "06:30", "23:00")
        chk = await repo.upsert_pulse_checkin(
            self.db,
            uid,
            "2026-12-13",
            "wake",
            "sleep",
            "2026-12-12T23:30:00",
            "2026-12-12T23:30:00",
            status="pending",
        )
        # Also test a stale food slot on the same day (>3.5h)
        lunch_chk = await repo.upsert_pulse_checkin(
            self.db,
            uid,
            "2026-12-13",
            "lunch",
            "food",
            "2026-12-13T05:30:00",  # 12:30 local
            "2026-12-13T05:30:00",
            status="pending",
        )

        bot = _FakeBot()
        now_1612 = datetime.datetime(2026, 12, 13, 9, 12, 0)  # 16:12 Asia/Novosibirsk
        with patch.object(pulse_service, "compute_daily_slots", return_value=[]):
            sent = await pulse_service.process_pulse_tick(self.db, bot, now_utc=now_1612)

        self.assertEqual(sent, 0)
        self.assertEqual(len(bot.sent), 0)
        wake_after = await repo.get_pulse_checkin_by_id(self.db, int(chk["id"]))
        lunch_after = await repo.get_pulse_checkin_by_id(self.db, int(lunch_chk["id"]))
        self.assertEqual(wake_after["status"], "skipped")
        self.assertEqual(lunch_after["status"], "skipped")
        state = await repo.get_or_create_karma_state(self.db, uid)
        self.assertEqual(int(state["score"]), 70)
        self.assertEqual(int(state["sleep_debt"]), 0)
        self.assertEqual(int(state["food_debt"]), 0)

    async def test_2_10884_116_extended_food_and_wake_windows(self) -> None:
        uid = await repo.create_user(self.db, 50002, "Артём", "Europe/Moscow", "06:30", "23:30")
        bot = _FakeBot()

        # Lunch scheduled at 12:30 MSK (09:30 UTC) -> steps [30, 35, 40] -> closes at +105m (11:15 UTC)
        t_lunch = datetime.datetime(2026, 12, 13, 9, 30, 0)
        await repo.upsert_pulse_checkin(
            self.db, uid, "2026-12-13", "lunch", "food", t_lunch.isoformat(), t_lunch.isoformat(), status="pending"
        )
        with patch.object(pulse_service, "compute_daily_slots", return_value=[]):
            await pulse_service.process_pulse_tick(self.db, bot, now_utc=t_lunch)  # ping 1 -> next +30m
            self.assertEqual(len(bot.sent), 1)
            # At +20m: must NOT ping yet
            await pulse_service.process_pulse_tick(self.db, bot, now_utc=t_lunch + datetime.timedelta(minutes=20))
            self.assertEqual(len(bot.sent), 1)
            # At +30m: ping 2 -> next +35m (at +65m)
            await pulse_service.process_pulse_tick(self.db, bot, now_utc=t_lunch + datetime.timedelta(minutes=30))
            self.assertEqual(len(bot.sent), 2)
            # At +62m (where old system already ignored!): still open, not pinged or ignored
            await pulse_service.process_pulse_tick(self.db, bot, now_utc=t_lunch + datetime.timedelta(minutes=62))
            chk_62 = await repo.get_pulse_checkin(self.db, uid, "2026-12-13", "lunch")
            self.assertEqual(chk_62["status"], "pending")
            self.assertEqual(len(bot.sent), 2)
            # At +65m: ping 3 -> next +40m (at +105m)
            await pulse_service.process_pulse_tick(self.db, bot, now_utc=t_lunch + datetime.timedelta(minutes=65))
            self.assertEqual(len(bot.sent), 3)
            # At +104m: still pending
            await pulse_service.process_pulse_tick(self.db, bot, now_utc=t_lunch + datetime.timedelta(minutes=104))
            chk_104 = await repo.get_pulse_checkin(self.db, uid, "2026-12-13", "lunch")
            self.assertEqual(chk_104["status"], "pending")
            # At +105m: ignored (-5 karma, +1 food_debt)
            await pulse_service.process_pulse_tick(self.db, bot, now_utc=t_lunch + datetime.timedelta(minutes=105))
            chk_105 = await repo.get_pulse_checkin(self.db, uid, "2026-12-13", "lunch")
            self.assertEqual(chk_105["status"], "ignored")

        st = await repo.get_or_create_karma_state(self.db, uid)
        self.assertEqual(int(st["score"]), 65)
        self.assertEqual(int(st["food_debt"]), 1)

        # Wake scheduled at 06:30 MSK (03:30 UTC) on 2026-12-14 -> steps [30, 40, 50] -> closes at +120m
        t_wake = datetime.datetime(2026, 12, 14, 3, 30, 0)
        await repo.upsert_pulse_checkin(
            self.db, uid, "2026-12-14", "wake", "sleep", t_wake.isoformat(), t_wake.isoformat(), status="pending"
        )
        with patch.object(pulse_service, "compute_daily_slots", return_value=[]):
            await pulse_service.process_pulse_tick(self.db, bot, now_utc=t_wake)  # ping 1 -> +30m
            await pulse_service.process_pulse_tick(self.db, bot, now_utc=t_wake + datetime.timedelta(minutes=30))  # ping 2 -> +40m (+70m)
            await pulse_service.process_pulse_tick(self.db, bot, now_utc=t_wake + datetime.timedelta(minutes=70))  # ping 3 -> +50m (+120m)
            chk_119 = await repo.get_pulse_checkin(self.db, uid, "2026-12-14", "wake")
            self.assertEqual(chk_119["status"], "pending")
            await pulse_service.process_pulse_tick(self.db, bot, now_utc=t_wake + datetime.timedelta(minutes=120))
            chk_120 = await repo.get_pulse_checkin(self.db, uid, "2026-12-14", "wake")
            self.assertEqual(chk_120["status"], "ignored")

        # Late wake grace refund within 180m of resolved_at_utc (e.g. +150m after ignore) refunds +5
        user = dict(await repo.get_user(self.db, uid))
        wake_grace = await pulse_service.complete_checkin(
            self.db, user, int(chk_120["id"]), now_utc=t_wake + datetime.timedelta(minutes=120 + 150)
        )
        self.assertTrue(wake_grace["ok"])
        self.assertTrue(wake_grace["grace_refunded"])
        self.assertEqual(wake_grace["karma"]["delta"], 5)

    async def test_3_fair_karma_skip_and_dynamic_grace_refund(self) -> None:
        uid = await repo.create_user(self.db, 50003, "Лена", "Europe/Moscow", "08:00", "23:00")
        user = dict(await repo.get_user(self.db, uid))
        now = datetime.datetime(2026, 12, 13, 10, 0, 0)

        # Honest skip: -2 karma, +0 debt
        chk_skip = await repo.upsert_pulse_checkin(
            self.db, uid, "2026-12-13", "afternoon", "tasks", now.isoformat(), now.isoformat(), status="pending"
        )
        res_skip = await pulse_service.skip_checkin(self.db, user, int(chk_skip["id"]), now_utc=now)
        self.assertEqual(res_skip["karma"]["delta"], -2)
        self.assertEqual(res_skip["karma"]["score_after"], 68)
        self.assertEqual(int(res_skip["karma"]["state"]["tasks_debt"]), 0)

        # Pre-existing -10 ignored event -> dynamic refund = +10
        chk_old = await repo.upsert_pulse_checkin(
            self.db, uid, "2026-12-12", "dinner", "food", now.isoformat(), now.isoformat(), status="pending"
        )
        await karma_service.record_karma_event(
            self.db, user, domain="food", event_type="checkin_ignored", delta=-10,
            reason="Игнор чек-ина «Ужин»", now_utc=now - datetime.timedelta(days=1), local_date_override="2026-12-12"
        )
        await repo.update_pulse_checkin(
            self.db, int(chk_old["id"]), status="ignored", resolved_at_utc=now.isoformat()
        )
        res_old = await pulse_service.complete_checkin(
            self.db, user, int(chk_old["id"]), now_utc=now + datetime.timedelta(minutes=10)
        )
        self.assertEqual(res_old["karma"]["delta"], 10)

        # New -5 ignored event -> dynamic refund = +5
        chk_new = await repo.upsert_pulse_checkin(
            self.db, uid, "2026-12-13", "dinner", "food", now.isoformat(), now.isoformat(), status="pending"
        )
        await karma_service.record_karma_event(
            self.db, user, domain="food", event_type="checkin_ignored", delta=-5,
            reason="Игнор чек-ина «Ужин»", now_utc=now, local_date_override="2026-12-13"
        )
        await repo.update_pulse_checkin(
            self.db, int(chk_new["id"]), status="ignored", resolved_at_utc=now.isoformat()
        )
        res_new = await pulse_service.complete_checkin(
            self.db, user, int(chk_new["id"]), now_utc=now + datetime.timedelta(minutes=10)
        )
        self.assertEqual(res_new["karma"]["delta"], 5)

    async def test_4_three_miss_slot_off_suggestion_and_dedicated_callback(self) -> None:
        from utils.time import local_date_str, utc_now

        uid = await repo.create_user(self.db, 50004, "Наталья", "Asia/Novosibirsk", "06:30", "23:00")
        user = dict(await repo.get_user(self.db, uid))
        today_s = local_date_str(utc_now(), "Asia/Novosibirsk")
        today_d = datetime.date.fromisoformat(today_s)
        prev_dates = [(today_d - datetime.timedelta(days=k)).isoformat() for k in (3, 2, 1)]
        for i, d_str in enumerate(prev_dates):
            st = "ignored" if i < 2 else "skipped"
            await repo.upsert_pulse_checkin(
                self.db, uid, d_str, "lunch", "food", f"{d_str}T06:00:00", f"{d_str}T06:00:00", status=st
            )
        today_chk = await repo.upsert_pulse_checkin(
            self.db, uid, today_s, "lunch", "food", f"{today_s}T06:00:00", f"{today_s}T06:00:00", status="pending"
        )

        ctx = await pulse_service._gather_slot_context(self.db, user, today_s, "lunch")
        self.assertTrue(ctx.get("suggest_disable_slot"))
        ks = await repo.get_or_create_karma_state(self.db, uid)
        _, kb = pulse_service.build_pulse_message(today_chk, ks, level=1, context=ctx, user=user)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("pulse:slot_off:lunch", cbs)

        # Tap pulse:slot_off:lunch from Pulse card -> disables lunch idempotently & updates card
        cb_card = _FakeCallback("pulse:slot_off:lunch", 50004, "Наталья", text="🍽 Обед", reply_markup=kb)
        await pulse.cb_pulse_slot_off(cb_card, self.db)
        user_after = dict(await repo.get_user(self.db, uid))
        self.assertIn("lunch", get_disabled_pulse_slots(user_after))
        self.assertTrue(cb_card.message.edits)
        self.assertIn("отключён", cb_card.message.edits[-1][0])
        today_after = await repo.get_pulse_checkin_by_id(self.db, int(today_chk["id"]))
        self.assertEqual(today_after["status"], "skipped")

        # Re-enable via pulse:slot_toggle:lunch, then test /week in-place markup update
        await pulse_service.set_pulse_slot_enabled(self.db, user_after, "lunch", True)
        week_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🧭 План на завтра", callback_data="agent:tomorrow")],
                [InlineKeyboardButton(text="🔕 Отключить «Обед»", callback_data="pulse:slot_off:lunch")],
                [InlineKeyboardButton(text="⬅️ Меню", callback_data="main:menu")],
            ]
        )
        cb_week = _FakeCallback(
            "pulse:slot_off:lunch",
            50004,
            "Наталья",
            text="📊 Итоги недели",
            reply_markup=week_kb,
        )
        await pulse.cb_pulse_slot_off(cb_week, self.db)
        self.assertEqual(len(cb_week.message.edits), 0)
        self.assertEqual(len(cb_week.message.markup_edits), 1)
        new_cbs = [b.callback_data for row in cb_week.message.reply_markup.inline_keyboard for b in row]
        self.assertNotIn("pulse:slot_off:lunch", new_cbs)
        self.assertIn("agent:tomorrow", new_cbs)
        self.assertIn("lunch", get_disabled_pulse_slots(dict(await repo.get_user(self.db, uid))))

    async def test_5_hygiene_student_isolation_menu_today_and_settings_city_sync(self) -> None:
        # 5a. cb_pulse_hygiene keeps is_student=True (no kbju:add / kitchen:quick_pick)
        stu_uid = await repo.create_user(self.db, 50005, "Дима", "Europe/Moscow", "08:00", "23:00")
        await repo.update_user_profile_mode(self.db, stu_uid, "student")
        wake_chk = await repo.upsert_pulse_checkin(
            self.db, stu_uid, "2026-12-13", "wake", "sleep", "2026-12-13T05:00:00", "2026-12-13T05:00:00"
        )
        cb_hyg = _FakeCallback(f"pulse:hygiene:{wake_chk['id']}:water", 50005, "Дима")
        await pulse.cb_pulse_hygiene(cb_hyg, self.db)
        hyg_cbs = [b.callback_data for row in cb_hyg.message.reply_markup.inline_keyboard for b in row]
        self.assertNotIn("kbju:add", hyg_cbs)
        self.assertNotIn("kitchen:quick_pick", hyg_cbs)
        self.assertIn("today:menu", hyg_cbs)

        # 5b. more:menu loads user and respects modules; food:plate routes to nutrition.render_kbju_card
        ad_uid = await repo.create_user(self.db, 50006, "Лера", "Europe/Moscow", "08:00", "23:30")
        await repo.update_user_modules(self.db, ad_uid, ["day", "kitchen"])
        fsm = _MemFSM()
        cb_more = _FakeCallback("more:menu", 50006, "Лера")
        await menu.more_callbacks(cb_more, self.db, fsm)
        more_cbs = [
            b.callback_data
            for row in cb_more.message.answers[-1][1]["reply_markup"].inline_keyboard
            for b in row
        ]
        self.assertNotIn("hh:hub", more_cbs)
        self.assertNotIn("more:home", more_cbs)

        cb_plate = _FakeCallback("food:plate", 50006, "Лера")
        await menu.food_callbacks(cb_plate, self.db, fsm)
        self.assertTrue(cb_plate.message.edits)
        self.assertIn("КБЖУ", cb_plate.message.edits[-1][0])

        # 5c. utils/today.py shows "🌱 Отпустить старые" even when recent_stale ALSO exists
        now = datetime.datetime(2026, 12, 13, 10, 0, 0)
        today_d = "2026-12-13"
        recent_id = await repo.add_day_plan_item(self.db, ad_uid, today_d, "Свежий висяк 8 дн")
        ancient_id = await repo.add_day_plan_item(self.db, ad_uid, today_d, "Старый висяк 20 дн")
        await self.db.execute(
            "UPDATE day_plan_items SET created_at = ? WHERE id = ?",
            ((now - datetime.timedelta(days=8)).isoformat(), recent_id),
        )
        await self.db.execute(
            "UPDATE day_plan_items SET created_at = ? WHERE id = ?",
            ((now - datetime.timedelta(days=20)).isoformat(), ancient_id),
        )
        await self.db.commit()
        ad_user = dict(await repo.get_user(self.db, ad_uid))
        _, today_kb = await render_today(self.db, ad_user, now_utc=now)
        today_cbs = [b.callback_data for row in today_kb.inline_keyboard for b in row]
        self.assertIn("dplan:stale_amnesty_ask", today_cbs)
        self.assertIn("dplan:stale_triage:0", today_cbs)

        # 5d. /settings timezone change calls sync_agent_city_for_timezone and NEVER alters meal_profile
        await repo.upsert_wellness(self.db, ad_uid, meal_profile="vegan")
        await repo.get_or_create_agent_profile(self.db, ad_uid)  # Moscow initially
        tz_fsm = _MemFSM()
        tz_msg = _FakeMessage(50006, "Лера", text="Asia/Novosibirsk")
        await settings_handler.settings_timezone(tz_msg, tz_fsm, self.db)
        prof_after = await repo.get_or_create_agent_profile(self.db, ad_uid)
        self.assertEqual(prof_after["city"], "Новосибирск")
        well_after = await repo.get_wellness(self.db, ad_uid)
        self.assertEqual(well_after["meal_profile"], "vegan")

        # Custom city is preserved across timezone change
        await repo.update_agent_profile(self.db, ad_uid, city="Томск", city_is_custom=1)
        tz_msg2 = _FakeMessage(50006, "Лера", text="Europe/Samara")
        await settings_handler.settings_timezone(tz_msg2, tz_fsm, self.db)
        prof_custom = await repo.get_or_create_agent_profile(self.db, ad_uid)
        self.assertEqual(prof_custom["city"], "Томск")

    async def test_6_mcp_task_ownership_and_zero_warning_shutdown(self) -> None:
        uid1 = await repo.create_user(self.db, 50007, "Юзер 1", "Europe/Moscow", "08:00", "23:00")
        uid2 = await repo.create_user(self.db, 50008, "Юзер 2", "Europe/Moscow", "08:00", "23:00")
        t2_id = await repo.add_day_plan_item(self.db, uid2, "2026-12-13", "Чужая задача")
        t1_id = await repo.add_day_plan_item(self.db, uid1, "2026-12-13", "Своя задача")

        cfg = MCPSettings(
            host="127.0.0.1",
            port=8765,
            public_base_url="https://mcp.example.com",
            owner_telegram_id=50007,
            access_password="pass",
            bearer_token="tok",
            allow_diary=True,
            readonly=False,
            access_token_ttl_sec=3600,
            refresh_token_ttl_sec=86400,
        )
        err_res = await call_mcp_tool(
            self.db, cfg, "hidl_set_task_done", {"task_id": t2_id, "done": True}, user_id=uid1
        )
        self.assertTrue(err_res.get("isError"))
        other_after = await repo.get_day_plan_item(self.db, uid2, t2_id)
        self.assertEqual(int(other_after["done"]), 0)

        with patch("mcp_server.tools.repo.mark_day_plan_item_done", wraps=repo.mark_day_plan_item_done) as spy_mark:
            ok_res = await call_mcp_tool(
                self.db, cfg, "hidl_set_task_done", {"task_id": t1_id, "done": True}, user_id=uid1
            )
        self.assertFalse(ok_res.get("isError", False))
        spy_mark.assert_awaited_once_with(self.db, t1_id, done=True, user_id=uid1)
        own_after = await repo.get_day_plan_item(self.db, uid1, t1_id)
        self.assertEqual(int(own_after["done"]), 1)

        # aiohttp app starts & shuts down with zero DeprecationWarning
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", DeprecationWarning)
            app = create_mcp_app(self.db, cfg)
            client = TestClient(TestServer(app))
            await client.start_server()
            resp = await client.get("/internal/status", headers={"Authorization": "Bearer tok"})
            self.assertEqual(resp.status, 200)
            await client.close()

        app_deprecations = [
            w for w in caught
            if issubclass(w.category, DeprecationWarning)
            and "Changing state of started or joined application" in str(w.message)
        ]
        self.assertEqual(app_deprecations, [], [str(w.message) for w in app_deprecations])

    async def test_7_vegan_household_isolation_and_mcp_fresh_pantry(self) -> None:
        # Vegan user + omnivore partner in the same household
        vegan_uid = await repo.create_user(self.db, 50009, "Веган", "Europe/Moscow", "08:00", "23:00")
        omni_uid = await repo.create_user(self.db, 50010, "Партнёр", "Europe/Moscow", "08:00", "23:00")
        hid = await repo.get_or_create_household(self.db, vegan_uid)
        await repo.set_user_household(self.db, omni_uid, hid)
        await repo.upsert_wellness(self.db, vegan_uid, meal_profile="vegan")
        await repo.upsert_wellness(self.db, omni_uid, meal_profile="omnivore")

        now = utc_now()
        today_d = local_date_str(now, "Europe/Moscow")
        expired_d = (datetime.date.fromisoformat(today_d) - datetime.timedelta(days=3)).isoformat()

        # Partner plans an omnivore dish with meat/dairy for today's lunch
        omni_rec = await repo.upsert_user_recipe(
            self.db,
            omni_uid,
            title="Куриный суп с сыром",
            base_servings=2,
            time_minutes=30,
            ingredients=[{"name": "куриная грудка", "qty": 300, "unit": "g"}, {"name": "сыр", "qty": 50, "unit": "g"}],
            steps=["Сварить"],
            tags=["lunch"],
        )
        await repo.upsert_meal_plan_slot(
            self.db,
            omni_uid,
            today_d,
            "lunch",
            recipe_id=str(omni_rec["id"]),
            title=omni_rec["title"],
            time_minutes=30,
            ingredients=omni_rec["ingredients"],
            status="planned",
        )

        vegan_user = dict(await repo.get_user(self.db, vegan_uid))

        # 1) /today MUST NOT show partner's omnivore dish to vegan user
        today_txt, _ = await render_today(self.db, vegan_user, now_utc=now)
        self.assertNotIn("Куриный суп", today_txt)

        # 2) pulse_service._gather_slot_context MUST NOT attach partner's omnivore dish
        ctx = await pulse_service._gather_slot_context(self.db, vegan_user, today_d, "lunch")
        self.assertIsNone(ctx.get("planned_meal"))

        # 3) cb_pulse_done MUST NOT offer pulse:log_plan for partner's omnivore dish
        chk = await repo.upsert_pulse_checkin(
            self.db, vegan_uid, today_d, "lunch", "food", now.isoformat(), now.isoformat(), status="pending"
        )
        cb_done = _FakeCallback(f"pulse:done:{chk['id']}", 50009, "Веган")
        await pulse.cb_pulse_done(cb_done, self.db)
        done_cbs = [b.callback_data for r in cb_done.message.reply_markup.inline_keyboard for b in r]
        self.assertFalse(any(cb.startswith("pulse:log_plan:") for cb in done_cbs), done_cbs)

        # 4) MCP hidl_get_today MUST NOT expose partner's omnivore dish to vegan user
        cfg = MCPSettings(
            host="127.0.0.1",
            port=8765,
            public_base_url="https://mcp.example.com",
            owner_telegram_id=50009,
            access_password="pass",
            bearer_token="tok",
            allow_diary=True,
            readonly=False,
            access_token_ttl_sec=3600,
            refresh_token_ttl_sec=86400,
        )
        today_mcp = await call_mcp_tool(self.db, cfg, "hidl_get_today", {"date": today_d}, user_id=vegan_uid)
        today_payload = json.loads(today_mcp["content"][0]["text"])
        self.assertEqual(today_payload["meal_plan_today"], [])

        # 5) Expired pantry item MUST NOT count as fresh in MCP hidl_set_meal_plan(set_slot) or hidl_list_recipes
        await repo.create_pantry_item(self.db, vegan_uid, "Нут", 400.0, "g", expired_d, "бобовые")
        v_rec = await repo.upsert_user_recipe(
            self.db,
            vegan_uid,
            title="Тёплый нут со специями",
            base_servings=2,
            time_minutes=15,
            ingredients=[{"name": "нут", "qty": 300, "unit": "g"}],
            steps=["Прогреть"],
            tags=["vegan", "dinner"],
        )
        set_slot_res = await call_mcp_tool(
            self.db,
            cfg,
            "hidl_set_meal_plan",
            {"mode": "set_slot", "date": today_d, "meal_slot": "dinner", "recipe_id": str(v_rec["id"])},
            user_id=vegan_uid,
        )
        set_payload = json.loads(set_slot_res["content"][0]["text"])
        missing_names = [m["name"].lower() for m in set_payload["missing_shopping"]]
        self.assertTrue(any("нут" in nm for nm in missing_names), set_payload)

        list_res = await call_mcp_tool(
            self.db,
            cfg,
            "hidl_list_recipes",
            {"query": "Тёплый нут", "almost_ready_only": False},
            user_id=vegan_uid,
        )
        list_payload = json.loads(list_res["content"][0]["text"])
        matched = [r for r in list_payload["recipes"] if r["id"] == str(v_rec["id"])]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["missing_count"], 1)
        self.assertEqual(matched[0]["coverage"], 0.0)


if __name__ == "__main__":
    unittest.main()
