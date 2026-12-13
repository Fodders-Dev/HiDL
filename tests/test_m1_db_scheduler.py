"""Tests for Milestone M1: Core DB, Migrations, Facade Parity & APScheduler Hardening."""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import pathlib
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiosqlite

import main as app_main
from db import repositories as repo
from db.database import connect, ensure_columns, init_db
from db.repos import (
    calendar_repo,
    common as common_repo,
    day_agent_repo,
    day_plan_repo,
    household_repo,
    inbox_repo,
    karma_pulse_repo,
    life_vault_repo,
    mcp_auth_repo,
    nutrition_repo,
    pantry_repo,
    planning_repo,
    recipes_repo,
    routines_repo,
    users_repo,
    wardrobe_repo,
    weights_repo,
    wellness_repo,
)
from scheduler.reminder import ReminderScheduler
from utils.user import ensure_user


class Milestone1DbSchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)

    def test_1_facade_symbol_parity_and_tz_cities(self) -> None:
        mods = [
            common_repo,
            users_repo,
            routines_repo,
            planning_repo,
            karma_pulse_repo,
            day_plan_repo,
            pantry_repo,
            weights_repo,
            wellness_repo,
            inbox_repo,
            recipes_repo,
            calendar_repo,
            nutrition_repo,
            household_repo,
            mcp_auth_repo,
            wardrobe_repo,
            life_vault_repo,
            day_agent_repo,
        ]
        missing = [
            (m.__name__, k)
            for m in mods
            for k, v in vars(m).items()
            if getattr(v, "__module__", None) == m.__name__ and not hasattr(repo, k)
        ]
        self.assertEqual(missing, [])

        # Explicit checks for M1 exports
        self.assertIs(repo.default_city_for_timezone, day_agent_repo.default_city_for_timezone)
        self.assertIs(repo._profile_row_to_dict, day_agent_repo._profile_row_to_dict)
        self.assertIs(repo._block_row_to_dict, day_agent_repo._block_row_to_dict)
        self.assertIs(repo.sync_agent_city_for_timezone, day_agent_repo.sync_agent_city_for_timezone)
        self.assertIs(repo.fast_forward_stale_regular_tasks, routines_repo.fast_forward_stale_regular_tasks)
        self.assertIs(repo.mark_inbox_message_failed, inbox_repo.mark_inbox_message_failed)
        self.assertIs(repo.recover_stuck_inbox_messages, inbox_repo.recover_stuck_inbox_messages)
        self.assertIs(repo.get_dialog_history, karma_pulse_repo.get_dialog_history)
        self.assertIs(repo.save_dialog_history, karma_pulse_repo.save_dialog_history)
        self.assertIs(repo.append_dialog_turns, karma_pulse_repo.append_dialog_turns)

        repo_path = pathlib.Path(__file__).resolve().parents[1] / "db" / "repositories.py"
        self.assertLess(len(repo_path.read_text(encoding="utf-8").splitlines()), 600)

        # Expanded TZ city coverage
        expected_cities = {
            "Europe/Moscow": "Москва",
            "Europe/Volgograd": "Волгоград",
            "Europe/Samara": "Самара",
            "Europe/Saratov": "Саратов",
            "Europe/Ulyanovsk": "Ульяновск",
            "Europe/Astrakhan": "Астрахань",
            "Europe/Kirov": "Киров",
            "Asia/Yekaterinburg": "Екатеринбург",
            "Asia/Omsk": "Омск",
            "Asia/Novosibirsk": "Новосибирск",
            "Asia/Barnaul": "Барнаул",
            "Asia/Tomsk": "Томск",
            "Asia/Novokuznetsk": "Новокузнецк",
            "Asia/Krasnoyarsk": "Красноярск",
            "Asia/Irkutsk": "Иркутск",
            "Asia/Chita": "Чита",
            "Asia/Yakutsk": "Якутск",
            "Asia/Vladivostok": "Владивосток",
            "Asia/Magadan": "Магадан",
            "Asia/Sakhalin": "Южно-Сахалинск",
            "Asia/Kamchatka": "Петропавловск-Камчатский",
            "Asia/Anadyr": "Анадырь",
            "Asia/Almaty": "Алматы",
            "Asia/Qyzylorda": "Кызылорда",
            "Asia/Tashkent": "Ташкент",
            "Asia/Bishkek": "Бишкек",
            "Asia/Baku": "Баку",
            "Asia/Tbilisi": "Тбилиси",
            "Asia/Yerevan": "Ереван",
            "Europe/Minsk": "Минск",
            "Europe/Chisinau": "Кишинёв",
            "Europe/Kyiv": "Киев",
        }
        for tz_name, expected in expected_cities.items():
            self.assertEqual(repo.default_city_for_timezone(tz_name), expected)

    async def test_2_legacy_agent_city_backfill_custom_guard_and_meal_profile_preserved(self) -> None:
        legacy = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(legacy.close)
        legacy.row_factory = aiosqlite.Row
        await legacy.executescript(
            """
            CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER UNIQUE NOT NULL,
                name TEXT NOT NULL,
                timezone TEXT NOT NULL,
                wake_up_time TEXT NOT NULL,
                sleep_time TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE wellness_settings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL UNIQUE,
                meal_profile TEXT DEFAULT 'omnivore',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE agent_profiles (
                user_id INTEGER PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 1,
                proactive_enabled INTEGER NOT NULL DEFAULT 0,
                city TEXT NOT NULL DEFAULT 'Москва',
                hobbies_json TEXT NOT NULL DEFAULT '[]',
                culture_interests_json TEXT NOT NULL DEFAULT '[]',
                pace TEXT NOT NULL DEFAULT 'balanced',
                focus_block_min INTEGER NOT NULL DEFAULT 50,
                rest_block_min INTEGER NOT NULL DEFAULT 20,
                last_morning_brief_date TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE user_profile_memory (
                user_id INTEGER PRIMARY KEY,
                portrait_text TEXT NOT NULL DEFAULT '',
                patterns_json TEXT NOT NULL DEFAULT '[]',
                last_refreshed_at TEXT,
                events_seen_count INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );
            INSERT INTO users (id, telegram_id, name, timezone, wake_up_time, sleep_time, created_at, updated_at)
            VALUES
                (1, 10001, 'Артём', 'Europe/Moscow', '07:00', '23:00', '2026-01-01', '2026-01-01'),
                (7, 10007, 'Наталья', 'Asia/Novosibirsk', '06:30', '23:00', '2026-01-01', '2026-01-01'),
                (8, 10008, 'Игорь', 'Asia/Vladivostok', '08:00', '23:00', '2026-01-01', '2026-01-01');
            INSERT INTO wellness_settings (user_id, meal_profile, created_at, updated_at)
            VALUES (1, 'vegan', '2026-01-01', '2026-01-01');
            INSERT INTO agent_profiles (user_id, city, created_at, updated_at)
            VALUES
                (1, 'Москва', '2026-01-01', '2026-01-01'),
                (7, 'Москва', '2026-01-01', '2026-01-01'),
                (8, 'Санкт-Петербург', '2026-01-01', '2026-01-01');
            """
        )
        await ensure_columns(legacy)

        # User 7 (Asia/Novosibirsk, city='Москва', city_is_custom=0) auto-aligned to Новосибирск
        p7 = await repo.get_or_create_agent_profile(legacy, 7)
        self.assertEqual(p7["city"], "Новосибирск")
        self.assertEqual(p7["city_is_custom"], 0)

        # User 8 with non-Moscow city preserves custom city
        p8 = await repo.get_or_create_agent_profile(legacy, 8)
        self.assertEqual(p8["city"], "Санкт-Петербург")

        # User 1 wellness_settings.meal_profile='vegan' MUST NOT be touched
        w1 = await (await legacy.execute("SELECT meal_profile FROM wellness_settings WHERE user_id = 1")).fetchone()
        self.assertEqual(w1["meal_profile"], "vegan")

        # sync_agent_city_for_timezone updates when city_is_custom=0, skips when custom
        synced = await repo.sync_agent_city_for_timezone(legacy, 7, "Asia/Yekaterinburg")
        self.assertEqual(synced, "Екатеринбург")
        self.assertEqual((await repo.get_or_create_agent_profile(legacy, 7))["city"], "Екатеринбург")

        # Explicit update_agent_profile(..., city='Сочи') sets city_is_custom=1 and protects against sync
        p7_custom = await repo.update_agent_profile(legacy, 7, city="Сочи")
        self.assertEqual(p7_custom["city"], "Сочи")
        self.assertEqual(p7_custom["city_is_custom"], 1)
        skipped_sync = await repo.sync_agent_city_for_timezone(legacy, 7, "Asia/Irkutsk")
        self.assertIsNone(skipped_sync)
        self.assertEqual((await repo.get_or_create_agent_profile(legacy, 7))["city"], "Сочи")

        # Explicit empty reset clears city_is_custom back to timezone default
        await repo.update_user_timezone(legacy, 7, "Asia/Irkutsk")
        p7_reset = await repo.update_agent_profile(legacy, 7, city="")
        self.assertEqual(p7_reset["city"], "Иркутск")
        self.assertEqual(p7_reset["city_is_custom"], 0)

        # user_profile_memory migration added dialog_history_json
        mem_cols = {r["name"] for r in await legacy.execute_fetchall("PRAGMA table_info(user_profile_memory)")}
        self.assertIn("dialog_history_json", mem_cols)

    async def test_3_day_plan_ownership_and_regular_task_zombie_hygiene(self) -> None:
        u1 = dict(await ensure_user(self.db, 51001, "Владелец"))
        u2 = dict(await ensure_user(self.db, 51002, "Сосед"))
        uid1, uid2 = int(u1["id"]), int(u2["id"])

        item_id = await repo.add_day_plan_item(self.db, uid1, "2026-12-13", "Личное дело")
        # Passing wrong user_id must NOT mark item done
        await repo.mark_day_plan_item_done(self.db, item_id, True, user_id=uid2)
        row_after_wrong = await repo.get_day_plan_item(self.db, uid1, item_id)
        self.assertEqual(int(row_after_wrong["done"]), 0)

        # Passing owner user_id marks item done
        await repo.mark_day_plan_item_done(self.db, item_id, True, user_id=uid1)
        row_after_owner = await repo.get_day_plan_item(self.db, uid1, item_id)
        self.assertEqual(int(row_after_owner["done"]), 1)

        # Old (>14d) day_plan_item is NOT rolled into today by sync_overdue_day_plan_items
        await repo.add_day_plan_item(self.db, uid1, "2025-12-10", "Древний хвост")
        await repo.add_day_plan_item(self.db, uid1, "2026-12-10", "Свежий хвост")
        moved = await repo.sync_overdue_day_plan_items(self.db, uid1, "2026-12-13")
        self.assertEqual(moved, 1)
        today_titles = [r["title"] for r in await repo.list_day_plan_items(self.db, uid1, "2026-12-13")]
        self.assertIn("Свежий хвост", today_titles)
        self.assertNotIn("Древний хвост", today_titles)

        # Regular tasks: postpone_regular_task on year-old 2025-12-09 moves relative to today (2026-12-13)
        await repo.ensure_regular_tasks(self.db, uid1, "2025-12-02")
        tasks = await repo.list_regular_tasks(self.db, uid1)
        t0 = tasks[0]
        await self.db.execute(
            "UPDATE regular_tasks SET next_due_date = '2025-12-09' WHERE id = ?",
            (int(t0["id"]),),
        )
        await self.db.commit()

        new_due = await repo.postpone_regular_task(
            self.db, uid1, int(t0["id"]), 1, today_date="2026-12-13"
        )
        self.assertEqual(new_due, "2026-12-14")

        # Future due date postpones from current_due (not today)
        await self.db.execute(
            "UPDATE regular_tasks SET next_due_date = '2026-12-20' WHERE id = ?",
            (int(t0["id"]),),
        )
        await self.db.commit()
        new_due_future = await repo.postpone_regular_task(
            self.db, uid1, int(t0["id"]), 2, today_date="2026-12-13"
        )
        self.assertEqual(new_due_future, "2026-12-22")

        # fast_forward_stale_regular_tasks updates >30d overdue rows without touching recent ones
        stale_t = tasks[1]
        recent_t = tasks[2]
        await self.db.execute(
            "UPDATE regular_tasks SET next_due_date = '2025-12-10' WHERE id = ?",
            (int(stale_t["id"]),),
        )
        await self.db.execute(
            "UPDATE regular_tasks SET next_due_date = '2026-12-10' WHERE id = ?",
            (int(recent_t["id"]),),
        )
        await self.db.commit()
        ff_count = await repo.fast_forward_stale_regular_tasks(
            self.db, uid1, "2026-12-13", max_overdue_days=30
        )
        self.assertGreaterEqual(ff_count, 1)
        refreshed = {int(r["id"]): r for r in await repo.list_regular_tasks(self.db, uid1)}
        self.assertEqual(refreshed[int(stale_t["id"])]["next_due_date"], "2026-12-13")
        self.assertEqual(refreshed[int(recent_t["id"])]["next_due_date"], "2026-12-10")

    async def test_4_inbox_failure_recovery_and_dialog_history_persistence(self) -> None:
        user = dict(await ensure_user(self.db, 51003, "Алиса"))
        uid = int(user["id"])

        # Inbox stuck 'received' & mark_inbox_message_failed
        m_stuck, _ = await repo.create_inbox_message_if_new(
            self.db, user_id=uid, chat_id=51003, telegram_message_id=10, source="text", local_date="2026-12-13", raw_text="алло?"
        )
        m_fresh, _ = await repo.create_inbox_message_if_new(
            self.db, user_id=uid, chat_id=51003, telegram_message_id=11, source="text", local_date="2026-12-13", raw_text="привет"
        )
        m_fail, _ = await repo.create_inbox_message_if_new(
            self.db, user_id=uid, chat_id=51003, telegram_message_id=12, source="text", local_date="2026-12-13", raw_text="сбой"
        )
        now = datetime.datetime(2026, 12, 13, 12, 0, 0)
        await self.db.execute(
            "UPDATE inbox_messages SET created_at = ?, updated_at = ? WHERE id = ?",
            ((now - datetime.timedelta(minutes=5)).isoformat(), (now - datetime.timedelta(minutes=5)).isoformat(), int(m_stuck["id"])),
        )
        await self.db.execute(
            "UPDATE inbox_messages SET created_at = ?, updated_at = ? WHERE id = ?",
            ((now - datetime.timedelta(seconds=30)).isoformat(), (now - datetime.timedelta(seconds=30)).isoformat(), int(m_fresh["id"])),
        )
        await self.db.commit()

        await repo.mark_inbox_message_failed(self.db, int(m_fail["id"]), "llm_timeout", user_id=uid)
        fail_row = await repo.get_inbox_message(self.db, uid, int(m_fail["id"]))
        self.assertEqual(fail_row["status"], "failed")
        self.assertEqual(fail_row["llm_error"], "llm_timeout")

        recovered = await repo.recover_stuck_inbox_messages(self.db, older_than_sec=120, now_utc=now)
        self.assertEqual([int(r["id"]) for r in recovered], [int(m_stuck["id"])])
        self.assertEqual((await repo.get_inbox_message(self.db, uid, int(m_stuck["id"])))["status"], "failed")
        self.assertEqual((await repo.get_inbox_message(self.db, uid, int(m_fresh["id"])))["status"], "received")

        # Dialog history persistence in user_profile_memory + update_profile_memory preserves dialog_history_json
        await repo.append_dialog_turns(
            self.db,
            uid,
            [
                {"role": "user", "text": "Алкоголем можно?", "ts": now - datetime.timedelta(minutes=3)},
                {"role": "assistant", "text": "Что выбираешь?", "ts": now - datetime.timedelta(minutes=2), "meta": {"open_question": True}},
            ],
            max_turns=8,
            max_age_sec=1200,
            now_utc=now,
        )
        await repo.update_profile_memory(
            self.db,
            uid,
            portrait_text="Портрет",
            patterns_json=json.dumps(["steady_executor"]),
            last_refreshed_at=now.isoformat(),
            events_seen_count=3,
        )
        hist = await repo.get_dialog_history(self.db, uid, max_age_sec=1200, now_utc=now)
        self.assertEqual(len(hist), 2)
        self.assertEqual(hist[1]["meta"], {"open_question": True})

        # TTL filter & max_turns trimming
        await repo.append_dialog_turns(
            self.db,
            uid,
            [{"role": "user", "text": f"msg-{i}", "ts": now} for i in range(10)],
            max_turns=4,
            max_age_sec=1200,
            now_utc=now,
        )
        trimmed = await repo.get_dialog_history(self.db, uid)
        self.assertEqual(len(trimmed), 4)
        self.assertEqual([t["text"] for t in trimmed], ["msg-6", "msg-7", "msg-8", "msg-9"])

    async def test_5_scheduler_hardening_heartbeat_thread_and_shutdown(self) -> None:
        sched = ReminderScheduler(SimpleNamespace(send_message=AsyncMock()), self.db)
        self.assertEqual(sched.scheduler._job_defaults.get("misfire_grace_time"), 300)
        self.assertTrue(sched.scheduler._job_defaults.get("coalesce"))
        self.assertEqual(sched.scheduler._job_defaults.get("max_instances"), 1)

        # Guarded runner survives both timeouts and unhandled exceptions
        async def _hang() -> str:
            await asyncio.sleep(5.0)
            return "never"

        async def _boom() -> str:
            raise RuntimeError("boom")

        self.assertIsNone(await sched._run_job_guarded("hang_job", _hang, timeout_sec=0.05))
        self.assertIsNone(await sched._run_job_guarded("boom_job", _boom, timeout_sec=1.0))

        # Heartbeat via asyncio.to_thread on a real temp file DB
        with tempfile.TemporaryDirectory() as tmpdir:
            db_file = os.path.join(tmpdir, "test_hb.db")
            fconn = await connect(db_file)
            try:
                await init_db(fconn)
                fsched = ReminderScheduler(SimpleNamespace(send_message=AsyncMock()), fconn)
                await fsched.write_bot_heartbeat()
                hb_file = os.path.join(tmpdir, "bot_heartbeat.json")
                self.assertTrue(os.path.exists(hb_file))
                data = json.loads(pathlib.Path(hb_file).read_text(encoding="utf-8"))
                self.assertIn("ts", data)
                self.assertIn("iso", data)
            finally:
                await fconn.close()

        # _tick_inbox_recovery works end-to-end
        user = dict(await ensure_user(self.db, 51004, "Боб"))
        m_stuck, _ = await repo.create_inbox_message_if_new(
            self.db, user_id=int(user["id"]), chat_id=51004, telegram_message_id=99, source="text", local_date="2026-12-13", raw_text="?"
        )
        old_ts = (datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(minutes=5)).isoformat()
        await self.db.execute(
            "UPDATE inbox_messages SET created_at = ?, updated_at = ? WHERE id = ?",
            (old_ts, old_ts, int(m_stuck["id"])),
        )
        await self.db.commit()
        rec_count = await sched._tick_inbox_recovery()
        self.assertEqual(rec_count, 1)

        # Async executor shutdown helper leaves no lingering executor threads
        await asyncio.to_thread(lambda: 1 + 1)
        loop = asyncio.get_running_loop()
        ok = await app_main._shutdown_default_executor_async(loop, timeout=2.0)
        self.assertTrue(ok)
        lingering = [
            t.name
            for t in threading.enumerate()
            if t is not threading.main_thread() and not t.daemon and t.is_alive() and "asyncio" in t.name
        ]
        self.assertEqual(lingering, [])

    async def test_6_concurrent_rollover_and_scheduler_regular_tasks_hygiene(self) -> None:
        user = dict(await ensure_user(self.db, 51005, "Вера"))
        uid = int(user["id"])

        # 1. Concurrent rollover_unfinished_day_plan_items does not duplicate items
        await repo.add_day_plan_item(self.db, uid, "2026-12-13", "Закрыть отчёт", is_important=True)
        await repo.add_day_plan_item(self.db, uid, "2026-12-13", "Купить лампу")
        c1, c2 = await asyncio.gather(
            repo.rollover_unfinished_day_plan_items(self.db, uid, "2026-12-13", "2026-12-14"),
            repo.rollover_unfinished_day_plan_items(self.db, uid, "2026-12-13", "2026-12-14"),
        )
        self.assertEqual(c1 + c2, 2)
        next_items = [dict(r) for r in await repo.list_day_plan_items(self.db, uid, "2026-12-14")]
        self.assertEqual(sorted(i["title"] for i in next_items), ["Закрыть отчёт", "Купить лампу"])
        self.assertEqual(await repo.list_day_plan_items(self.db, uid, "2026-12-13"), [])

        # 2. Scheduler hygiene fast-forwards year-old regular_tasks with reset_to_frequency=True
        await repo.ensure_regular_tasks(self.db, uid, "2025-12-02")
        regs = await repo.list_regular_tasks(self.db, uid)
        first_id = int(regs[0]["id"])
        first_freq = int(regs[0]["frequency_days"] or 7)
        await self.db.execute(
            "UPDATE regular_tasks SET next_due_date = '2025-12-09' WHERE id = ?",
            (first_id,),
        )
        await self.db.commit()

        now_utc = datetime.datetime(2026, 12, 13, 10, 0, 0)
        sched = ReminderScheduler(SimpleNamespace(send_message=AsyncMock()), self.db)
        updated = await sched._tick_regular_tasks_hygiene(now_utc=now_utc)
        self.assertGreaterEqual(updated, 1)
        refreshed = {int(r["id"]): r for r in await repo.list_regular_tasks(self.db, uid)}
        self.assertEqual(
            refreshed[first_id]["next_due_date"],
            repo.calc_next_due("2026-12-13", first_freq),
        )
        # Second pass is a 0-update no-op
        self.assertEqual(await sched._tick_regular_tasks_hygiene(now_utc=now_utc), 0)

        # 3. _weekly_home_plan also fast-forwards stale regular tasks before formatting
        await self.db.execute(
            "UPDATE regular_tasks SET next_due_date = '2025-12-09' WHERE id = ?",
            (first_id,),
        )
        await self.db.commit()
        await sched._weekly_home_plan(now_utc=now_utc)
        refreshed2 = {int(r["id"]): r for r in await repo.list_regular_tasks(self.db, uid)}
        self.assertEqual(
            refreshed2[first_id]["next_due_date"],
            repo.calc_next_due("2026-12-13", first_freq),
        )


if __name__ == "__main__":
    unittest.main()
