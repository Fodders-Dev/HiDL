"""Integration & unit tests for Sprint 20 (Tracks A-D completeness)."""

from __future__ import annotations

import datetime
import json
import unittest
import warnings
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiosqlite
from aiohttp.test_utils import TestClient, TestServer

import main as bot_main
from config import MCPSettings
from db import repositories as repo
from db.database import init_db
from handlers import day_agent, guides, home_tasks, inbox, kitchen, meds, day_plan, stats
from mcp_server.app import create_mcp_app
from mcp_server.tools import call_mcp_tool, list_enabled_tools
from scheduler.reminder import ReminderScheduler
from services import day_agent_service, inbox_parser, inbox_service, kitchen_ai, weekly_review_service
from utils.today import render_today
from utils.time import local_date_str, utc_now
from utils.user import ensure_user


class _FakeState:
    def __init__(self) -> None:
        self.state = None
        self.data: dict = {}

    async def get_state(self):
        return self.state

    async def set_state(self, state) -> None:
        self.state = state

    async def clear(self) -> None:
        self.state = None
        self.data.clear()

    async def update_data(self, **kwargs) -> None:
        self.data.update(kwargs)

    async def get_data(self) -> dict:
        return dict(self.data)


class _FakeMessage:
    def __init__(self, tg_id: int, full_name: str, text: str = "", message_id: int = 2001) -> None:
        self.from_user = SimpleNamespace(id=tg_id, full_name=full_name)
        self.chat = SimpleNamespace(id=tg_id)
        self.text = text
        self.message_id = message_id
        self.reply_to_message = None
        self.answers: list[tuple[str, dict]] = []
        self.edits: list[tuple[str, dict]] = []

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append((text, kwargs))

    async def edit_text(self, text: str, **kwargs) -> None:
        self.edits.append((text, kwargs))


class _FakeCallback:
    def __init__(self, tg_id: int, full_name: str, data: str, bot=None) -> None:
        self.from_user = SimpleNamespace(id=tg_id, full_name=full_name)
        self.data = data
        self.bot = bot
        self.message = _FakeMessage(tg_id, full_name)
        self.answered: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False, **kwargs) -> None:
        self.answered.append((text, show_alert))


class _FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_message(self, chat_id: int, text: str, **kwargs) -> SimpleNamespace:
        self.sent.append({"chat_id": chat_id, "text": text, "kwargs": kwargs})
        return SimpleNamespace(message_id=len(self.sent) + 500)


class Sprint20CompletenessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)

        self.owner = dict(await ensure_user(self.db, 992001, "Дима"))
        self.uid = int(self.owner["id"])
        await self.db.execute(
            "UPDATE users SET timezone = 'Europe/Moscow', wake_up_time = '08:00', sleep_time = '23:00' WHERE id = ?",
            (self.uid,),
        )
        await self.db.commit()
        self.owner = dict(await repo.get_user(self.db, self.uid))

        self.partner = dict(await ensure_user(self.db, 992002, "Настя"))
        self.partner_uid = int(self.partner["id"])
        hid = await repo.get_or_create_household(self.db, self.uid)
        await repo.set_user_household(self.db, self.partner_uid, hid)
        await self.db.execute(
            "UPDATE users SET timezone = 'Europe/Moscow', wake_up_time = '08:00', sleep_time = '23:00' WHERE id = ?",
            (self.partner_uid,),
        )
        await self.db.commit()

        self.student = dict(await ensure_user(self.db, 992003, "Саша"))
        self.student_uid = int(self.student["id"])
        await self.db.execute(
            "UPDATE users SET timezone = 'Europe/Moscow', profile_mode = 'student', wake_up_time = '08:00', sleep_time = '23:00' WHERE id = ?",
            (self.student_uid,),
        )
        await self.db.commit()
        self.student = dict(await repo.get_user(self.db, self.student_uid))

    async def test_track_a_shutdown_executor_and_mcp_appkeys_no_warning(self) -> None:
        """Track A: _shutdown_default_executor сбрасывает executor, а MCP App не шлёт NotAppKeyWarning."""
        fake_exec = MagicMock()
        fake_loop = SimpleNamespace(_default_executor=fake_exec)
        self.assertTrue(bot_main._shutdown_default_executor(fake_loop))  # noqa: SLF001
        fake_exec.shutdown.assert_called_once_with(wait=False, cancel_futures=True)
        self.assertIsNone(fake_loop._default_executor)
        self.assertFalse(bot_main._shutdown_default_executor(fake_loop))  # noqa: SLF001

        cfg = MCPSettings(
            host="127.0.0.1",
            port=8088,
            public_base_url="http://localhost:8088",
            owner_telegram_id=992001,
            access_password="",
            bearer_token="test-static-secret",
            allow_diary=True,
            readonly=False,
            access_token_ttl_sec=3600,
            refresh_token_ttl_sec=86400,
        )
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            app = create_mcp_app(self.db, settings=cfg)
            server = TestServer(app)
            async with TestClient(server) as client:
                r_health = await client.get("/health")
                self.assertEqual(r_health.status, 200)
                r_mcp = await client.post(
                    "/mcp",
                    headers={"Authorization": "Bearer test-static-secret"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                )
                self.assertEqual(r_mcp.status, 200)

        appkey_warns = [w for w in caught if "NotAppKeyWarning" in str(type(w.message).__name__) or "AppKey" in str(w.message)]
        self.assertEqual(appkey_warns, [], appkey_warns)

    async def test_track_b_pantry_expired_triage_and_today_button(self) -> None:
        """Track B1: пакетная разборка просрочки в /pantry и /today + блок student."""
        now_day = datetime.datetime(2026, 12, 6, 11, 0)  # 14:00 MSK
        yesterday = "2026-12-05"
        with patch("handlers.kitchen.utc_now", return_value=now_day), patch("utils.today.utc_now", return_value=now_day):
            p1 = await repo.create_pantry_item(self.db, self.uid, "Кефир", 500, "мл", yesterday, "молочка")
            p2 = await repo.create_pantry_item(self.db, self.uid, "Творог", 200, "г", yesterday, "молочка")
            p3 = await repo.create_pantry_item(self.db, self.uid, "Соус песто", 150, "г", yesterday, "соусы")

            today_txt, today_kb = await render_today(self.db, self.owner, now_utc=now_day)
            today_cbs = [b.callback_data for row in today_kb.inline_keyboard for b in row]
            self.assertIn("kitchen:fridge_expired_triage", today_cbs)
            self.assertIn("истёк", today_txt)

            fridge_txt, fridge_kb = await kitchen._build_fridge_payload(self.db, 992001, "Дима")  # noqa: SLF001
            fridge_cbs = [b.callback_data for row in fridge_kb.inline_keyboard for b in row]
            self.assertIn("kitchen:fridge_expired_triage:0", fridge_cbs)

            cb_tri = _FakeCallback(992001, "Дима", "kitchen:fridge_expired_triage:0")
            await kitchen.fridge_expired_triage_cb(cb_tri, self.db)
            self.assertIn("Разбор просрочки (3 шт.)", cb_tri.message.edits[-1][0])

            # Extend p1 +7 days, mark p2 used, clear rest (p3)
            cb_ext = _FakeCallback(992001, "Дима", f"kitchen:exp_ext:{p1}:7:0")
            await kitchen.fridge_expired_extend_cb(cb_ext, self.db)
            row1 = await kitchen._find_user_pantry_item(self.db, self.uid, p1)  # noqa: SLF001
            self.assertEqual(row1["expires_at"], "2026-12-13")

            cb_used = _FakeCallback(992001, "Дима", f"kitchen:exp_used:{p2}:0")
            await kitchen.fridge_expired_remove_one_cb(cb_used, self.db)
            self.assertIsNone(await kitchen._find_user_pantry_item(self.db, self.uid, p2))  # noqa: SLF001

            cb_clr = _FakeCallback(992001, "Дима", "kitchen:exp_clear_do")
            await kitchen.fridge_expired_clear_do_cb(cb_clr, self.db)
            self.assertIsNone(await kitchen._find_user_pantry_item(self.db, self.uid, p3))  # noqa: SLF001

            cb_stu = _FakeCallback(992003, "Саша", "kitchen:fridge_expired_triage:0")
            await kitchen.fridge_expired_triage_cb(cb_stu, self.db)
            self.assertIn("Ученик", cb_stu.answered[-1][0])

    async def test_track_b_crud_gaps_delete_first_and_cook_done_parity(self) -> None:
        """Track B2-B3: Rename задач, Edit дневника, кнопки med/zones, перенос /shoplist и паритет cook_done."""
        now_day = datetime.datetime(2026, 12, 6, 11, 0)  # 14:00 MSK (outside quiet hours)
        today = local_date_str(now_day, "Europe/Moscow")

        # 1. day_plan rename UI
        dp_id = await repo.add_day_plan_item(self.db, self.uid, today, "Старая задача", is_important=True)
        st = _FakeState()
        cb_ren = _FakeCallback(992001, "Дима", f"dplan:ren:{dp_id}")
        await day_plan.day_plan_callbacks(cb_ren, st, self.db)
        self.assertEqual(st.state, day_plan.DayPlanState.rename_item)
        msg_ren = _FakeMessage(992001, "Дима", text="Новая задача")
        await day_plan.day_plan_rename_item_msg(msg_ren, st, self.db)
        updated_dp = await repo.get_day_plan_item(self.db, self.uid, dp_id)
        self.assertEqual(updated_dp["title"], "Новая задача")

        # 2. diary/idea edit UI
        je_id = await repo.create_journal_entry(
            self.db, user_id=self.uid, entry_type="idea", entry_date=today, source="text", user_text="Старая идея", title="Старая идея"
        )
        st_d = _FakeState()
        cb_de = _FakeCallback(992001, "Дима", f"diary:edit:{je_id}:idea")
        await inbox.diary_callbacks(cb_de, st_d, self.db)
        self.assertEqual(st_d.state, inbox.DiaryEditState.edit_text)
        msg_de = _FakeMessage(992001, "Дима", text="Свежая идея для отпуска")
        await inbox.diary_edit_text_msg(msg_de, st_d, self.db)
        updated_je = await repo.get_journal_entry(self.db, self.uid, je_id)
        self.assertEqual(updated_je["user_text"], "Свежая идея для отпуска")

        # 3. Meds & Zones callbacks
        cb_med = _FakeCallback(992001, "Дима", "med:list")
        await meds.meds_callbacks(cb_med, _FakeState(), self.db)
        self.assertTrue(cb_med.message.answers)

        cb_zone = _FakeCallback(992001, "Дима", "home:zones")
        await home_tasks.home_zones_cb(cb_zone)
        self.assertIn("Зона недели:", cb_zone.message.edits[-1][0])

        # 4. Delete-first: guides has no /shoplist; kitchen.send_shoplist handles /shoplist
        self.assertFalse(hasattr(guides, "shoplist"))
        msg_shop = _FakeMessage(992001, "Дима", text="/shoplist")
        await kitchen.send_shoplist(msg_shop, self.db)
        self.assertIn("Список покупок", msg_shop.answers[0][0])

        # 5. cook_done parity: partner push + tail cleanup
        await repo.create_pantry_item(self.db, self.uid, "Гречка", 220, "г", None, "крупы")
        st_c = _FakeState()
        await st_c.update_data(recipe_id="buckwheat_mushrooms", servings=2, missing=[], back_category="all", back_page=0)
        bot = _FakeBot()
        cb_cook = _FakeCallback(992001, "Дима", "kitchen:cook_done", bot=bot)
        with patch("services.household_service.utc_now", return_value=now_day):
            await kitchen.cook_commit(cb_cook, st_c, self.db)
        self.assertTrue(any(s["chat_id"] == 992002 for s in bot.sent), bot.sent)

    async def test_track_c_mcp_tools_life_os_and_privacy(self) -> None:
        """Track C: 6 новых MCP 2.0 инструментов для Агента дня, культуры, гардероба и Памяти жизни."""
        settings = MCPSettings(
            host="127.0.0.1",
            port=8088,
            public_base_url="http://localhost:8088",
            owner_telegram_id=992001,
            access_password="",
            bearer_token="test-static-secret",
            allow_diary=True,
            readonly=False,
            access_token_ttl_sec=3600,
            refresh_token_ttl_sec=86400,
        )
        names = {t["name"] for t in list_enabled_tools(settings)}
        self.assertTrue(
            {
                "hidl_get_day_agent",
                "hidl_manage_day_agent",
                "hidl_suggest_culture",
                "hidl_get_wardrobe",
                "hidl_get_life_vault",
                "hidl_add_life_vault_item",
            }.issubset(names)
        )

        r_add = await call_mcp_tool(
            self.db,
            settings,
            "hidl_manage_day_agent",
            {
                "action": "add_block",
                "date": "2026-12-06",
                "title": "MCP Тест-блок",
                "start_time": "16:00",
                "end_time": "16:45",
                "block_kind": "task",
            },
            user_id=self.uid,
        )
        self.assertFalse(r_add.get("isError"))
        payload_add = json.loads(r_add["content"][0]["text"])
        self.assertEqual(payload_add["block"]["title"], "MCP Тест-блок")

        r_get = await call_mcp_tool(
            self.db, settings, "hidl_get_day_agent", {"date": "2026-12-06"}, user_id=self.uid
        )
        self.assertIn("MCP Тест-блок", r_get["content"][0]["text"])

        r_cult = await call_mcp_tool(
            self.db, settings, "hidl_suggest_culture", {"user_request": "выходные", "use_web": False}, user_id=self.uid
        )
        self.assertGreaterEqual(len(json.loads(r_cult["content"][0]["text"])["items"]), 1)

        await repo.create_wardrobe_item(self.db, self.uid, title="Чёрное пальто", category="outerwear", warmth=4)
        r_ward = await call_mcp_tool(self.db, settings, "hidl_get_wardrobe", {"action": "list"}, user_id=self.uid)
        self.assertIn("Чёрное пальто", r_ward["content"][0]["text"])

        # Add health_doc -> forced personal even if scope='household' passed, never leaked to partner!
        r_vadd = await call_mcp_tool(
            self.db,
            settings,
            "hidl_add_life_vault_item",
            {"title": "Секретный анализ крови", "kind": "health_doc", "scope": "household"},
            user_id=self.uid,
        )
        v_item = json.loads(r_vadd["content"][0]["text"])["item"]
        self.assertEqual(v_item["scope"], "personal")

        r_partner_v = await call_mcp_tool(
            self.db, settings, "hidl_get_life_vault", {"query": "анализ"}, user_id=self.partner_uid
        )
        self.assertEqual(json.loads(r_partner_v["content"][0]["text"])["count"], 0)

    async def test_track_d_chat_adjust_web_afisha_evening_and_weekly(self) -> None:
        """Track D: чат-правки графика, веб-афиша с fallback, /evening + ночной тик, /week + воскресный тик."""
        now_day = datetime.datetime(2026, 12, 6, 11, 0)  # 2026-12-06 Sunday 14:00 MSK
        today = local_date_str(now_day, "Europe/Moscow")

        # Seed open workout block & focus block at 15:30 and 16:30
        await repo.replace_planned_agent_blocks(
            self.db,
            self.uid,
            today,
            [
                {"start_time": "15:30", "end_time": "16:00", "duration_min": 30, "block_kind": "workout", "title": "Домашняя тренировка"},
                {"start_time": "16:30", "end_time": "17:20", "duration_min": 50, "block_kind": "task", "title": "Главное дело"},
            ],
        )

        # 1. Conversational shift
        out_shift = await inbox_service.capture_and_process_text(
            self.db,
            self.owner,
            chat_id=992001,
            message_id=701,
            text="застрял на созвоне, сдвинь всё после 15:00 на час",
            now_utc=now_day,
        )
        self.assertIn("Сдвинула блоков", out_shift.reply_text)
        blocks_after_shift = await repo.list_agent_blocks(self.db, self.uid, today)
        self.assertTrue(any(b["start_time"] == "17:30" and b["title"] == "Главное дело" for b in blocks_after_shift))

        # 2. Conversational replace workout with rest
        out_rep = await inbox_service.capture_and_process_text(
            self.db,
            self.owner,
            chat_id=992001,
            message_id=702,
            text="сегодня без тренировки, замени на отдых",
            now_utc=now_day,
        )
        self.assertIn("на отдых", out_rep.reply_text)
        blocks_after_rep = await repo.list_agent_blocks(self.db, self.uid, today)
        self.assertTrue(any(b["block_kind"] == "rest" for b in blocks_after_rep))

        # 3. Live web afisha + citation/truncation cleanup + fallback on exception
        async def _ok_web(_sys, _usr):
            return {
                "items": [
                    {
                        "title": "Выставка авангарда в ГЭС-2",
                        "category": "выставки",
                        "duration_min": 90,
                        "suggested_slot": (
                            "Суббота или воскресенье, 12–13 декабря; время посещения лучше уточнить "
                            "на официальном сайте площадки перед выездом"
                        ),
                        "why": "Редкая экспозиция на этих выходных. ([morepost.ru](https://morepost.ru/moscow/event/long-slug))",
                        "how_to_go": "Дом культуры ГЭС-2 ([afisha365.ru](https://afisha365.ru/msk/afisha/12-de",
                    }
                ]
            }

        res_live = await day_agent_service.suggest_cultural_events(
            self.db, self.owner, now_utc=now_day, web_search_fn=_ok_web, use_web=True
        )
        self.assertTrue(res_live["live_afisha"])
        self.assertEqual(res_live["items"][0]["title"], "Выставка авангарда в ГЭС-2")
        self.assertNotIn("http", res_live["items"][0]["why"])
        self.assertNotIn("[", res_live["items"][0]["why"])
        self.assertNotIn("http", res_live["items"][0]["how_to_go"])
        self.assertNotIn("[", res_live["items"][0]["how_to_go"])
        slot_val = res_live["items"][0]["suggested_slot"]
        self.assertTrue(slot_val.endswith("…"))
        self.assertNotIn("перед выездо…", slot_val)

        async def _fail_web(_sys, _usr):
            raise RuntimeError("network down")

        res_fb = await day_agent_service.suggest_cultural_events(
            self.db, self.owner, now_utc=now_day, web_search_fn=_fail_web, use_web=True
        )
        self.assertFalse(res_fb["live_afisha"])
        self.assertGreaterEqual(len(res_fb["items"]), 1)

        # 4. Evening review + rollover + proactive evening tick dedupe
        await repo.add_day_plan_item(self.db, self.uid, today, "Незакрытый хвост", is_important=False)
        ev_msg = _FakeMessage(992001, "Дима", text="/evening")
        with patch("handlers.day_agent.utc_now", return_value=now_day):
            await day_agent.cmd_evening(ev_msg, _FakeState(), self.db)
        self.assertIn("Вечернее закрытие дня", ev_msg.answers[0][0])

        await repo.update_agent_profile(self.db, self.uid, proactive_enabled=1)
        bot = _FakeBot()
        sched = ReminderScheduler(bot, self.db)
        evening_utc = datetime.datetime(2026, 12, 6, 19, 30)  # 22:30 MSK (30m before 23:00 sleep)
        c1 = await sched._tick_day_agent(now_utc=evening_utc)  # noqa: SLF001
        c2 = await sched._tick_day_agent(now_utc=evening_utc)  # noqa: SLF001
        self.assertEqual(c1, 1)
        self.assertEqual(c2, 0)

        # 5. Weekly review + student privacy + Sunday tick dedupe
        wk_msg = _FakeMessage(992001, "Дима", text="/week")
        await stats.cmd_week(wk_msg, self.db)
        self.assertIn("Итоги недели", wk_msg.answers[0][0])
        self.assertIn("Траты за 7 дн.", wk_msg.answers[0][0])

        wk_stu = await weekly_review_service.build_weekly_review(self.db, self.student, now_utc=now_day)
        self.assertIsNone(wk_stu["metrics"]["spent_week"])
        self.assertNotIn("Траты за 7 дн.", wk_stu["text_html"])

        sun_evening_utc = datetime.datetime(2026, 12, 6, 16, 30)  # Sunday 19:30 MSK
        w1 = await sched._tick_weekly_review(now_utc=sun_evening_utc)  # noqa: SLF001
        w2 = await sched._tick_weekly_review(now_utc=sun_evening_utc)  # noqa: SLF001
        self.assertEqual(w1, 1)
        self.assertEqual(w2, 0)


if __name__ == "__main__":
    unittest.main()
