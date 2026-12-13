"""Tests for Milestone M3: Day Agent biological & schedule intelligence, stale triage amnesty, and situational proactivity."""

from __future__ import annotations

import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import aiosqlite

from db import repositories as repo
from db.database import init_db
from handlers import day_agent, day_plan, stats
from services import (
    advice_service,
    antiparalysis_service,
    day_agent_service,
    weekly_review_service,
)
from utils.time import local_date_str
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


class Milestone3DayAgentProactivityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)

        self.user = dict(await ensure_user(self.db, 33001, "Ника"))
        self.uid = int(self.user["id"])
        await self.db.execute(
            "UPDATE users SET timezone = 'Europe/Moscow', wake_up_time = '08:00', sleep_time = '00:30' WHERE id = ?",
            (self.uid,),
        )
        await self.db.commit()
        self.user = dict(await repo.get_user(self.db, self.uid))

        self.stranger = dict(await ensure_user(self.db, 33002, "Чужой"))
        self.stranger_uid = int(self.stranger["id"])

    async def _add_aged_task(
        self,
        uid: int,
        plan_date: str,
        title: str,
        age_days: int,
        *,
        now_utc: datetime.datetime,
        is_important: bool = False,
    ) -> int:
        created_at = (now_utc - datetime.timedelta(days=age_days)).strftime("%Y-%m-%d %H:%M:%S")
        plan = await repo.get_day_plan(self.db, uid, plan_date)
        pid = int(plan["id"]) if plan else await repo.upsert_day_plan(self.db, uid, plan_date, [])
        cur = await self.db.execute(
            """
            INSERT INTO day_plan_items
            (plan_id, user_id, title, category, is_important, done, synced_to_today, created_at, updated_at)
            VALUES (?, ?, ?, 'misc', ?, 0, 0, ?, ?)
            """,
            (pid, uid, title, 1 if is_important else 0, created_at, created_at),
        )
        await self.db.commit()
        return int(cur.lastrowid)

    async def test_1_post_midnight_bedtime_scheduling_and_culture_pin(self) -> None:
        # 23:15 MSK = 20:15 UTC on 2026-12-13; bedtime is 00:30 (rolls over to 24:30 instead of truncating to 23:00)
        now_night = datetime.datetime(2026, 12, 13, 20, 15, 0)
        local_d = local_date_str(now_night, "Europe/Moscow")
        t_id = await repo.add_day_plan_item(self.db, self.uid, local_d, "Дочитать главу книги", is_important=True)

        plan = await day_agent_service.build_day_schedule(
            self.db,
            self.user,
            local_date=local_d,
            now_utc=now_night,
            force_rebuild=True,
            use_llm=False,
        )
        blocks = plan["blocks"]
        self.assertTrue(blocks)
        # Blocks span 23:15..00:30 instead of truncating to 23:00
        leisure_blk = next((b for b in blocks if b.get("block_kind") == "leisure"), None)
        self.assertIsNotNone(leisure_blk, blocks)
        self.assertEqual(leisure_blk["start_time"], "23:15")
        self.assertEqual(leisure_blk["end_time"], "00:00")

        # Rest block lands right before 00:30 (00:10-00:30), formatted cleanly and ordered LAST
        rest_blk = next((b for b in blocks if b.get("block_kind") == "rest"), None)
        self.assertIsNotNone(rest_blk, blocks)
        self.assertEqual(rest_blk["start_time"], "00:10")
        self.assertEqual(rest_blk["end_time"], "00:30")
        self.assertEqual(blocks[-1]["id"], rest_blk["id"])

        # get_current_and_next_block recognizes 23:15 block now and 00:10 rest as upcoming (not in the past)
        cur_b, nxt_b, _ = day_agent_service.get_current_and_next_block(blocks, "23:20")
        self.assertEqual(cur_b["id"], leisure_blk["id"])
        self.assertIsNotNone(nxt_b)
        self.assertEqual(nxt_b["id"], rest_blk["id"])

        # In anchors mode at 23:15 with sleep_time='00:30', the open task schedules post-23:00 (23:15-00:05)
        await repo.update_agent_profile(self.db, self.uid, schedule_style="anchors")
        anc_night = await day_agent_service.build_day_schedule(
            self.db, self.user, local_date=local_d, now_utc=now_night, force_rebuild=True, use_llm=False
        )
        task_blk = next((b for b in anc_night["blocks"] if b.get("source_id") == str(t_id)), None)
        self.assertIsNotNone(task_blk, anc_night["blocks"])
        self.assertGreaterEqual(day_agent_service.hhmm_to_minutes(task_blk["start_time"]), 23 * 60 + 15)
        await repo.update_agent_profile(self.db, self.uid, schedule_style="timeline")

        # handlers/day_agent culture_pin respects 00:30 bedtime at 22:45 MSK (19:45 UTC)
        pin_now = datetime.datetime(2026, 12, 13, 19, 45, 0)
        await repo.delete_planned_agent_blocks(self.db, self.uid, local_d)
        day_agent._CULTURE_CACHE[self.uid] = [  # noqa: SLF001
            {"title": "Ночной планетарий", "category": "лекции", "duration_min": 90}
        ]
        cb_pin = _FakeCallback(33001, "Ника", "agent:culture_pin:0")
        with (
            patch("handlers.day_agent.utc_now", return_value=pin_now),
            patch("services.day_agent_service.utc_now", return_value=pin_now),
        ):
            await day_agent.agent_culture_pin_cb(cb_pin, self.db)
        blocks_after_pin = await repo.list_agent_blocks(self.db, self.uid, local_d)
        cult_blk = next((b for b in blocks_after_pin if b.get("block_kind") == "culture"), None)
        self.assertIsNotNone(cult_blk, blocks_after_pin)
        self.assertEqual(cult_blk["start_time"], "22:45")
        self.assertEqual(cult_blk["end_time"], "00:15")

    async def test_2_post_event_commute_buffer_and_meal_times_and_anchors(self) -> None:
        # Day schedule with wake 08:00, sleep 23:30, custom meal_times
        await self.db.execute(
            "UPDATE users SET wake_up_time = '08:00', sleep_time = '23:30' WHERE id = ?",
            (self.uid,),
        )
        await self.db.commit()
        user = dict(await repo.get_user(self.db, self.uid))
        await repo.upsert_wellness(self.db, self.uid, meal_times="09:15,14:00,20:15")

        now_morn = datetime.datetime(2026, 12, 14, 5, 0, 0)  # 08:00 MSK
        local_d = local_date_str(now_morn, "Europe/Moscow")
        # In-person event 10:00-11:00 -> [09:40, 10:00) pre AND [11:00, 11:15) post must stay free
        await repo.upsert_single_calendar_event(
            self.db,
            self.uid,
            "google",
            {
                "external_uid": "office_1",
                "event_date": local_d,
                "start_time": "10:00",
                "end_time": "11:00",
                "title": "Встреча в офисе",
            },
        )
        await repo.add_day_plan_item(self.db, self.uid, local_d, "Написать письмо клиенту", is_important=True)

        plan = await day_agent_service.build_day_schedule(
            self.db, user, local_date=local_d, now_utc=now_morn, force_rebuild=True, use_llm=False
        )
        blocks = plan["blocks"]

        # Verify [09:40, 10:00) and [11:00, 11:15) are untouched by non-event blocks
        for b in blocks:
            if b["block_kind"] == "event":
                continue
            bs = day_agent_service.hhmm_to_minutes(b["start_time"])
            be = day_agent_service.hhmm_to_minutes(b["end_time"])
            self.assertLessEqual(min(be, 10 * 60) - max(bs, 9 * 60 + 40), 0, b)
            self.assertLessEqual(min(be, 11 * 60 + 15) - max(bs, 11 * 60), 0, b)

        # Verify meal_times alignment (09:15, 14:00, 20:15)
        meals = {b["title"].split(":")[0].split(" (")[0]: b for b in blocks if b["block_kind"] == "meal"}
        self.assertEqual(meals["Завтрак"]["start_time"], "09:15")
        self.assertEqual(meals["Обед"]["start_time"], "14:00")
        self.assertEqual(meals["Ужин"]["start_time"], "20:15")

        # Calm anchors invariant: default include_meal_anchors=False omits meal/workout/leisure/rest/chore
        await repo.update_agent_profile(self.db, self.uid, schedule_style="anchors")
        anc_default = await day_agent_service.build_day_schedule(
            self.db, user, local_date=local_d, now_utc=now_morn, force_rebuild=True, use_llm=False
        )
        anc_kinds = {b["block_kind"] for b in anc_default["blocks"]}
        for noisy in ("meal", "workout", "leisure", "rest", "chore"):
            self.assertNotIn(noisy, anc_kinds)

        # Opt-in include_meal_anchors=True includes meal anchors aligned to meal_times, still no workout/leisure/rest/chore
        anc_meals = await day_agent_service.build_day_schedule(
            self.db,
            user,
            local_date=local_d,
            now_utc=now_morn,
            force_rebuild=True,
            use_llm=False,
            include_meal_anchors=True,
        )
        anc_meal_kinds = {b["block_kind"] for b in anc_meals["blocks"]}
        self.assertIn("meal", anc_meal_kinds)
        for noisy in ("workout", "leisure", "rest", "chore"):
            self.assertNotIn(noisy, anc_meal_kinds)

    async def test_3_stale_grouping_amnesty_triage_and_ownership(self) -> None:
        now = datetime.datetime(2026, 12, 13, 9, 0, 0)  # 12:00 MSK
        local_d = local_date_str(now, "Europe/Moscow")

        recent_imp_id = await self._add_aged_task(
            self.uid, local_d, "Важный свежий отчёт", 7, now_utc=now, is_important=True
        )
        ancient_1 = await self._add_aged_task(
            self.uid, "2025-12-10", "Годовалый хвост 1", 368, now_utc=now
        )
        ancient_2 = await self._add_aged_task(
            self.uid, "2025-12-12", "Годовалый хвост 2", 366, now_utc=now
        )
        stranger_task_id = await self._add_aged_task(
            self.stranger_uid, local_d, "Чужая задача", 8, now_utc=now
        )

        grouped = await antiparalysis_service.group_stale_tasks(
            self.db, self.uid, min_age_days=5, ancient_after_days=14, now_utc=now
        )
        self.assertEqual(len(grouped["recent"]), 1)
        self.assertEqual(len(grouped["ancient"]), 2)
        self.assertEqual(grouped["recent"][0]["id"], recent_imp_id)

        # Triage UI surfaces both buckets and 1-tap amnesty action
        with patch("handlers.day_plan.utc_now", return_value=now):
            cb_tri = _FakeCallback(33001, "Ника", "dplan:stale_triage:0")
            await day_plan.day_plan_callbacks(cb_tri, _MemFSM(), self.db)
            tri_txt, tri_kw = cb_tri.message.edits[-1]
            self.assertIn("Недавние (5–14 дн.): 1", tri_txt)
            self.assertIn("Давние (&gt;14 дн.): 2", tri_txt)
            tri_cbs = [b.callback_data for r in tri_kw["reply_markup"].inline_keyboard for b in r]
            self.assertIn("dplan:stale_amnesty_triage", tri_cbs)

            # Execute 1-tap amnesty -> ancient tasks move to ideas, recent important task stays untouched!
            cb_amn = _FakeCallback(33001, "Ника", "dplan:stale_amnesty_triage")
            await day_plan.day_plan_callbacks(cb_amn, _MemFSM(), self.db)
            self.assertIsNone(await repo.get_day_plan_item(self.db, self.uid, ancient_1))
            self.assertIsNone(await repo.get_day_plan_item(self.db, self.uid, ancient_2))
            self.assertIsNotNone(await repo.get_day_plan_item(self.db, self.uid, recent_imp_id))
            ideas = await repo.list_journal_entries(self.db, self.uid, entry_type="idea", limit=20)
            idea_texts = {e["user_text"] for e in ideas}
            self.assertIn("Годовалый хвост 1", idea_texts)
            self.assertIn("Годовалый хвост 2", idea_texts)

            # Stranger cannot mutate owner's day_plan_item via done / del / ren / defer
            for cb_data in (
                f"dplan:done:{recent_imp_id}",
                f"dplan:del:{recent_imp_id}",
                f"dplan:ren:{recent_imp_id}",
                f"dplan:defer:{recent_imp_id}",
            ):
                cb_bad = _FakeCallback(33002, "Чужой", cb_data)
                await day_plan.day_plan_callbacks(cb_bad, _MemFSM(), self.db)
                self.assertTrue(cb_bad.answered[-1][1], cb_data)
            still_owner = await repo.get_day_plan_item(self.db, self.uid, recent_imp_id)
            self.assertIsNotNone(still_owner)
            self.assertEqual(int(still_owner["done"]), 0)

            # Owner cannot mutate stranger's task either
            cb_bad2 = _FakeCallback(33001, "Ника", f"dplan:done:{stranger_task_id}")
            await day_plan.day_plan_callbacks(cb_bad2, _MemFSM(), self.db)
            self.assertEqual(int((await repo.get_day_plan_item(self.db, self.stranger_uid, stranger_task_id))["done"]), 0)

    async def test_4_advice_situations_expired_pantry_stale_menu_and_ignored_slot(self) -> None:
        now = datetime.datetime(2026, 12, 13, 9, 0, 0)  # 12:00 MSK
        local_d = local_date_str(now, "Europe/Moscow")

        # 1. Expired pantry buildup (>3 items)
        for idx in range(4):
            await repo.create_pantry_item(
                self.db, self.uid, f"Продукт {idx}", 1, "шт", "2026-12-01", "овощи"
            )
        txt_exp, meta_exp = await advice_service.build_situational_advice_reply(
            self.db, self.user, "дай совет", now_utc=now
        )
        self.assertEqual(meta_exp["card"]["situation"], "expired_pantry")
        self.assertIn("4 поз.", txt_exp)

        # Clear pantry -> test stale meal_plan (latest planned < local_today)
        pantry_rows = await repo.list_pantry_items(self.db, self.uid)
        for pr in pantry_rows:
            await repo.delete_pantry_item(self.db, self.uid, int(pr["id"]))
        await repo.create_pantry_item(self.db, self.uid, "Гречка", 1, "кг", "2027-01-01", "крупы")
        await repo.create_pantry_item(self.db, self.uid, "Нут", 1, "кг", "2027-01-01", "бобовые")
        await repo.upsert_meal_plan_slot(
            self.db, self.uid, "2026-12-06", "dinner", title="Старый ужин", status="planned"
        )
        txt_mp, meta_mp = await advice_service.build_situational_advice_reply(
            self.db, self.user, "дай совет", now_utc=now
        )
        self.assertEqual(meta_mp["card"]["situation"], "stale_meal_plan")
        self.assertIn("Меню", txt_mp)

        # Mark old meal plan cooked -> test repeated ignored/skipped pulse slot (>= 3 in 7d)
        await repo.mark_meal_plan_status(self.db, self.uid, "2026-12-06", "dinner", "cooked")
        for d_s in ("2026-12-10", "2026-12-11", "2026-12-12"):
            chk = await repo.upsert_pulse_checkin(
                self.db, self.uid, d_s, "lunch", "food", f"{d_s}T10:00:00", f"{d_s}T10:00:00"
            )
            await repo.update_pulse_checkin(self.db, int(chk["id"]), status="skipped")
        txt_slot, meta_slot = await advice_service.build_situational_advice_reply(
            self.db, self.user, "дай совет", now_utc=now
        )
        self.assertEqual(meta_slot["card"]["situation"], "ignored_pulse_slot")
        self.assertIn("Обед", txt_slot)

        # Student mode suppresses kitchen-only situations
        stu_snap = {
            "local_date": local_d,
            "local_hour": 12,
            "student_mode": True,
            "mod_kitchen": False,
            "expired_pantry_count": 5,
            "latest_meal_plan_date": "2026-12-01",
            "pantry_items": [],
        }
        stu_sits = advice_service.detect_situations(stu_snap)
        self.assertNotIn("expired_pantry", stu_sits)
        self.assertNotIn("stale_meal_plan", stu_sits)

    async def test_5_weekly_review_keyboard_compat_and_slot_off_cta(self) -> None:
        # Backward compatibility: legacy 3-kwarg call (scheduler/reminder.py:2108)
        kb_legacy = stats._weekly_review_keyboard(  # noqa: SLF001
            has_stale=True,
            mod_kitchen=True,
            student=False,
        )
        legacy_cbs = [b.callback_data for r in kb_legacy.inline_keyboard for b in r]
        self.assertFalse(any(str(c).startswith("pulse:slot_off:") for c in legacy_cbs))

        # With most_ignored_slot -> attaches 1-tap pulse:slot_off:<slot_key> button
        kb_off = stats._weekly_review_keyboard(  # noqa: SLF001
            has_stale=False,
            mod_kitchen=True,
            student=False,
            most_ignored_slot="lunch",
        )
        off_btns = [b for r in kb_off.inline_keyboard for b in r if b.callback_data == "pulse:slot_off:lunch"]
        self.assertEqual(len(off_btns), 1)
        self.assertEqual(off_btns[0].text, "🔕 Отключить «Обед»")

        # Integration via weekly_review_service + /week handler
        sun_utc = datetime.datetime(2026, 12, 13, 16, 30, 0)
        for d_s in ("2026-12-10", "2026-12-11", "2026-12-12"):
            chk = await repo.upsert_pulse_checkin(
                self.db, self.uid, d_s, "dinner", "food", f"{d_s}T17:00:00", f"{d_s}T17:00:00"
            )
            await repo.update_pulse_checkin(self.db, int(chk["id"]), status="ignored")

        rev = await weekly_review_service.build_weekly_review(
            self.db, self.user, now_utc=sun_utc, use_llm=False
        )
        self.assertEqual(rev["most_ignored_slot"], "dinner")
        self.assertEqual(rev["ignored_slot"], "dinner")
        self.assertEqual(rev["most_ignored_count"], 3)

        msg = _FakeMessage(33001, "Ника", text="/week")
        with patch("services.weekly_review_service.utc_now", return_value=sun_utc):
            await stats.cmd_week(msg, self.db)
        sent_txt, sent_kw = msg.answers[-1]
        self.assertIn("Ужин", sent_txt)
        sent_cbs = [b.callback_data for r in sent_kw["reply_markup"].inline_keyboard for b in r]
        self.assertIn("pulse:slot_off:dinner", sent_cbs)

    async def test_6_challenger_midnight_bounds_expired_meal_plan_and_vegan_guard(self) -> None:
        # 1. Archived ('expired') past meal_plan still triggers stale_meal_plan when today has no meal plan
        now = datetime.datetime(2026, 12, 13, 9, 0, 0)  # 12:00 MSK
        await repo.create_pantry_item(self.db, self.uid, "Гречка", 1, "кг", "2027-01-01", "крупы")
        await repo.create_pantry_item(self.db, self.uid, "Нут", 1, "кг", "2027-01-01", "бобовые")
        await repo.upsert_meal_plan_slot(
            self.db, self.uid, "2026-12-06", "dinner", title="Архивный ужин", status="expired"
        )
        _, meta_exp_mp = await advice_service.build_situational_advice_reply(
            self.db, self.user, "дай совет", now_utc=now
        )
        self.assertEqual(meta_exp_mp["card"]["situation"], "stale_meal_plan")

        # 2. Untimed manual block added after sleep_time produces valid forward block (e_m > s_m)
        await self.db.execute("UPDATE users SET sleep_time = '23:00' WHERE id = ?", (self.uid,))
        await self.db.commit()
        user_23 = dict(await repo.get_user(self.db, self.uid))
        late_2320 = datetime.datetime(2026, 12, 13, 20, 20, 0)  # 23:20 MSK
        fsm = _MemFSM()
        msg_add = _FakeMessage(33001, "Ника", text="Спокойное чтение")
        with (
            patch("handlers.day_agent.utc_now", return_value=late_2320),
            patch("services.day_agent_service.utc_now", return_value=late_2320),
        ):
            await day_agent.agent_add_input_msg(msg_add, fsm, self.db)
        blocks_23 = await repo.list_agent_blocks(self.db, self.uid, local_date_str(late_2320, "Europe/Moscow"))
        added_23 = next((b for b in blocks_23 if b["title"] == "Спокойное чтение"), None)
        self.assertIsNotNone(added_23, blocks_23)
        self.assertEqual(added_23["start_time"], "23:20")
        self.assertEqual(added_23["end_time"], "23:50")
        self.assertGreater(int(added_23["duration_min"]), 0)

        # 3. shift_agent_block, shift_blocks_from, add_quick_block_from_text respect post-midnight sleep_time='01:00'
        await self.db.execute("UPDATE users SET sleep_time = '01:00' WHERE id = ?", (self.uid,))
        await self.db.commit()
        user_01 = dict(await repo.get_user(self.db, self.uid))
        d_shift = "2026-12-14"
        q_res = await day_agent_service.add_quick_block_from_text(
            self.db,
            user_01,
            title="Поздний блок",
            start_hhmm="23:45",
            duration_min=45,
            now_utc=datetime.datetime(2026, 12, 14, 15, 0, 0),
        )
        self.assertEqual(q_res["block"]["start_time"], "23:45")
        self.assertEqual(q_res["block"]["end_time"], "00:30")

        shifted_1 = await day_agent_service.shift_agent_block(
            self.db, self.uid, int(q_res["block"]["id"]), delta_min=15
        )
        self.assertEqual(shifted_1["start_time"], "00:00")
        self.assertEqual(shifted_1["end_time"], "00:45")

        shifted_bulk = await day_agent_service.shift_blocks_from(
            self.db,
            user_01,
            delta_minutes=15,
            from_hhmm="23:50",
            now_utc=datetime.datetime(2026, 12, 14, 20, 50, 0),  # 23:50 MSK
        )
        self.assertGreaterEqual(shifted_bulk["shifted_count"], 1)
        blk_bulk = next(b for b in shifted_bulk["blocks"] if int(b["id"]) == int(q_res["block"]["id"]))
        self.assertEqual(blk_bulk["start_time"], "00:15")
        self.assertEqual(blk_bulk["end_time"], "01:00")

        # 4. get_current_and_next_block after midnight returns mins_left=15 (not 1435)
        cur_b, nxt_b, mins_left = day_agent_service.get_current_and_next_block(
            [
                {"id": 1, "start_time": "20:00", "end_time": "20:40", "status": "done", "block_kind": "meal"},
                {"id": 2, "start_time": "00:05", "end_time": "00:25", "status": "planned", "block_kind": "rest"},
                {"id": 3, "start_time": "00:30", "end_time": "01:00", "status": "planned", "block_kind": "task"},
            ],
            "00:10",
        )
        self.assertEqual(cur_b["id"], 2)
        self.assertEqual(nxt_b["id"], 3)
        self.assertEqual(mins_left, 15)

        # 5. replan_from_now=True at 23:55 with sleep_time='00:30' never rewinds into the past
        await self.db.execute("UPDATE users SET sleep_time = '00:30' WHERE id = ?", (self.uid,))
        await self.db.commit()
        user_0030 = dict(await repo.get_user(self.db, self.uid))
        d_rep = "2026-12-15"
        await repo.add_day_plan_item(self.db, self.uid, d_rep, "Быстрое дело", is_important=True)
        rep_plan = await day_agent_service.build_day_schedule(
            self.db,
            user_0030,
            local_date=d_rep,
            now_utc=datetime.datetime(2026, 12, 15, 20, 55, 0),  # 23:55 MSK
            replan_from_now=True,
            use_llm=False,
        )
        for blk in rep_plan["blocks"]:
            rel_s = day_agent_service._to_rel_min(blk["start_time"], 8 * 60, 24 * 60 + 30, 0)  # noqa: SLF001
            self.assertGreaterEqual(rel_s, 23 * 60 + 55, blk)

        # 6. Late event ending after post-midnight sleep_time='01:30' is NOT dropped
        await self.db.execute("UPDATE users SET sleep_time = '01:30' WHERE id = ?", (self.uid,))
        await self.db.commit()
        user_0130 = dict(await repo.get_user(self.db, self.uid))
        d_ev = "2026-12-16"
        await repo.create_schedule_block(self.db, self.uid, "Поздний выезд за полночь", "23:45", "01:45", "0,1,2,3,4,5,6")
        ev_plan = await day_agent_service.build_day_schedule(
            self.db,
            user_0130,
            local_date=d_ev,
            now_utc=datetime.datetime(2026, 12, 16, 6, 0, 0),
            force_rebuild=True,
            use_llm=False,
        )
        self.assertIn("Поздний выезд за полночь", [b["title"] for b in ev_plan["blocks"]])

        # 7. Household vegan meal_profile guard: vegan user does NOT get partner's omnivore dish in /agent
        await repo.upsert_wellness(self.db, self.uid, meal_profile="vegan")
        hid = await repo.get_or_create_household(self.db, self.uid)
        await repo.set_user_household(self.db, self.stranger_uid, hid)
        await repo.upsert_wellness(self.db, self.stranger_uid, meal_profile="omnivore")
        d_veg = "2026-12-17"
        await repo.upsert_meal_plan_slot(
            self.db,
            self.stranger_uid,
            d_veg,
            "breakfast",
            title="Омлет с беконом и сыром",
            recipe_id="omelet",
            status="planned",
        )
        veg_plan = await day_agent_service.build_day_schedule(
            self.db,
            user_0130,
            local_date=d_veg,
            now_utc=datetime.datetime(2026, 12, 17, 5, 0, 0),
            force_rebuild=True,
            use_llm=False,
        )
        meal_titles = [b["title"] for b in veg_plan["blocks"] if b["block_kind"] == "meal"]
        self.assertFalse(any("Омлет" in t or "бекон" in t.lower() for t in meal_titles), meal_titles)
        self.assertEqual((await repo.get_wellness(self.db, self.uid))["meal_profile"], "vegan")


if __name__ == "__main__":
    unittest.main()
