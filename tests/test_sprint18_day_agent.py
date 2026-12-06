import datetime
import pathlib
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiosqlite

from db import repositories as repo
from db.database import init_db
from db.repos import day_agent_repo
from handlers import day_agent
from scheduler.reminder import ReminderScheduler
from services import day_agent_service, inbox_parser, inbox_service
from utils.today import render_today
from utils.user import ensure_user


class _FakeState:
    def __init__(self) -> None:
        self.state = None
        self.data: dict = {}

    async def clear(self) -> None:
        self.state = None
        self.data.clear()

    async def set_state(self, state) -> None:
        self.state = state

    async def update_data(self, **kwargs) -> None:
        self.data.update(kwargs)

    async def get_data(self) -> dict:
        return dict(self.data)


class _FakeMessage:
    def __init__(self, tg_id: int, full_name: str, text: str = "") -> None:
        self.from_user = SimpleNamespace(id=tg_id, full_name=full_name)
        self.chat = SimpleNamespace(id=tg_id)
        self.text = text
        self.answers: list[tuple[str, dict]] = []
        self.edits: list[tuple[str, dict]] = []

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append((text, kwargs))

    async def edit_text(self, text: str, **kwargs) -> None:
        self.edits.append((text, kwargs))


class _FakeCallback:
    def __init__(self, tg_id: int, full_name: str, data: str) -> None:
        self.from_user = SimpleNamespace(id=tg_id, full_name=full_name)
        self.data = data
        self.message = _FakeMessage(tg_id, full_name)
        self.answered: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False, **kwargs) -> None:
        self.answered.append((text, show_alert))


class _FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_message(self, chat_id: int, text: str, **kwargs) -> SimpleNamespace:
        self.sent.append({"chat_id": chat_id, "text": text, "kwargs": kwargs})
        return SimpleNamespace(message_id=len(self.sent) + 100)


class Sprint18DayAgentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)

        self.owner = dict(await ensure_user(self.db, 98001, "Продюсер"))
        await self.db.execute(
            "UPDATE users SET timezone = 'Europe/Moscow', wake_up_time = '08:00', sleep_time = '23:00' WHERE id = ?",
            (int(self.owner["id"]),),
        )
        await self.db.commit()
        self.owner = dict(await ensure_user(self.db, 98001, "Продюсер"))

        self.stranger = dict(await ensure_user(self.db, 98002, "Чужой"))
        self.student = dict(await ensure_user(self.db, 98003, "Ученик"))
        await self.db.execute(
            "UPDATE users SET timezone = 'Europe/Moscow', profile_mode = 'student', wake_up_time = '08:00', sleep_time = '23:00' WHERE id = ?",
            (int(self.student["id"]),),
        )
        await self.db.commit()
        self.student = dict(await ensure_user(self.db, 98003, "Ученик"))

        self.now_morning = datetime.datetime(2026, 12, 5, 5, 10, 0)  # 08:10 MSK
        self.today_msk = "2026-12-05"

    async def test_repo_crud_privacy_and_reexports(self) -> None:
        self.assertIs(repo.get_or_create_agent_profile, day_agent_repo.get_or_create_agent_profile)
        self.assertIs(repo.list_agent_blocks, day_agent_repo.list_agent_blocks)
        self.assertIs(repo.replace_planned_agent_blocks, day_agent_repo.replace_planned_agent_blocks)

        uid = int(self.owner["id"])
        sid = int(self.stranger["id"])

        prof = await repo.get_or_create_agent_profile(self.db, uid)
        self.assertEqual(prof["city"], "Москва")
        self.assertEqual(prof["proactive_enabled"], 0)
        self.assertEqual(prof["pace"], "balanced")

        blk = await repo.create_agent_block(
            self.db,
            uid,
            self.today_msk,
            start_time="10:00",
            end_time="10:50",
            duration_min=50,
            block_kind="task",
            title="Личное дело владельца",
        )
        bid = int(blk["id"])

        # Stranger isolation on read/update/status/delete
        self.assertIsNone(await repo.get_agent_block(self.db, sid, bid))
        self.assertIsNone(await repo.update_agent_block(self.db, sid, bid, title="Взлом"))
        self.assertIsNone(await repo.set_agent_block_status(self.db, sid, bid, "done"))
        self.assertFalse(await repo.delete_agent_block(self.db, sid, bid))

        # Owner can update and delete
        upd = await repo.update_agent_block(self.db, uid, bid, title="Обновлённое дело")
        self.assertEqual(upd["title"], "Обновлённое дело")
        self.assertTrue(await repo.delete_agent_block(self.db, uid, bid))

    async def test_build_day_schedule_playbooks_sync_and_student_mode(self) -> None:
        uid = int(self.owner["id"])
        await repo.upsert_meal_plan_slot(
            self.db,
            uid,
            self.today_msk,
            "lunch",
            title="Гречка с грибами",
            recipe_id="buckwheat_mushrooms",
            time_minutes=25,
            ingredients=[{"name": "гречка", "amount": 100, "unit": "г"}],
        )
        task_id = await repo.add_day_plan_item(self.db, uid, self.today_msk, "Запустить релиз сайта", is_important=True)
        await repo.create_schedule_event(
            self.db,
            uid,
            self.today_msk,
            "11:00",
            "12:00",
            "Созвон с командой",
        )

        plan = await day_agent_service.build_day_schedule(
            self.db,
            self.owner,
            local_date=self.today_msk,
            now_utc=self.now_morning,
            force_rebuild=True,
        )
        blocks = plan["blocks"]
        kinds = {b["block_kind"] for b in blocks}
        self.assertTrue({"event", "meal", "task", "workout", "leisure", "rest"}.issubset(kinds), kinds)

        # Verify strictly non-overlapping sorted blocks
        prev_end = 0
        for b in blocks:
            s_m = day_agent_service._to_min(b["start_time"])
            e_m = day_agent_service._to_min(b["end_time"])
            self.assertLess(s_m, e_m, b)
            self.assertGreaterEqual(s_m, prev_end, (b, prev_end))
            prev_end = e_m

        # Playbooks verify every domain kind
        task_blk = next(b for b in blocks if b["block_kind"] == "task" and b["source_id"] == str(task_id))
        meal_blk = next(b for b in blocks if b["block_kind"] == "meal" and "Гречка" in b["title"])
        workout_blk = next(b for b in blocks if b["block_kind"] == "workout")
        leisure_blk = next(b for b in blocks if b["block_kind"] == "leisure")

        for blk, exp_cta in (
            (task_blk, "focus"),
            (meal_blk, "recipe"),
            (workout_blk, "workout"),
            (leisure_blk, "culture"),
        ):
            pb = await day_agent_service.get_or_build_playbook(self.db, self.owner, blk)
            self.assertTrue(pb.get("start_step"))
            self.assertGreaterEqual(len(pb.get("steps") or []), 3)
            self.assertTrue(pb.get("watch_out"))
            self.assertTrue(pb.get("done_criteria"))
            self.assertEqual(pb.get("cta_type"), exp_cta)

        # Complete task block -> marks day_plan_item done & awards points once (idempotent)
        done_res = await day_agent_service.complete_agent_block(self.db, self.owner, int(task_blk["id"]), now_utc=self.now_morning)
        self.assertEqual(done_res["points_awarded"], 5)
        self.assertEqual(done_res["synced_target"], "План на день")
        dp_item = await repo.get_day_plan_item(self.db, uid, task_id)
        self.assertEqual(dp_item["done"], 1)

        # Rebuild mid-day preserves done block!
        rebuilt = await day_agent_service.build_day_schedule(
            self.db,
            self.owner,
            local_date=self.today_msk,
            now_utc=datetime.datetime(2026, 12, 5, 10, 0, 0),  # 13:00 MSK
            force_rebuild=True,
            preserve_done=True,
        )
        done_kept = [b for b in rebuilt["blocks"] if int(b["id"]) == int(task_blk["id"])]
        self.assertEqual(len(done_kept), 1)
        self.assertEqual(done_kept[0]["status"], "done")

        # Student mode hides adult meals and home chores
        st_plan = await day_agent_service.build_day_schedule(
            self.db,
            self.student,
            local_date=self.today_msk,
            now_utc=self.now_morning,
            force_rebuild=True,
        )
        st_kinds = {b["block_kind"] for b in st_plan["blocks"]}
        self.assertNotIn("meal", st_kinds)
        self.assertNotIn("chore", st_kinds)
        self.assertIn("task", st_kinds)
        self.assertIn("rest", st_kinds)

    async def test_handlers_culture_prefs_today_and_natural_queries(self) -> None:
        state = _FakeState()
        day_mid = datetime.datetime(2026, 12, 5, 11, 0, 0)  # 14:00 MSK
        with (
            patch("handlers.day_agent.utc_now", return_value=day_mid),
            patch("services.day_agent_service.utc_now", return_value=day_mid),
            patch("utils.today.utc_now", return_value=day_mid),
        ):
            msg_cmd = _FakeMessage(98001, "Продюсер", text="/agent")
            await day_agent.cmd_agent(msg_cmd, state, self.db)
            self.assertTrue(msg_cmd.answers)
            self.assertIn("Личный Агент дня", msg_cmd.answers[-1][0])

            # /today integrates active block + button (for matching today's date)
            today_txt, today_kb = await render_today(self.db, self.owner)
            self.assertIn("Сейчас (", today_txt)
            cb_datas = [btn.callback_data for row in today_kb.inline_keyboard for btn in row]
            self.assertIn("agent:hub", cb_datas)

            # Add manual block -> shift -> delete
            cb_add = _FakeCallback(98001, "Продюсер", "agent:add")
            await day_agent.agent_add_start_cb(cb_add, state, self.db)
            self.assertEqual(state.state, day_agent.DayAgentState.add_block)

            msg_add = _FakeMessage(98001, "Продюсер", text="21:15-21:45 Тестовый вечерний блок")
            await day_agent.agent_add_input_msg(msg_add, state, self.db)
            self.assertIn("Добавила в график", msg_add.answers[-1][0])
            blocks_after = await repo.list_agent_blocks(self.db, int(self.owner["id"]), day_agent.local_date_str(day_agent.utc_now(), "Europe/Moscow"))
            added_blk = next(b for b in blocks_after if "Тестовый вечерний блок" in b["title"])

            cb_shift = _FakeCallback(98001, "Продюсер", f"agent:shift:{added_blk['id']}:15")
            await day_agent.agent_shift_cb(cb_shift, self.db)
            shifted = await repo.get_agent_block(self.db, int(self.owner["id"]), int(added_blk["id"]))
            self.assertEqual(shifted["start_time"], "21:30")

            cb_del = _FakeCallback(98001, "Продюсер", f"agent:del_do:{added_blk['id']}")
            await day_agent.agent_del_do_cb(cb_del, state, self.db)
            self.assertIsNone(await repo.get_agent_block(self.db, int(self.owner["id"]), int(added_blk["id"])))

            # Cultural concierge -> pin into schedule + save to couple_wish vault
            cb_cult = _FakeCallback(98001, "Продюсер", "agent:culture")
            await day_agent.agent_culture_cb(cb_cult, state, self.db)
            self.assertIn("Культура и досуг", cb_cult.message.edits[-1][0])

            cb_pin = _FakeCallback(98001, "Продюсер", "agent:culture_pin:0")
            await day_agent.agent_culture_pin_cb(cb_pin, self.db)
            cb_save = _FakeCallback(98001, "Продюсер", "agent:culture_save:0")
            await day_agent.agent_culture_save_cb(cb_save, self.db)
            vault_wishes = await repo.list_life_vault_items(self.db, int(self.owner["id"]), kind="couple_wish")
            self.assertTrue(vault_wishes)

            # Prefs toggle proactive + pace + city
            cb_pro = _FakeCallback(98001, "Продюсер", "agent:prefs_proactive")
            await day_agent.agent_prefs_proactive_cb(cb_pro, self.db)
            cb_pace = _FakeCallback(98001, "Продюсер", "agent:prefs_pace")
            await day_agent.agent_prefs_pace_cb(cb_pace, self.db)
            prof = await repo.get_or_create_agent_profile(self.db, int(self.owner["id"]))
            self.assertEqual(prof["proactive_enabled"], 1)
            self.assertEqual(prof["pace"], "intense")

            # Natural query parser + inbox_service response
            p_agent = await inbox_parser.analyze_inbox_text("что мне сейчас делать?", self.now_morning, "Europe/Moscow")
            self.assertEqual(p_agent.intent, "query")
            self.assertEqual(p_agent.query_type, "agent")

            p_cult = await inbox_parser.analyze_inbox_text("куда сходить на выходных?", self.now_morning, "Europe/Moscow")
            self.assertEqual(p_cult.intent, "query")
            self.assertEqual(p_cult.query_type, "culture")

            ans_txt, ans_kb, ans_meta = await inbox_service._build_query_response(  # noqa: SLF001
                self.db, self.owner, p_agent, "что мне сейчас делать?", now_utc=self.now_morning
            )
            self.assertEqual(ans_meta.get("query_type"), "agent")
            self.assertIn("С чего начать", ans_txt)

            c_txt, c_kb, c_meta = await inbox_service._build_query_response(  # noqa: SLF001
                self.db, self.owner, p_cult, "куда сходить на выходных?", now_utc=self.now_morning
            )
            self.assertEqual(c_meta.get("query_type"), "culture")
            self.assertIn("Культура и досуг", c_txt)

    async def test_scheduler_tick_day_agent_morning_block_and_dedup(self) -> None:
        bot = _FakeBot()
        sched = ReminderScheduler(bot, self.db)

        # Fast-exit when proactive_enabled == 0
        self.assertEqual(await sched._tick_day_agent(now_utc=self.now_morning), 0)  # noqa: SLF001

        uid = int(self.owner["id"])
        await repo.update_agent_profile(self.db, uid, proactive_enabled=1)

        # 1) Morning brief at 08:05 MSK (05:05 UTC)
        t_morning = datetime.datetime(2026, 12, 5, 5, 5, 0)
        sent1 = await sched._tick_day_agent(now_utc=t_morning)  # noqa: SLF001
        self.assertEqual(sent1, 1)
        self.assertIn("Личный Агент дня", bot.sent[-1]["text"])

        # Re-tick same window does NOT resend morning brief or future blocks
        sent2 = await sched._tick_day_agent(now_utc=t_morning + datetime.timedelta(minutes=2))  # noqa: SLF001
        self.assertEqual(sent2, 0)

        # 2) Explicit planned block at 15:00 MSK triggers coaching push once & dedupes via notified_at
        blk = await repo.create_agent_block(
            self.db,
            uid,
            self.today_msk,
            start_time="15:00",
            end_time="15:45",
            duration_min=45,
            block_kind="task",
            title="Фокус-блок 15:00",
        )
        t_block = datetime.datetime(2026, 12, 5, 12, 2, 0)  # 15:02 MSK
        sent_b1 = await sched._tick_day_agent(now_utc=t_block)  # noqa: SLF001
        self.assertEqual(sent_b1, 1)
        self.assertIn("Пора вкатиться", bot.sent[-1]["text"])

        sent_b2 = await sched._tick_day_agent(now_utc=t_block + datetime.timedelta(minutes=1))  # noqa: SLF001
        self.assertEqual(sent_b2, 0)

        # Quiet mode skips tick cleanly
        await repo.create_agent_block(
            self.db,
            uid,
            self.today_msk,
            start_time="16:00",
            end_time="16:30",
            duration_min=30,
            block_kind="task",
            title="Тихий блок",
        )
        await self.db.execute("UPDATE users SET quiet_mode = 1 WHERE id = ?", (uid,))
        await self.db.commit()
        self.assertEqual(
            await sched._tick_day_agent(now_utc=datetime.datetime(2026, 12, 5, 13, 2, 0)),  # noqa: SLF001
            0,
        )

        # Zero .utcnow() in new files
        root = pathlib.Path(__file__).resolve().parents[1]
        for rel in ("db/repos/day_agent_repo.py", "services/day_agent_service.py", "handlers/day_agent.py"):
            self.assertNotIn("utcnow(", (root / rel).read_text(encoding="utf-8"))
