"""Regression tests for Challenger Probes (Shard 3/3):
1. Vegan household member must not receive omnivore partner meal_plans on non-kitchen surfaces
   (/today, pulse, day_agent, context_builder, MCP hidl_get_today) or when owner_meal_profile is empty.
2. Expired pantry items (expires_at < local_today) must be excluded from adapt_recipe_to_pantry,
   MCP hidl_list_recipes, and compute_meal_plan_missing_shopping / build_meal_plan_shopping_export.
"""

from __future__ import annotations

import datetime as dt
import json
import unittest

import aiosqlite

from config import MCPSettings
from db import repositories as repo
from db.database import init_db
from mcp_server import tools as mcp_tools
from services import context_builder, day_agent_service, kitchen_ai, pulse_service
from utils import today as today_util


def _mcp_settings(owner_tg_id: int) -> MCPSettings:
    return MCPSettings(
        host="127.0.0.1",
        port=8000,
        public_base_url="http://localhost",
        owner_telegram_id=owner_tg_id,
        access_password="",
        bearer_token="",
        allow_diary=True,
        readonly=False,
        access_token_ttl_sec=3600,
        refresh_token_ttl_sec=86400,
    )


class ChallengerShard3RegressionsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)
        self.addAsyncCleanup(self.db.close)

    async def test_vegan_user_isolated_from_omnivore_partner_meal_plans_across_all_surfaces(self) -> None:
        u1_id = await repo.create_user(self.db, 71001, "Vegan", "Europe/Moscow", "08:00", "23:00")
        u2_id = await repo.create_user(self.db, 71002, "Omnivore", "Europe/Moscow", "08:00", "23:00")
        await repo.upsert_wellness(self.db, u1_id, meal_profile="vegan", meal_times="12:30,20:30")
        await repo.upsert_wellness(self.db, u2_id, meal_profile="omnivore", meal_times="13:00,19:00")

        hid = await repo.get_or_create_household(self.db, u1_id)
        await repo.set_user_household(self.db, u2_id, hid)
        await repo.update_household_settings(self.db, hid, share_meal_plan=True, share_recipes=True)

        today = "2026-12-13"
        now_utc = dt.datetime(2026, 12, 13, 9, 0, 0)
        await repo.upsert_meal_plan_slot(
            self.db,
            u2_id,
            today,
            "lunch",
            title="Куриная грудка с гречкой",
            recipe_id="",
            ingredients=[{"name": "Куриная грудка", "qty": 200, "unit": "g"}],
        )
        await repo.upsert_meal_plan_slot(
            self.db,
            u2_id,
            today,
            "dinner",
            title="Плов домашний",
            recipe_id="",
            ingredients=[],
        )

        u1 = dict(await repo.get_user(self.db, u1_id))

        # 1. Empty owner_meal_profile on partner row with non-vegan dish title must still be rejected
        synthetic_row = {
            "id": 999,
            "user_id": u2_id,
            "plan_date": today,
            "meal_slot": "breakfast",
            "title": "Омлет без описания",
            "recipe_id": "",
            "owner_meal_profile": "",
            "ingredients": [],
        }
        filtered_synth = await kitchen_ai.filter_meal_plan_rows_for_user(self.db, u1_id, [synthetic_row])
        self.assertEqual(filtered_synth, [])

        # 2. MCP hidl_get_today must not expose omnivore partner dishes to vegan user
        mcp_res = await mcp_tools.call_mcp_tool(
            self.db, _mcp_settings(71001), "hidl_get_today", {"date": today}, user_id=u1_id
        )
        mcp_data = json.loads(mcp_res["content"][0]["text"])
        self.assertEqual(mcp_data["meal_plan_today"], [])

        # 3. /today collector must not expose omnivore partner dishes to vegan user
        today_state = await today_util._collect_today_state(self.db, u1, now_utc, today, False)  # noqa: SLF001
        self.assertEqual(today_state["meal_plan_today"], [])

        # 4. Pulse slot context must not surface omnivore partner dish to vegan user
        pulse_ctx = await pulse_service._gather_slot_context(self.db, u1, today, "lunch")  # noqa: SLF001
        self.assertIsNone(pulse_ctx.get("planned_meal"))

        # 5. Context builder snapshot must not surface omnivore partner dishes to vegan user
        snap = await context_builder.build_user_day_snapshot(self.db, u1, now_utc=now_utc)
        self.assertEqual(snap["meal_plan_today"], [])

        # 6. Day Agent meal block allocator must not schedule omnivore partner dishes for vegan user
        agent_plan = await day_agent_service.build_day_schedule(
            self.db, u1, local_date=today, now_utc=dt.datetime(2026, 12, 13, 6, 0, 0), force_rebuild=True
        )
        meal_titles = [b["title"] for b in agent_plan["blocks"] if b.get("block_kind") == "meal"]
        self.assertFalse(any("Куриная грудка" in t or "Плов" in t for t in meal_titles), meal_titles)

    async def test_expired_pantry_excluded_from_adapt_mcp_list_and_shopping_export(self) -> None:
        uid = await repo.create_user(self.db, 71003, "VeganPantry", "Europe/Moscow", "08:00", "23:00")
        await repo.upsert_wellness(self.db, uid, meal_profile="vegan")
        user = dict(await repo.get_user(self.db, uid))

        today = "2026-12-13"
        yesterday = "2026-12-12"
        now_utc = dt.datetime(2026, 12, 13, 9, 0, 0)

        await repo.create_pantry_item(self.db, uid, "Шпинат", 200.0, "g", yesterday, "овощи")
        await repo.create_pantry_item(self.db, uid, "Тофу", 300.0, "g", today, "белок")
        await repo.create_pantry_item(self.db, uid, "Гречка", 500.0, "g", None, "крупы")

        await repo.upsert_user_recipe(
            self.db,
            uid,
            recipe_key="ur_adapt_exp",
            title="Тофу с гречкой и зеленью",
            tags=["vegan", "lunch"],
            base_servings=2,
            time_minutes=15,
            ingredients=[
                {"name": "Тофу", "qty": 200, "unit": "g"},
                {"name": "Гречка", "qty": 150, "unit": "g"},
                {"name": "Укроп", "qty": 30, "unit": "g"},
            ],
            steps=["Сварить"],
        )
        await repo.upsert_user_recipe(
            self.db,
            uid,
            recipe_key="ur_spin_only",
            title="Салат со шпинатом",
            tags=["vegan", "lunch"],
            base_servings=2,
            time_minutes=10,
            ingredients=[{"name": "Шпинат", "qty": 150, "unit": "g"}],
            steps=["Подать"],
        )

        # 1. adapt_recipe_to_pantry must NOT suggest expired Шпинат as replacement
        adapt_res = await kitchen_ai.adapt_recipe_to_pantry(self.db, user, "ur_adapt_exp", now_utc=now_utc)
        subs = adapt_res.get("substitutions") or []
        self.assertFalse(
            any(s.get("action") == "replace" and "шпинат" in str(s.get("replacement") or "").lower() for s in subs),
            subs,
        )

        # 2. MCP hidl_list_recipes (almost_ready_only=False) must NOT count expired Шпинат as covered
        mcp_res = await mcp_tools.call_mcp_tool(
            self.db,
            _mcp_settings(71003),
            "hidl_list_recipes",
            {"category": "mine", "almost_ready_only": False},
            user_id=uid,
        )
        list_data = json.loads(mcp_res["content"][0]["text"])
        spin_rec = next(r for r in list_data["recipes"] if r["id"] == "ur_spin_only")
        self.assertEqual(spin_rec["coverage"], 0.0)
        self.assertEqual(len(spin_rec["missing"]), 1)

        # 3. build_meal_plan_shopping_export must NOT treat expired Шпинат as in-pantry
        plan_rows = [
            {
                "plan_date": today,
                "meal_slot": "lunch",
                "title": "Салат со шпинатом",
                "recipe_id": "ur_spin_only",
                "ingredients": [{"name": "Шпинат", "qty": 150, "unit": "g"}],
                "status": "planned",
            }
        ]
        exp = await kitchen_ai.build_meal_plan_shopping_export(self.db, user, plan_rows)
        self.assertEqual(exp["missing_count"], 1)
        self.assertIn("Шпинат", exp["plain_text"])


if __name__ == "__main__":
    unittest.main()
