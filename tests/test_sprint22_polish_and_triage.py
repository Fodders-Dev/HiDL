"""Tests for Sprint 22: /today copy & karma polish, batch stale-task triage, commute & workout buffers."""

from __future__ import annotations

import datetime
import unittest
from types import SimpleNamespace

import aiosqlite

from db import repositories as repo
from db.database import init_db
from handlers import day_agent, day_plan
from services import antiparalysis_service, day_agent_service, karma_service
from utils.time import local_date_str, utc_now
from utils.today import _clip_label, render_today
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
    def __init__(self, tg_id: int, full_name: str, text: str = "", message_id: int = 4001) -> None:
        self.from_user = SimpleNamespace(id=tg_id, full_name=full_name)
        self.chat = SimpleNamespace(id=tg_id)
        self.text = text
        self.message_id = message_id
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


class Sprint22PolishAndTriageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.db.row_factory = aiosqlite.Row
        await init_db(self.db)
        self.addAsyncCleanup(self.db.close)

        self.user = dict(await ensure_user(self.db, 22001, "Fodder"))
        self.uid = int(self.user["id"])
        self.other = dict(await ensure_user(self.db, 22002, "Stranger"))
        self.other_uid = int(self.other["id"])

    async def _add_stale_task(self, uid: int, plan_date: str, title: str, age_days: int) -> int:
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

    def test_karma_alarm_mode_friendly_label(self) -> None:
        mode = karma_service.get_karma_mode(10)
        self.assertEqual(mode["code"], "alarm")
        self.assertEqual(mode["label"], "Режим спасения")
        self.assertNotIn("ТРЕВОГА", mode["label"])
        self.assertNotIn("КАПС", mode["label"])

    def test_clip_label_word_boundary(self) -> None:
        clipped = _clip_label("Начать делать сайт Папе Насти", 16)
        self.assertTrue(clipped.endswith("…"))
        self.assertLessEqual(len(clipped), 16)
        self.assertEqual(clipped, "Начать делать…")

    async def test_today_copy_clean_and_stale_triage_button(self) -> None:
        now = utc_now()
        local_d = local_date_str(now, self.user["timezone"])
        overdue_d = (datetime.date.fromisoformat(local_d) - datetime.timedelta(days=10)).isoformat()
        await repo.upsert_regular_task(
            self.db, self.uid, "Поменять полотенца", 5, None, overdue_d
        )
        await self._add_stale_task(self.uid, local_d, "Начать делать сайт Папе Насти для подарка", 12)
        u = dict(await ensure_user(self.db, 22001, "Fodder"))
        text_one, kb_one = await render_today(self.db, u)
        self.assertIn("🧹 Дом: сегодня 1 дело.", text_one)
        self.assertNotIn("по дому.", text_one)
        self.assertIn("пора обновить", text_one)
        self.assertNotIn("давно не обновлялось", text_one)
        # Task title appears only once (in the 🔁 Регулярка по дому section, not duplicated in top summary)
        self.assertEqual(text_one.count("Поменять полотенца"), 1)
        flat_one = [btn for row in kb_one.inline_keyboard for btn in row]
        unstick_one = [b for b in flat_one if (b.callback_data or "").startswith("dplan:unstick:")]
        self.assertEqual(len(unstick_one), 1)
        self.assertTrue(unstick_one[0].text.startswith("🧩 Разобрать: "))
        self.assertTrue(unstick_one[0].text.endswith("…"))

        await self._add_stale_task(self.uid, local_d, "Починить ванну в квартире", 8)
        text, kb = await render_today(self.db, u)

        self.assertIn("🧹 Дом: сегодня 1 дело.", text)
        self.assertTrue(all(len(row) <= 2 for row in kb.inline_keyboard))
        flat = [btn for row in kb.inline_keyboard for btn in row]
        triage_btns = [b for b in flat if b.callback_data == "dplan:stale_triage:0"]
        self.assertEqual(len(triage_btns), 1)
        self.assertEqual(triage_btns[0].text, "🧹 Все хвосты (2)")
        unstick_btns = [b for b in flat if (b.callback_data or "").startswith("dplan:unstick:")]
        self.assertEqual(len(unstick_btns), 1)
        self.assertEqual(unstick_btns[0].text, "🧩 3 шага по висяку")

    async def test_batch_stale_triage_and_owner_isolation(self) -> None:
        now = utc_now()
        local_d = local_date_str(now, self.user["timezone"])
        id1 = await self._add_stale_task(self.uid, local_d, "Хвост 1 выполненный", 10)
        id2 = await self._add_stale_task(self.uid, local_d, "Хвост 2 в идеи", 9)
        id3 = await self._add_stale_task(self.uid, local_d, "Хвост 3 выкинуть", 8)
        id4 = await self._add_stale_task(self.uid, local_d, "Хвост 4 массовый перенос", 7)
        stranger_id = await self._add_stale_task(self.other_uid, local_d, "Чужая задача", 10)

        await repo.replace_planned_agent_blocks(
            self.db,
            self.uid,
            local_d,
            [
                {
                    "start_time": "10:00",
                    "end_time": "10:50",
                    "duration_min": 50,
                    "block_kind": "task",
                    "title": "Хвост 1 выполненный",
                    "source_type": "day_plan_item",
                    "source_id": str(id1),
                }
            ],
        )

        # Page 0 shows 3 items + next page button
        cb0 = _FakeCallback(22001, "Fodder", "dplan:stale_triage:0")
        await day_plan.day_plan_callbacks(cb0, _FakeState(), self.db)
        msg0, kw0 = cb0.message.edits[-1]
        self.assertIn("стр. 1/2", msg0)
        self.assertIn("Хвост 1 выполненный", msg0)
        self.assertNotIn("Хвост 4 массовый перенос", msg0)
        btns0 = [b.callback_data for row in kw0["reply_markup"].inline_keyboard for b in row]
        self.assertIn("dplan:stale_triage:1", btns0)
        self.assertIn("dplan:stale_all_idea_ask", btns0)

        # Page 1 shows 4th item
        cb1 = _FakeCallback(22001, "Fodder", "dplan:stale_triage:1")
        await day_plan.day_plan_callbacks(cb1, _FakeState(), self.db)
        msg1, _ = cb1.message.edits[-1]
        self.assertIn("стр. 2/2", msg1)
        self.assertIn("Хвост 4 массовый перенос", msg1)

        # Owner isolation: Stranger's item cannot be touched by Fodder
        for act in ("stale_done", "stale_idea", "stale_del"):
            cb_x = _FakeCallback(22001, "Fodder", f"dplan:{act}:{stranger_id}:0")
            await day_plan.day_plan_callbacks(cb_x, _FakeState(), self.db)
            self.assertTrue(cb_x.answered[-1][1])
            still_there = await repo.get_day_plan_item(self.db, self.other_uid, stranger_id)
            self.assertIsNotNone(still_there)
            self.assertEqual(still_there["done"], 0)

        # Done marks done and invalidates planned block
        cb_done = _FakeCallback(22001, "Fodder", f"dplan:stale_done:{id1}:0")
        await day_plan.day_plan_callbacks(cb_done, _FakeState(), self.db)
        item1_after = await repo.get_day_plan_item(self.db, self.uid, id1)
        self.assertEqual(item1_after["done"], 1)
        self.assertEqual(await repo.list_agent_blocks(self.db, self.uid, local_d), [])

        # Idea moves item2 to journal_entries(idea) and removes it from day_plan_items
        cb_idea = _FakeCallback(22001, "Fodder", f"dplan:stale_idea:{id2}:0")
        await day_plan.day_plan_callbacks(cb_idea, _FakeState(), self.db)
        self.assertIsNone(await repo.get_day_plan_item(self.db, self.uid, id2))
        ideas = await repo.list_journal_entries(self.db, self.uid, entry_type="idea", limit=20)
        self.assertTrue(any(e["user_text"] == "Хвост 2 в идеи" for e in ideas))

        # Delete removes item3 without creating an idea
        cb_del = _FakeCallback(22001, "Fodder", f"dplan:stale_del:{id3}:0")
        await day_plan.day_plan_callbacks(cb_del, _FakeState(), self.db)
        self.assertIsNone(await repo.get_day_plan_item(self.db, self.uid, id3))

        # Batch move all remaining -> confirm prompt -> execute
        cb_ask = _FakeCallback(22001, "Fodder", "dplan:stale_all_idea_ask")
        await day_plan.day_plan_callbacks(cb_ask, _FakeState(), self.db)
        ask_msg, ask_kw = cb_ask.message.edits[-1]
        self.assertIn("1 шт.", ask_msg)
        self.assertIn(
            "dplan:stale_all_idea_do",
            [b.callback_data for row in ask_kw["reply_markup"].inline_keyboard for b in row],
        )

        cb_do = _FakeCallback(22001, "Fodder", "dplan:stale_all_idea_do")
        await day_plan.day_plan_callbacks(cb_do, _FakeState(), self.db)
        self.assertIsNone(await repo.get_day_plan_item(self.db, self.uid, id4))
        ideas_after = await repo.list_journal_entries(self.db, self.uid, entry_type="idea", limit=20)
        self.assertTrue(any(e["user_text"] == "Хвост 4 массовый перенос" for e in ideas_after))
        empty_msg, _ = cb_do.message.edits[-1]
        self.assertIn("чистый", empty_msg)

    async def test_save_plan_invalidates_day_agent_and_agent_screen_shows_triage(self) -> None:
        now = utc_now()
        local_d = local_date_str(now, self.user["timezone"])

        await repo.replace_planned_agent_blocks(
            self.db,
            self.uid,
            local_d,
            [
                {
                    "start_time": "11:00",
                    "end_time": "11:50",
                    "duration_min": 50,
                    "block_kind": "task",
                    "title": "Старый кэш",
                    "source_type": "day_plan_item",
                    "source_id": "999",
                }
            ],
        )
        await day_plan._save_plan(self.db, self.uid, local_d, ["Новая важная задача"], [])
        self.assertEqual(await repo.list_agent_blocks(self.db, self.uid, local_d), [])

        await self._add_stale_task(self.uid, local_d, "Старый хвост 7 дней", 7)
        stale_cnt = len(await antiparalysis_service.find_stale_tasks(self.db, self.uid, min_age_days=5))
        self.assertGreaterEqual(stale_cnt, 1)
        text, kb = await day_agent.render_agent_hub(self.db, self.user, local_date_override=local_d)
        self.assertIn(f"{stale_cnt} шт.", text)
        self.assertNotIn(" 👈", text)
        flat = [b for row in kb.inline_keyboard for b in row]
        self.assertTrue(
            any(
                b.callback_data == "dplan:stale_triage:0" and b.text == f"🧹 Разобрать хвосты ({stale_cnt})"
                for b in flat
            )
        )

        # Active block indicator goes before time/title and bolds the title (no trailing wrap)
        from utils.time import tzinfo_from_string

        tz_obj = tzinfo_from_string(str(self.user.get("timezone") or "UTC"))
        active_utc = (
            datetime.datetime.combine(datetime.date.fromisoformat(local_d), datetime.time(10, 15), tzinfo=tz_obj)
            .astimezone(datetime.timezone.utc)
            .replace(tzinfo=None)
        )
        text_active, _ = await day_agent.render_agent_hub(self.db, self.user, now_utc=active_utc)
        self.assertNotIn(" 👈", text_active)
        self.assertIn("👉 <code>10:00–10:50</code> 🎯 <b>Новая важная задача</b>", text_active)

    async def test_commute_and_pre_lesson_workout_buffers(self) -> None:
        now = utc_now()
        local_d = local_date_str(now, self.user["timezone"])
        tomorrow_d = (datetime.date.fromisoformat(local_d) + datetime.timedelta(days=1)).isoformat()
        wd = datetime.date.fromisoformat(tomorrow_d).weekday()

        # In-person event 10:00-11:00 -> [09:40, 10:00) reserved for commute
        # Online event 16:00-17:00 -> workout tries to end <= 15:45
        await repo.create_schedule_block(
            self.db,
            self.uid,
            title="Встреча — очно",
            start_time="10:00",
            end_time="11:00",
            weekdays=str(wd),
        )
        await repo.create_schedule_block(
            self.db,
            self.uid,
            title="Демид — информатика ОГЭ, онлайн",
            start_time="16:00",
            end_time="17:00",
            weekdays=str(wd),
        )
        # Task pinned right before in-person block would want early slot -> ensure no overlap with [09:40, 10:00)
        await repo.add_day_plan_item(self.db, self.uid, tomorrow_d, "Позвонить по делу", is_important=True)

        res = await day_agent_service.build_day_schedule(
            self.db,
            self.user,
            local_date=tomorrow_d,
            force_rebuild=True,
            use_llm=False,
        )
        blocks = res["blocks"]

        commute_start = 9 * 60 + 40
        commute_end = 10 * 60
        for b in blocks:
            if b.get("block_kind") == "event":
                continue
            bs = day_agent_service.hhmm_to_minutes(b["start_time"])
            be = day_agent_service.hhmm_to_minutes(b["end_time"])
            overlap = min(be, commute_end) - max(bs, commute_start)
            self.assertLessEqual(overlap, 0, msg=f"Block {b} intruded into commute buffer [09:40, 10:00)")

        workouts = [b for b in blocks if b.get("block_kind") == "workout"]
        self.assertEqual(len(workouts), 1)
        ws = day_agent_service.hhmm_to_minutes(workouts[0]["start_time"])
        we = day_agent_service.hhmm_to_minutes(workouts[0]["end_time"])
        # If placed before 16:00 event, it must finish <= 15:45 leaving a >= 15 min buffer
        if we <= 16 * 60:
            self.assertLessEqual(we, 15 * 60 + 45, msg=f"Workout {workouts[0]} lacks 15-min buffer before 16:00")
        else:
            self.assertGreaterEqual(ws, 17 * 60)


if __name__ == "__main__":
    unittest.main()
