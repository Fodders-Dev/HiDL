"""Regression tests from Challenger Probes (Shard 2: Day Agent, Pulse/Karma & DB Concurrency)."""

from __future__ import annotations

import asyncio
import datetime
import unittest

import aiosqlite

from db import repositories as repo
from db.database import init_db
from services import day_agent_service
from utils.user import ensure_user


class ChallengerShard2RegressionsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)

        self.user = dict(await ensure_user(self.db, 55001, "Челленджер"))
        self.uid = int(self.user["id"])
        await self.db.execute(
            "UPDATE users SET timezone = 'Europe/Moscow', wake_up_time = '08:00', sleep_time = '00:30' WHERE id = ?",
            (self.uid,),
        )
        await self.db.commit()
        self.user = dict(await repo.get_user(self.db, self.uid))

    async def test_1_concurrent_rollover_does_not_duplicate_day_plan_items(self) -> None:
        await repo.add_day_plan_item(self.db, self.uid, "2026-12-13", "Закрыть отчёт", is_important=True)
        await repo.add_day_plan_item(self.db, self.uid, "2026-12-13", "Позвонить врачу")

        await asyncio.gather(
            repo.rollover_unfinished_day_plan_items(self.db, self.uid, "2026-12-13", "2026-12-14"),
            repo.rollover_unfinished_day_plan_items(self.db, self.uid, "2026-12-13", "2026-12-14"),
        )
        items_next = [dict(r) for r in await repo.list_day_plan_items(self.db, self.uid, "2026-12-14")]
        titles = [str(item["title"]) for item in items_next]
        self.assertEqual(len(titles), 2, f"Concurrent rollover duplicated items: {titles}")
        self.assertEqual(set(titles), {"Закрыть отчёт", "Позвонить врачу"})

    async def test_2_get_current_and_next_block_after_midnight(self) -> None:
        blocks = [
            {"id": 1, "start_time": "20:00", "end_time": "20:40", "status": "done", "block_kind": "meal"},
            {"id": 2, "start_time": "00:05", "end_time": "00:25", "status": "planned", "block_kind": "rest"},
            {"id": 3, "start_time": "00:30", "end_time": "01:00", "status": "planned", "block_kind": "task"},
        ]
        cur_b, nxt_b, mins_left = day_agent_service.get_current_and_next_block(blocks, "00:10")
        self.assertIsNotNone(cur_b)
        self.assertEqual(cur_b["id"], 2)
        self.assertIsNotNone(nxt_b)
        self.assertEqual(nxt_b["id"], 3)
        self.assertEqual(mins_left, 15)

    async def test_3_replan_from_now_near_midnight_sleep_does_not_schedule_in_past(self) -> None:
        await repo.add_day_plan_item(self.db, self.uid, "2026-12-13", "Короткое дело", is_important=True)
        # 23:55 MSK = 20:55 UTC, while sleep_time is 00:30 (35 min remaining)
        now_2355 = datetime.datetime(2026, 12, 13, 20, 55, 0)
        res = await day_agent_service.build_day_schedule(
            self.db,
            self.user,
            local_date="2026-12-13",
            now_utc=now_2355,
            replan_from_now=True,
            use_llm=False,
        )
        for blk in res["blocks"]:
            rel_start = day_agent_service._to_rel_min(blk["start_time"], 8 * 60, 24 * 60 + 30, 0)
            self.assertGreaterEqual(
                rel_start,
                23 * 60 + 55,
                f"replan_from_now at 23:55 scheduled block in the past: {blk['start_time']}-{blk['end_time']} ({blk['title']})",
            )

    async def test_4_late_event_ending_after_post_midnight_sleep_is_not_dropped(self) -> None:
        await self.db.execute("UPDATE users SET sleep_time = '01:30' WHERE id = ?", (self.uid,))
        await self.db.commit()
        user = dict(await repo.get_user(self.db, self.uid))
        await repo.create_schedule_block(self.db, self.uid, "Поздний выезд за полночь", "23:45", "01:45", "0,1,2,3,4,5,6")

        now_morning = datetime.datetime(2026, 12, 13, 6, 0, 0)
        res = await day_agent_service.build_day_schedule(
            self.db,
            user,
            local_date="2026-12-13",
            now_utc=now_morning,
            force_rebuild=True,
            use_llm=False,
        )
        titles = [str(b["title"]) for b in res["blocks"]]
        self.assertIn("Поздний выезд за полночь", titles)


if __name__ == "__main__":
    unittest.main()
