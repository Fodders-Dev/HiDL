import datetime
import pathlib
import re
import unittest

import aiosqlite

from db import repositories as repo
from db.database import ensure_columns, init_db, seed_routines
from db.repos import (
    common as repo_common,
    karma_pulse_repo,
    planning_repo,
    routines_repo,
    users_repo,
    wellness_repo,
)
from tests.test_sprint16_optimization_and_refactor import EXPECTED_INDEXES
from utils.user import ensure_user


async def _trace_sql(conn: aiosqlite.Connection, fn):
    queries: list[str] = []
    writes: list[str] = []

    def tracer(sql: str) -> None:
        s = sql.strip()
        up = s.upper()
        if up.startswith(("PRAGMA", "BEGIN", "--")):
            return
        queries.append(s)
        if up.startswith(("INSERT", "UPDATE", "DELETE", "COMMIT", "REPLACE", "ALTER", "CREATE")):
            writes.append(s)

    await conn.set_trace_callback(tracer)
    try:
        res = await fn()
    finally:
        await conn.set_trace_callback(None)
    return res, queries, writes


class RefactorM1DbReposTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)
        self.user = dict(await ensure_user(self.db, 99101, "Маша"))
        self.partner = dict(await ensure_user(self.db, 99102, "Петя"))

    def test_facade_line_limit_parity_and_no_missing_repo_refs(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        repo_lines = (root / "db" / "repositories.py").read_text(encoding="utf-8").splitlines()
        self.assertLess(len(repo_lines), 600)

        # Identity checks across newly split domain repos
        self.assertIs(repo.get_user, users_repo.get_user)
        self.assertIs(repo.list_users_by_ids, users_repo.list_users_by_ids)
        self.assertIs(repo.update_supply_status, users_repo.update_supply_status)
        self.assertIs(repo.ensure_user_tasks_for_date, routines_repo.ensure_user_tasks_for_date)
        self.assertIs(repo.list_regular_tasks, routines_repo.list_regular_tasks)
        self.assertIs(repo.calc_next_due, routines_repo.calc_next_due)
        self.assertIs(repo.complete_shopping_trip, planning_repo.complete_shopping_trip)
        self.assertIs(
            repo.list_active_custom_reminders_with_users,
            planning_repo.list_active_custom_reminders_with_users,
        )
        self.assertIs(repo.points_summary, planning_repo.points_summary)
        self.assertIs(repo.upsert_pulse_checkin, karma_pulse_repo.upsert_pulse_checkin)
        self.assertIs(repo.sync_overdue_day_plan_items, karma_pulse_repo.sync_overdue_day_plan_items)
        self.assertIs(repo.list_pulse_checkins_range, karma_pulse_repo.list_pulse_checkins_range)
        self.assertIs(repo._normalize_task_tokens, repo_common._normalize_task_tokens)
        self.assertIs(repo.list_wellness_users, wellness_repo.list_wellness_users)
        self.assertIs(repo.list_wellness_map, wellness_repo.list_wellness_map)
        self.assertIs(repo.list_category_expense_sums_map, wellness_repo.list_category_expense_sums_map)

        # Static repo.<name> audit across codebase
        missing = []
        for folder in ("db", "services", "handlers", "scheduler", "utils", "mcp_server", "hidl", "tests"):
            for p in (root / folder).rglob("*.py"):
                txt = p.read_text(encoding="utf-8")
                for m in re.finditer(r"\brepo\.([A-Za-z_][A-Za-z0-9_]*)", txt):
                    if not hasattr(repo, m.group(1)):
                        missing.append((str(p.relative_to(root)), m.group(1)))
        self.assertEqual(missing, [])

        # Zero utcnow() in prod code
        prod_dirs = {"db", "services", "handlers", "scheduler", "utils", "mcp_server", "hidl", "middlewares"}
        bad = [
            str(p.relative_to(root))
            for p in root.rglob("*.py")
            if ".venv" not in p.parts
            and "__pycache__" not in p.parts
            and (p.parts[len(root.parts)] in prod_dirs or p.name in ("main.py", "llm_client.py", "config.py"))
            and "utcnow()" in p.read_text(encoding="utf-8")
        ]
        self.assertEqual(bad, [])

    async def test_init_db_indexes_idempotency_and_legacy_migration(self) -> None:
        # Repeat init_db + ensure_columns idempotency
        await init_db(self.db)
        await ensure_columns(self.db)

        cur = await self.db.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
        present = {row[0] for row in await cur.fetchall()}
        expected_new = {
            "idx_user_routines_user",
            "idx_routine_steps_user_type_active",
            "idx_custom_reminders_active_sent",
            "idx_household_requests_status_snooze",
        }
        self.assertTrue(EXPECTED_INDEXES.issubset(present))
        self.assertTrue(expected_new.issubset(present))
        self.assertGreaterEqual(len(present), 28)

        # Direct ensure_columns on partial DB without some tables must not crash
        partial = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(partial.close)
        partial.row_factory = aiosqlite.Row
        await partial.execute(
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
            )
            """
        )
        await ensure_columns(partial)
        cols = {r["name"] for r in await partial.execute_fetchall("PRAGMA table_info(users)")}
        self.assertIn("gender", cols)
        self.assertIn("coach_mode", cols)

        # Legacy DB migration before indexes: missing external_key, household_id, card_chat_id, personal shopping guard
        legacy = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(legacy.close)
        legacy.row_factory = aiosqlite.Row
        await legacy.executescript(
            """
            CREATE TABLE households (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT,
                invite_code TEXT UNIQUE,
                created_at TEXT NOT NULL
            );
            CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER UNIQUE NOT NULL,
                name TEXT NOT NULL,
                timezone TEXT NOT NULL,
                wake_up_time TEXT NOT NULL,
                sleep_time TEXT NOT NULL,
                household_id INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE day_plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                plan_date TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE day_plan_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                plan_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                category TEXT NOT NULL,
                is_important INTEGER DEFAULT 0,
                done INTEGER DEFAULT 0,
                synced_to_today INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE schedule_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                event_date TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                title TEXT NOT NULL,
                category TEXT DEFAULT 'misc',
                source TEXT DEFAULT 'manual',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE shopping_list (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                household_id INTEGER,
                scope TEXT DEFAULT 'household',
                item_name TEXT NOT NULL,
                quantity REAL DEFAULT 1,
                unit TEXT DEFAULT 'шт',
                category TEXT DEFAULT 'misc',
                is_bought INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO households (id, name, invite_code, created_at) VALUES (10, 'Дом', 'H-TEST', '2026-01-01');
            INSERT INTO users (id, telegram_id, name, timezone, wake_up_time, sleep_time, household_id, created_at, updated_at)
                VALUES (1, 111, 'A', 'UTC', '08:00', '23:00', 10, '2026-01-01', '2026-01-01');
            INSERT INTO shopping_list (user_id, household_id, scope, item_name, created_at, updated_at)
                VALUES (1, NULL, 'personal', 'Личное', '2026-01-01', '2026-01-01');
            INSERT INTO shopping_list (user_id, household_id, scope, item_name, created_at, updated_at)
                VALUES (1, NULL, 'household', 'Общее', '2026-01-01', '2026-01-01');
            """
        )
        await init_db(legacy)
        shop_rows = {
            r["item_name"]: r["household_id"]
            for r in await legacy.execute_fetchall("SELECT item_name, household_id FROM shopping_list")
        }
        self.assertIsNone(shop_rows["Личное"])
        self.assertEqual(shop_rows["Общее"], 10)
        legacy_idx = {r[0] for r in await legacy.execute_fetchall("SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertIn("idx_day_plan_items_external", legacy_idx)
        self.assertIn("idx_schedule_events_external", legacy_idx)

        # Legacy routine item rewrite in seed_routines
        await self.db.execute(
            "UPDATE routine_items SET title = 'Выпить воды' WHERE title = 'Стакан воды (можно прямо у кровати)'"
        )
        await self.db.commit()
        await seed_routines(self.db)
        rewritten = await self.db.execute_fetchall(
            "SELECT 1 FROM routine_items WHERE title = 'Выпить воды'"
        )
        self.assertEqual(len(rewritten), 0)

    async def test_ensure_user_tasks_for_date_and_list_regular_tasks_batching(self) -> None:
        uid = int(self.user["id"])
        await repo.ensure_user_routines(self.db, uid)
        _, q1, w1 = await _trace_sql(self.db, lambda: repo.ensure_user_tasks_for_date(self.db, uid, "2026-12-06"))
        self.assertGreater(len(w1), 0)
        tasks = await repo.get_tasks_for_day(self.db, uid, "2026-12-06")
        self.assertEqual(len(tasks), 3)

        # Second call does zero writes
        _, _, w2 = await _trace_sql(self.db, lambda: repo.ensure_user_tasks_for_date(self.db, uid, "2026-12-06"))
        self.assertEqual(w2, [])

        # list_regular_tasks: zero writes when household_id is already populated
        await repo.ensure_regular_tasks(self.db, uid, "2026-12-06")
        tasks_list, _, w_reg = await _trace_sql(
            self.db, lambda: repo.list_regular_tasks(self.db, uid, due_only=False)
        )
        self.assertGreater(len(tasks_list), 0)
        self.assertEqual(w_reg, [])

        # Backfill triggers if a row has household_id IS NULL
        await self.db.execute("UPDATE regular_tasks SET household_id = NULL WHERE user_id = ?", (uid,))
        await self.db.commit()
        tasks_list2, _, w_reg2 = await _trace_sql(
            self.db, lambda: repo.list_regular_tasks(self.db, uid, due_only=False)
        )
        self.assertTrue(any("UPDATE regular_tasks" in s for s in w_reg2))
        self.assertTrue(all(t["household_id"] is not None for t in tasks_list2))

    async def test_sync_overdue_day_plan_items_dedupe_empty_and_chunked(self) -> None:
        uid = int(self.user["id"])
        await repo.add_day_plan_item(self.db, uid, "2026-12-03", "Позвонить врачу")
        await repo.add_day_plan_item(self.db, uid, "2026-12-04", "Позвонить врачу")
        await repo.add_day_plan_item(self.db, uid, "2026-12-04", "Купить лампочку")
        await repo.add_day_plan_item(self.db, uid, "2026-12-06", "Купить лампочку")

        moved = await repo.sync_overdue_day_plan_items(self.db, uid, "2026-12-06", lookback_days=7)
        self.assertEqual(moved, 1)
        items = await repo.list_day_plan_items(self.db, uid, "2026-12-06")
        titles = [r["title"] for r in items]
        self.assertEqual(sorted(titles), ["Купить лампочку", "Позвонить врачу"])

        # Second call when nothing left to move -> 0 writes
        moved2, _, w2 = await _trace_sql(
            self.db, lambda: repo.sync_overdue_day_plan_items(self.db, uid, "2026-12-06", lookback_days=7)
        )
        self.assertEqual(moved2, 0)
        self.assertEqual(w2, [])

        # Chunking test with > 500 items
        for idx in range(520):
            await repo.add_day_plan_item(self.db, uid, "2026-12-05", f"BatchTask-{idx}")
        moved_bulk = await repo.sync_overdue_day_plan_items(self.db, uid, "2026-12-06", lookback_days=7)
        self.assertEqual(moved_bulk, 520)

    async def test_upsert_pulse_checkin_zero_writes_on_existing(self) -> None:
        uid = int(self.user["id"])
        first, _, w1 = await _trace_sql(
            self.db,
            lambda: repo.upsert_pulse_checkin(
                self.db, uid, "2026-12-06", "wake", "sleep", "2026-12-06T08:00:00", "2026-12-06T08:00:00"
            ),
        )
        self.assertEqual(first["slot_key"], "wake")
        self.assertGreater(len(w1), 0)

        second, _, w2 = await _trace_sql(
            self.db,
            lambda: repo.upsert_pulse_checkin(
                self.db, uid, "2026-12-06", "wake", "sleep", "2026-12-06T08:00:00", "2026-12-06T08:00:00"
            ),
        )
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(w2, [])

    async def test_complete_shopping_trip_merges_units_synonyms_and_supplies(self) -> None:
        uid = int(self.user["id"])
        await repo.ensure_supplies(self.db, uid)
        supplies = await repo.list_supplies(self.db, uid)
        sponge = next(s for s in supplies if "Губки" in s["name"])
        await repo.update_supply_status(self.db, uid, int(sponge["id"]), "empty", actor_name="Петя")

        # Existing pantry items: 1 kg potatoes, 500 ml milk
        await repo.create_pantry_item(self.db, uid, "Картофель", 1.0, "kg", None, "овощи")
        await repo.create_pantry_item(self.db, uid, "Молоко", 500.0, "ml", None, "молочка")

        # Bought items: 500 g картошка (synonym + unit conversion), 1 l молоко,
        # TWO synonymous items bought together ("Морковь" 300 g + "Морковка" 0.7 kg),
        # plus supply restock and a personal item that must NOT be moved on scope="household"
        s1 = await repo.create_shopping_item(self.db, uid, "Картошка", 500.0, "г", "овощи", scope="household")
        s2 = await repo.create_shopping_item(self.db, uid, "Молоко", 1.0, "л", "молочка", scope="household")
        s3 = await repo.create_shopping_item(self.db, uid, "Морковь", 300.0, "г", "овощи", scope="household")
        s4 = await repo.create_shopping_item(self.db, uid, "Морковка", 0.7, "кг", "овощи", scope="household")
        s5 = await repo.create_shopping_item(self.db, uid, "Губки/тряпки", 1.0, "шт", "бытовое", scope="household")
        sp = await repo.create_shopping_item(self.db, uid, "Личная вещь", 1.0, "шт", "misc", scope="personal")
        for sid in (s1, s2, s3, s4, s5, sp):
            await repo.mark_shopping_bought(self.db, uid, sid, True, scope="personal" if sid == sp else "household")

        moved = await repo.complete_shopping_trip(self.db, uid, scope="household")
        self.assertEqual(moved, 5)

        pantry = {r["name"]: dict(r) for r in await repo.list_pantry_items(self.db, uid)}
        self.assertAlmostEqual(pantry["Картофель"]["amount"], 1.5, places=2)
        self.assertEqual(pantry["Картофель"]["unit"], "kg")
        self.assertAlmostEqual(pantry["Молоко"]["amount"], 1500.0, places=2)
        self.assertEqual(pantry["Молоко"]["unit"], "ml")
        carrot_rows = [v for k, v in pantry.items() if "морков" in k.lower()]
        self.assertEqual(len(carrot_rows), 1)
        self.assertAlmostEqual(carrot_rows[0]["amount"], 1000.0, places=2)

        sponge_after = await repo.get_supply_by_id(self.db, uid, int(sponge["id"]))
        self.assertEqual(sponge_after["status"], "full")
        self.assertEqual(sponge_after["updated_by_user_id"], uid)
        self.assertEqual(sponge_after["updated_by_name"], "Маша")

        self.assertEqual(await repo.list_shopping_items(self.db, uid, scope="household"), [])
        self.assertEqual(len(await repo.list_shopping_items(self.db, uid, scope="personal")), 1)

    async def test_new_batch_methods_and_personal_expense_isolation(self) -> None:
        uid1 = int(self.user["id"])
        uid2 = int(self.partner["id"])
        hid = await repo.get_or_create_household(self.db, uid1)
        await repo.set_user_household(self.db, uid2, hid)

        # 1. list_active_custom_reminders_with_users
        r_active = await repo.create_custom_reminder(self.db, uid1, "Вода", "10:00")
        r_arch = await repo.create_custom_reminder(self.db, uid2, "Архив", "11:00")
        await repo.archive_custom_reminder(self.db, uid2, r_arch)
        joined_rems = await repo.list_active_custom_reminders_with_users(self.db)
        self.assertEqual(len(joined_rems), 1)
        self.assertEqual(joined_rems[0]["reminder"]["id"], r_active)
        self.assertEqual(joined_rems[0]["user"]["id"], uid1)
        self.assertEqual(joined_rems[0]["reminder"]["title"], "Вода")

        # 2. list_wellness_users & list_wellness_map
        await repo.upsert_wellness(self.db, uid1, water_enabled=1, affirm_enabled=0)
        await repo.upsert_wellness(self.db, uid2, water_enabled=0, meal_enabled=0, affirm_enabled=1)
        w_wm = await repo.list_wellness_users(self.db, require_water_or_meal=True)
        self.assertEqual([row["user"]["id"] for row in w_wm], [uid1])
        self.assertEqual(w_wm[0]["wellness"]["user_id"], uid1)
        w_af = await repo.list_wellness_users(self.db, require_affirm=True)
        self.assertEqual([row["user"]["id"] for row in w_af], [uid2])

        w_map = await repo.list_wellness_map(self.db, [uid1, uid2, 999999])
        self.assertEqual(set(w_map.keys()), {uid1, uid2})
        self.assertEqual(await repo.list_wellness_map(self.db, []), {})

        # 3. list_users_by_ids
        u_map = await repo.list_users_by_ids(self.db, [uid1, uid2, uid1, 999999])
        self.assertEqual(set(u_map.keys()), {uid1, uid2})
        self.assertEqual(u_map[uid1]["name"], "Маша")
        self.assertEqual(await repo.list_users_by_ids(self.db, []), {})

        # 4. list_pulse_checkins_range
        await repo.upsert_pulse_checkin(self.db, uid1, "2026-12-04", "wake", "sleep", "2026-12-04T08:00:00", "2026-12-04T08:00:00")
        await repo.upsert_pulse_checkin(self.db, uid1, "2026-12-05", "wake", "sleep", "2026-12-05T08:00:00", "2026-12-05T08:00:00")
        await repo.upsert_pulse_checkin(self.db, uid1, "2026-12-07", "wake", "sleep", "2026-12-07T08:00:00", "2026-12-07T08:00:00")
        ranged = await repo.list_pulse_checkins_range(self.db, uid1, "2026-12-05", "2026-12-06")
        self.assertEqual([c["local_date"] for c in ranged], ["2026-12-05"])

        # 5. points_summary equivalence (Sunday 2026-12-06, week starts Mon 2026-11-30)
        await repo.add_points(self.db, uid1, 5, local_date="2026-12-04")
        await repo.add_points(self.db, uid1, 7, local_date="2026-12-05")
        await repo.add_points(self.db, uid1, 3, local_date="2026-12-06")
        await repo.add_points(self.db, uid1, 10, local_date="2026-11-29")  # prior week, broken streak on 12-01..12-03
        summary = await repo.points_summary(self.db, uid1, "2026-12-06")
        self.assertEqual(
            summary,
            {
                "today": await repo.points_today(self.db, uid1, "2026-12-06"),
                "week": await repo.points_week(self.db, uid1, "2026-12-06"),
                "streak": await repo.points_streak(self.db, uid1, today="2026-12-06"),
            },
        )
        self.assertEqual(summary, {"today": 3, "week": 15, "streak": 3})

        # 6. list_category_expense_sums_map strictly personal
        await repo.add_expense(self.db, uid1, 120.0, "Еда", scope="personal")
        await repo.add_expense(self.db, uid1, 80.0, "еда", scope="household")
        await repo.add_expense(self.db, uid2, 999.0, "Еда", scope="household")
        # Old expense outside 30-day window
        await self.db.execute(
            "INSERT INTO expenses (user_id, household_id, scope, amount, category, note, created_at) VALUES (?, ?, 'personal', 500.0, 'Еда', '', '2020-01-01T00:00:00')",
            (uid1, hid),
        )
        await self.db.commit()
        exp_map = await repo.list_category_expense_sums_map(self.db, uid1, days=30)
        self.assertAlmostEqual(exp_map.get("еда", 0.0), 200.0, places=2)

    async def test_list_shopping_items_zero_writes_when_migrated_and_backfills_legacy_only(self) -> None:
        uid = int(self.user["id"])
        hid = await repo.get_or_create_household(self.db, uid)
        await repo.create_shopping_item(self.db, uid, "Хлеб", 1.0, "шт", "выпечка", scope="household")
        await repo.create_shopping_item(self.db, uid, "Личная книга", 1.0, "шт", "misc", scope="personal")

        # Already migrated household list + personal item -> 1 shopping_list SELECT, 0 writes/commits on read
        items, queries, writes = await _trace_sql(
            self.db, lambda: repo.list_shopping_items(self.db, uid, scope="household")
        )
        self.assertEqual([r["item_name"] for r in items], ["Хлеб"])
        self.assertEqual(writes, [])
        self.assertEqual(sum(1 for q in queries if "shopping_list" in q), 1)

        # Insert legacy household rows with household_id NULL / 0; personal stays NULL
        await self.db.execute(
            """
            INSERT INTO shopping_list (user_id, household_id, scope, item_name, quantity, unit, category, is_bought, created_at, updated_at)
            VALUES (?, NULL, 'household', 'Молоко старое', 1, 'л', 'молочка', 0, '2026-01-01', '2026-01-01'),
                   (?, 0, '', 'Сыр старый', 1, 'шт', 'молочка', 0, '2026-01-01', '2026-01-01')
            """,
            (uid, uid),
        )
        await self.db.commit()

        items2, _, writes2 = await _trace_sql(
            self.db, lambda: repo.list_shopping_items(self.db, uid, scope="household")
        )
        self.assertTrue(any("UPDATE shopping_list" in s for s in writes2))
        self.assertEqual(
            sorted(r["item_name"] for r in items2),
            ["Молоко старое", "Сыр старый", "Хлеб"],
        )
        db_rows = {
            r["item_name"]: (r["scope"], r["household_id"])
            for r in await self.db.execute_fetchall(
                "SELECT item_name, scope, household_id FROM shopping_list WHERE user_id = ?",
                (uid,),
            )
        }
        self.assertEqual(db_rows["Молоко старое"][1], hid)
        self.assertEqual(db_rows["Сыр старый"][1], hid)
        self.assertEqual(db_rows["Личная книга"], ("personal", None))

        # Subsequent read is back to 0 writes
        _, _, writes3 = await _trace_sql(
            self.db, lambda: repo.list_shopping_items(self.db, uid, scope="household")
        )
        self.assertEqual(writes3, [])


if __name__ == "__main__":
    unittest.main()
