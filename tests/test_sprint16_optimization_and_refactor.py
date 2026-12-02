import datetime
import pathlib
import unittest
import warnings
from unittest.mock import AsyncMock, patch

import aiosqlite

import keyboards.common as common_kb
from db import repositories as repo
from db.database import connect, init_db
from db.repos import calendar_repo, life_vault_repo, nutrition_repo, recipes_repo, wardrobe_repo
from handlers import home_tasks, start
from scheduler.reminder import ReminderScheduler
from utils.time import utc_now
from utils.user import ensure_user


EXPECTED_INDEXES = {
    "idx_pantry_user_active",
    "idx_pantry_household_active",
    "idx_shopping_household_bought",
    "idx_shopping_user_scope_bought",
    "idx_inbox_messages_user_id",
    "idx_inbox_messages_chat_msg",
    "idx_inbox_actions_msg",
    "idx_inbox_actions_target",
    "idx_journal_entries_user_type_date",
    "idx_expenses_user_created",
    "idx_expenses_household_created",
    "idx_custom_reminders_active_user",
    "idx_user_tasks_user_date",
    "idx_regular_tasks_user_due",
    "idx_meds_active_user",
    "idx_med_logs_user_date",
    "idx_focus_sessions_end",
    "idx_focus_sessions_user_created",
    "idx_points_log_user_date",
    "idx_day_plans_user_date",
    "idx_day_plan_items_plan",
    "idx_day_plan_items_user_done",
    "idx_pulse_checkins_user_date_slot",
    "idx_meal_logs_user_date",
}


class Sprint16OptimizationAndRefactorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)
        self.user = dict(await ensure_user(self.db, 96001, "Optimizer"))

    async def test_sqlite_pragmas_and_24_hot_indexes(self) -> None:
        mem = await connect(":memory:")
        try:
            fk = (await (await mem.execute("PRAGMA foreign_keys;")).fetchone())[0]
            ts = (await (await mem.execute("PRAGMA temp_store;")).fetchone())[0]
            cs = (await (await mem.execute("PRAGMA cache_size;")).fetchone())[0]
            self.assertEqual(fk, 1)
            self.assertEqual(ts, 2)
            self.assertEqual(cs, -16000)
        finally:
            await mem.close()

        cur = await self.db.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
        present = {row[0] for row in await cur.fetchall()}
        self.assertTrue(EXPECTED_INDEXES.issubset(present), f"Missing: {EXPECTED_INDEXES - present}")

    async def test_modular_db_repos_reexport_and_crud(self) -> None:
        self.assertIs(repo.create_wardrobe_item, wardrobe_repo.create_wardrobe_item)
        self.assertIs(repo.create_life_vault_item, life_vault_repo.create_life_vault_item)
        self.assertIs(repo.upsert_user_recipe, recipes_repo.upsert_user_recipe)
        self.assertIs(repo.upsert_single_calendar_event, calendar_repo.upsert_single_calendar_event)
        self.assertIs(repo.add_meal_log, nutrition_repo.add_meal_log)

        uid = int(self.user["id"])
        w = await repo.create_wardrobe_item(self.db, uid, title="Кеды", category="shoes")
        self.assertEqual(w["title"], "Кеды")
        v = await repo.create_life_vault_item(self.db, uid, kind="place", title="Ключи", subject="Полка")
        self.assertEqual(v["title"], "Ключи")

    async def test_delete_first_retirements_and_preserved_commands(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        self.assertFalse((root / "handlers" / "talk.py").exists())
        self.assertFalse((root / "handlers" / "zones.py").exists())
        self.assertFalse((root / "handlers" / "pantry.py").exists())
        self.assertFalse(hasattr(common_kb, "settings_menu_keyboard"))

        msg_talk = AsyncMock()
        await start.talk_placeholder(msg_talk)
        msg_talk.answer.assert_awaited_once()

        msg_zones = AsyncMock()
        await home_tasks.zones(msg_zones)
        msg_zones.answer.assert_awaited_once()
        self.assertIn("Зона недели", msg_zones.answer.call_args.args[0])

    def test_utc_now_clean_and_zero_prod_utcnow_calls(self) -> None:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", DeprecationWarning)
            now = utc_now()
        self.assertIsNone(now.tzinfo)
        self.assertIsInstance(now, datetime.datetime)
        self.assertEqual([w for w in caught if issubclass(w.category, DeprecationWarning)], [])

        root = pathlib.Path(__file__).resolve().parents[1]
        prod_dirs = {"db", "services", "handlers", "scheduler", "utils", "mcp_server", "hidl", "middlewares"}
        leftovers = [
            str(p.relative_to(root))
            for p in root.rglob("*.py")
            if ".venv" not in p.parts
            and "__pycache__" not in p.parts
            and (p.parts[len(root.parts)] in prod_dirs or p.name in ("main.py", "llm_client.py", "config.py"))
            and "utcnow()" in p.read_text(encoding="utf-8")
        ]
        self.assertEqual(leftovers, [])

    async def test_scheduler_fast_exits_skip_user_scan_when_empty(self) -> None:
        sched = ReminderScheduler(AsyncMock(), self.db)
        with (
            patch.object(repo, "list_users", side_effect=AssertionError("Should not scan users when no active meds")),
            patch.object(repo, "list_due_snoozed_household_requests", side_effect=AssertionError("Should not scan snoozes")),
        ):
            await sched._tick_meds()
            sent = await sched._tick_household_snoozes()
            self.assertEqual(sent, 0)


if __name__ == "__main__":
    unittest.main()
