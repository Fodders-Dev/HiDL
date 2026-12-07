"""Sprint 21 tests: Smart Day Agent Producer v2, morning buffer, realistic constraints, and evening task-stealing fix."""

from __future__ import annotations

import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import aiosqlite

from db import repositories as repo
from db.database import init_db
from handlers import day_agent
from llm_client import LLMResult
from services import day_agent_service, inbox_parser, inbox_service
from utils.time import local_date_str
from utils.user import ensure_user


class Sprint21SmartDayAgentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)

        self.owner = dict(await ensure_user(self.db, 992101, "Дима"))
        self.uid = int(self.owner["id"])
        await self.db.execute(
            "UPDATE users SET timezone = 'Europe/Moscow', wake_up_time = '06:30', sleep_time = '23:30' WHERE id = ?",
            (self.uid,),
        )
        await self.db.commit()
        self.owner = dict(await repo.get_user(self.db, self.uid))

        self.student = dict(await ensure_user(self.db, 992102, "Саша"))
        self.student_uid = int(self.student["id"])
        await self.db.execute(
            "UPDATE users SET timezone = 'Europe/Moscow', profile_mode = 'student', wake_up_time = '08:00', sleep_time = '23:00' WHERE id = ?",
            (self.student_uid,),
        )
        await self.db.commit()
        self.student = dict(await repo.get_user(self.db, self.student_uid))

        # 2026-12-07 07:10 MSK = 04:10 UTC (before 07:15 buffer end)
        self.now_morning = datetime.datetime(2026, 12, 7, 3, 25)  # 06:25 MSK
        self.now_evening = datetime.datetime(2026, 12, 7, 18, 0)  # 21:00 MSK
        self.today = local_date_str(self.now_morning, "Europe/Moscow")
        self.tomorrow = (datetime.date.fromisoformat(self.today) + datetime.timedelta(days=1)).isoformat()

    async def test_1_evening_review_does_not_steal_today_tasks_into_tomorrow(self) -> None:
        """Calling build_evening_review previews tomorrow without moving today's day_plan_items."""
        t1 = await repo.add_day_plan_item(self.db, self.uid, self.today, "Прибраться дома", is_important=False)
        t2 = await repo.add_day_plan_item(self.db, self.uid, self.today, "Починить ванну", is_important=False)

        with patch("services.day_agent_service.utc_now", return_value=self.now_evening):
            ev = await day_agent_service.build_evening_review(self.db, self.owner, now_utc=self.now_evening)

        today_rows = list(await repo.list_day_plan_items(self.db, self.uid, self.today))
        tom_rows = list(await repo.list_day_plan_items(self.db, self.uid, self.tomorrow))
        self.assertEqual({int(r["id"]) for r in today_rows}, {t1, t2})
        self.assertEqual(len(tom_rows), 0)
        self.assertTrue(ev["tomorrow_blocks"])

    async def test_2_morning_routine_buffer_and_no_fake_adult_focus_block(self) -> None:
        """06:30-07:15 reserved as morning routine; adults with 0 tasks get no fake focus_prompt block."""
        plan = await day_agent_service.build_day_schedule(
            self.db, self.owner, local_date=self.today, now_utc=self.now_morning, force_rebuild=True, use_llm=False
        )
        blocks = plan["blocks"]
        routine = next((b for b in blocks if b["block_kind"] == "routine"), None)
        self.assertIsNotNone(routine)
        self.assertEqual(routine["start_time"], "06:30")
        self.assertEqual(routine["end_time"], "07:15")

        # No tasks or chores placed before 07:15, no fake focus_prompt for adult
        self.assertFalse(any(b["source_type"] == "focus_prompt" for b in blocks))
        for b in blocks:
            if b["block_kind"] in {"task", "chore", "meal"}:
                self.assertGreaterEqual(day_agent_service._to_min(b["start_time"]), 7 * 60 + 15, b)  # noqa: SLF001

        # Adult hub shows add-task hint
        hub_txt, _ = await day_agent.render_agent_hub(self.db, self.owner, now_utc=self.now_morning)
        self.assertIn("Задач на день пока нет", hub_txt)

        # Student with 0 tasks still keeps student study focus block
        st_plan = await day_agent_service.build_day_schedule(
            self.db, self.student, local_date=self.today, now_utc=self.now_morning, force_rebuild=True, use_llm=False
        )
        self.assertTrue(any(b["block_kind"] == "task" and b["source_type"] == "desk" for b in st_plan["blocks"]))

    async def test_3_fresh_morning_cleaning_prioritized_deduped_and_realistic_windows(self) -> None:
        """Real prod scenario: fresh cleaning task wins over stale backlog, errands >= 10:00, repair = 15m prep, quick = 15m."""
        # Seed old stale backlog items from Nov 30 (7 days ago)
        old_clean_id = await repo.add_day_plan_item(self.db, self.uid, self.today, "Убрать бардак дома")
        repair_id = await repo.add_day_plan_item(self.db, self.uid, self.today, "Починить ванну")
        errand_id = await repo.add_day_plan_item(
            self.db, self.uid, self.today, "Собрать и отправить папе посылку с крафтовым пивом"
        )
        quick_id = await repo.add_day_plan_item(self.db, self.uid, self.today, "Заказать продукты")
        await self.db.execute(
            "UPDATE day_plan_items SET created_at = '2026-11-30T19:00:00' WHERE id IN (?, ?, ?, ?)",
            (old_clean_id, repair_id, errand_id, quick_id),
        )
        await self.db.commit()

        # Fresh task added last night (Dec 6)
        fresh_clean_id = await repo.add_day_plan_item(
            self.db, self.uid, self.today, "Проснуться и прибраться дома"
        )
        await self.db.execute(
            "UPDATE day_plan_items SET created_at = '2026-12-06T20:00:00' WHERE id = ?",
            (fresh_clean_id,),
        )
        await self.db.commit()

        # Re-order / build with pace='intense' (limit 4) so cleaning + errand + repair all schedule
        await repo.update_agent_profile(self.db, self.uid, pace="intense")
        plan = await day_agent_service.build_day_schedule(
            self.db, self.owner, local_date=self.today, now_utc=self.now_morning, force_rebuild=True, use_llm=False
        )
        blocks = plan["blocks"]
        task_blocks = [b for b in blocks if b["block_kind"] == "task"]

        # Fresh cleaning block cleaned & scheduled right after 07:15; stale cleaning deduped; no extra chore
        clean_blk = next((b for b in task_blocks if b["source_id"] == str(fresh_clean_id)), None)
        self.assertIsNotNone(clean_blk, task_blocks)
        self.assertEqual(clean_blk["title"], "Прибраться дома")
        self.assertEqual(clean_blk["start_time"], "07:15")
        self.assertFalse(any(b["source_id"] == str(old_clean_id) for b in task_blocks))
        self.assertFalse(any(b["block_kind"] == "chore" for b in blocks))

        # Errand block starts >= 10:00 and <= 20:00
        errand_blk = next((b for b in task_blocks if b["source_id"] == str(errand_id)), None)
        self.assertIsNotNone(errand_blk, task_blocks)
        self.assertGreaterEqual(day_agent_service._to_min(errand_blk["start_time"]), 10 * 60)  # noqa: SLF001
        self.assertLessEqual(day_agent_service._to_min(errand_blk["end_time"]), 20 * 60)  # noqa: SLF001

        # Repair block becomes 15m prep with concrete context_note
        repair_blk = next((b for b in task_blocks if b["source_id"] == str(repair_id)), None)
        self.assertIsNotNone(repair_blk, task_blocks)
        self.assertIn("осмотр и список покупок", repair_blk["title"])
        self.assertEqual(int(repair_blk["duration_min"]), 15)
        self.assertTrue((repair_blk.get("playbook") or {}).get("context_note"))

        # Playbook inherits context_note
        pb = await day_agent_service.get_or_build_playbook(
            self.db, self.owner, repair_blk, llm_client_instance=SimpleNamespace(is_configured=lambda: False)
        )
        self.assertIn("осмотри поломку", pb["start_step"])

        # Hub surfaces context_note on active block & stale backlog (>5d) hint
        hub_txt, _ = await day_agent.render_agent_hub(
            self.db, self.owner, now_utc=datetime.datetime(2026, 12, 7, 4, 20)  # 07:20 MSK during Прибраться дома
        )
        self.assertIn("💡", hub_txt)
        self.assertIn("старые хвосты", hub_txt)

    async def test_4_quick_task_gets_15m_and_stale_cache_auto_syncs(self) -> None:
        """Quick tasks get 15m duration; adding/auto-detecting tasks rebuilds stale cached schedule."""
        # Build initially with empty day -> legacy cached focus_prompt should auto-sync when present
        await repo.replace_planned_agent_blocks(
            self.db,
            self.uid,
            self.today,
            [
                {
                    "start_time": "06:30",
                    "end_time": "07:15",
                    "duration_min": 45,
                    "block_kind": "task",
                    "title": "Фокус-блок: 1 главное дело дня",
                    "source_type": "focus_prompt",
                    "source_id": "",
                }
            ],
        )
        q_id = await repo.add_day_plan_item(self.db, self.uid, self.today, "Заказать продукты")
        plan = await day_agent_service.build_day_schedule(
            self.db, self.owner, local_date=self.today, now_utc=self.now_morning, force_rebuild=False, use_llm=False
        )
        self.assertTrue(plan["rebuilt"])
        q_blk = next((b for b in plan["blocks"] if b["source_id"] == str(q_id)), None)
        self.assertIsNotNone(q_blk)
        self.assertEqual(int(q_blk["duration_min"]), 15)

    async def test_5_llm_producer_refines_tasks_within_realistic_bounds(self) -> None:
        """LLM task producer suggestions are clamped so errands cannot move before 10:00 or blind-repair 50m."""
        errand_id = await repo.add_day_plan_item(self.db, self.uid, self.today, "Отправить посылку на почту")

        class _FakeLLM:
            def is_configured(self) -> bool:
                return True

            async def complete_json(self, *_args, **_kwargs):
                return LLMResult(
                    ok=True,
                    data={
                        "tasks": [
                            {
                                "id": str(errand_id),
                                "title": "Отправить посылку в отделении почты",
                                "duration_min": 30,
                                "earliest_hhmm": "07:00",  # unrealistically early — must be clamped >= 10:00!
                                "latest_hhmm": "18:00",
                                "context_note": "Возьми паспорт и проверь индекс получателя дома.",
                            }
                        ]
                    },
                    provider="fake",
                    model="fake",
                )

        plan = await day_agent_service.build_day_schedule(
            self.db,
            self.owner,
            local_date=self.today,
            now_utc=self.now_morning,
            force_rebuild=True,
            use_llm=True,
            llm_client_instance=_FakeLLM(),
        )
        blk = next(b for b in plan["blocks"] if b["source_id"] == str(errand_id))
        self.assertGreaterEqual(day_agent_service._to_min(blk["start_time"]), 10 * 60)  # noqa: SLF001
        self.assertEqual(blk["title"], "Отправить посылку в отделении почты")
        self.assertIn("паспорт", blk["playbook"]["context_note"])

    async def test_6_natural_plan_change_cancel_syncs_day_plan_and_agent_blocks(self) -> None:
        """Saying 'планы у меня уже сменились, пиво мы не берем' deletes matching task and removes its agent block."""
        beer_id = await repo.add_day_plan_item(
            self.db, self.uid, self.today, "Собрать и отправить папе посылку с крафтовым пивом"
        )
        await day_agent_service.build_day_schedule(
            self.db, self.owner, local_date=self.today, now_utc=self.now_morning, force_rebuild=True, use_llm=False
        )
        self.assertTrue(
            any(
                b["source_id"] == str(beer_id)
                for b in await repo.list_agent_blocks(self.db, self.uid, self.today)
            )
        )

        # Deterministic parse without LLM
        parsed_items = inbox_parser.parse_inbox_fallback(
            "планы у меня уже сменились, пиво мы не берем", self.now_morning, "Europe/Moscow"
        )
        self.assertTrue(any(it.kind == "task_delete" for it in parsed_items), parsed_items)

        out = await inbox_service.capture_and_process_text(
            self.db,
            self.owner,
            chat_id=992101,
            message_id=9001,
            text="планы у меня уже сменились, пиво мы не берем",
            now_utc=self.now_morning,
        )
        self.assertIn("Удалена задача", out.reply_text)
        self.assertIsNone(await repo.get_day_plan_item(self.db, self.uid, beer_id))
        self.assertFalse(
            any(
                b["source_id"] == str(beer_id)
                for b in await repo.list_agent_blocks(self.db, self.uid, self.today)
            )
        )


if __name__ == "__main__":
    unittest.main()
