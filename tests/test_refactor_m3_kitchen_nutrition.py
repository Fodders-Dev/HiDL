import datetime
import json
import pathlib
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import aiosqlite

from db import repositories as repo
from db.database import init_db
from handlers import kitchen as kitchen_handler
from services import fitness_nutrition, kitchen_ai
from utils.time import utc_now
from utils.user import ensure_user


class RefactorM3KitchenNutritionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)
        self.user = dict(await ensure_user(self.db, 50501, "M3 Tester"))
        self.uid = int(self.user["id"])

    def test_1_recipe_cache_clone_isolation_and_monkeypatch_reload(self) -> None:
        all_before = kitchen_ai.load_recipes()
        self.assertGreaterEqual(len(all_before), 50)
        first_id = str(all_before[0]["id"])
        orig_title = str(all_before[0]["title"])
        orig_ing_name = str(all_before[0]["ingredients"][0]["name"])
        orig_tags = list(all_before[0].get("tags") or [])
        orig_steps = list(all_before[0].get("steps") or [])

        # Mutate results from load_recipes, get_recipe, get_recipe_index, get_quick_recipes
        all_before[0]["title"] = "MUTATED"
        all_before[0]["ingredients"][0]["name"] = "MUTATED_ING"
        all_before[0]["ingredients"].append({"name": "Extra", "qty": 1, "unit": "шт"})
        all_before[0]["tags"].append("mutated_tag")
        all_before[0]["steps"].append("mutated step")
        if isinstance(all_before[0].get("nutrition"), dict):
            all_before[0]["nutrition"]["kcal"] = 99999

        r_single = kitchen_ai.get_recipe(first_id)
        self.assertIsNotNone(r_single)
        assert r_single is not None
        self.assertEqual(r_single["title"], orig_title)
        self.assertEqual(r_single["ingredients"][0]["name"], orig_ing_name)
        self.assertEqual(r_single["tags"], orig_tags)
        self.assertEqual(r_single["steps"], orig_steps)
        r_single["title"] = "MUTATED_2"

        idx = kitchen_ai.get_recipe_index()
        self.assertIn(first_id, idx)
        self.assertEqual(idx[first_id]["title"], orig_title)
        self.assertIsNone(kitchen_ai.get_recipe(""))
        self.assertIsNone(kitchen_ai.get_recipe("definitely_nonexistent_recipe_id"))

        # Test RECIPES_FILE monkeypatch + automatic reload on file change
        orig_file = kitchen_ai.RECIPES_FILE
        self.addCleanup(setattr, kitchen_ai, "RECIPES_FILE", orig_file)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = pathlib.Path(tmpdir) / "recipes_test.json"
            sample_1 = [
                {
                    "id": "tmp_r1",
                    "title": "Тестовый салат",
                    "desc": "Быстрый",
                    "time_minutes": 10,
                    "base_servings": 1,
                    "tags": ["vegan", "fast", "lunch"],
                    "ingredients": [{"name": "Огурец", "qty": 150, "unit": "г"}],
                    "steps": ["Нарезать огурец."],
                }
            ]
            tmp_path.write_text(json.dumps(sample_1, ensure_ascii=False), encoding="utf-8")
            kitchen_ai.RECIPES_FILE = tmp_path

            loaded_1 = kitchen_ai.load_recipes()
            self.assertEqual(len(loaded_1), 1)
            self.assertEqual(kitchen_ai.get_recipe("tmp_r1")["title"], "Тестовый салат")

            sample_2 = sample_1 + [
                {
                    "id": "tmp_r2",
                    "title": "Тестовый суп",
                    "desc": "Тёплый",
                    "time_minutes": 25,
                    "base_servings": 2,
                    "tags": ["vegan", "dinner"],
                    "ingredients": [{"name": "Картофель", "qty": 300, "unit": "г"}],
                    "steps": ["Сварить картофель."],
                }
            ]
            tmp_path.write_text(json.dumps(sample_2, ensure_ascii=False), encoding="utf-8")
            loaded_2 = kitchen_ai.load_recipes()
            self.assertEqual(len(loaded_2), 2)
            self.assertEqual(kitchen_ai.get_recipe("tmp_r2")["title"], "Тестовый суп")

    def test_2_handlers_kitchen_aliases_and_quick_recipes(self) -> None:
        self.assertIs(kitchen_handler.load_recipes, kitchen_ai.load_recipes)
        self.assertIs(kitchen_handler.get_recipe, kitchen_ai.get_recipe)
        self.assertIs(kitchen_handler._recipe_allowed_for_profile, kitchen_ai.recipe_allowed_for_profile)
        self.assertIs(kitchen_handler.get_quick_recipes, kitchen_ai.get_quick_recipes)

        vegan_quick = kitchen_handler.get_quick_recipes("vegan", limit=3, max_minutes=20)
        self.assertTrue(1 <= len(vegan_quick) <= 3)
        for rec in vegan_quick:
            self.assertIn("vegan", set(rec.get("tags") or []))
            self.assertLessEqual(int(rec.get("time_minutes") or 999), 20)

    async def test_3_generate_meal_plan_and_optional_kwargs_equivalence(self) -> None:
        today_str = kitchen_ai.local_date_str(utc_now(), self.user.get("timezone") or "UTC")
        today_d = datetime.date.fromisoformat(today_str)
        now = datetime.datetime.combine(today_d, datetime.time(10, 0, 0))
        await repo.upsert_wellness(self.db, self.uid, meal_profile="vegan")
        pantry_seed = [
            ("Овсянка", 300, "g", None),
            ("Банан", 2, "шт", (today_d + datetime.timedelta(days=1)).isoformat()),
            ("Тофу", 350, "g", (today_d + datetime.timedelta(days=2)).isoformat()),
            ("Гречка", 500, "g", None),
            ("Помидоры", 4, "шт", None),
            ("Огурцы", 3, "шт", None),
            ("Овсяное молоко", 1000, "ml", None),
            ("Нут", 400, "g", None),
            ("Лук", 3, "шт", None),
            ("Морковь", 3, "шт", None),
            ("Растительное масло", 500, "ml", None),
            ("Соевый соус", 200, "ml", None),
        ]
        for name, amt, unit, exp in pantry_seed:
            await repo.upsert_pantry_item_merged(self.db, self.uid, name, amt, unit, exp, "продукты")

        plan = await kitchen_ai.generate_meal_plan(self.db, self.user, days=3, now_utc=now)
        items = plan["items"]
        self.assertEqual(len(items), 9)
        recipe_ids = [r["recipe_id"] for r in items if r.get("recipe_id")]
        self.assertEqual(len(recipe_ids), len(set(recipe_ids)))
        self.assertTrue(plan["daily_summary"])
        for r in items:
            rec = kitchen_ai.get_recipe(str(r["recipe_id"]))
            if rec:
                self.assertTrue(kitchen_ai.recipe_allowed_for_profile(rec, "vegan"))

        # Compare _attach_plan_nutrition & compute_meal_plan_missing_shopping with vs without kwargs
        raw_rows = [dict(r) for r in await repo.list_meal_plans_range(self.db, self.uid, plan["start_date"], plan["end_date"])]
        pantry_dicts = [dict(r) for r in await repo.list_pantry_items(self.db, self.uid)]
        recipes_all = await kitchen_ai.load_recipes_for_user(self.db, self.uid)
        by_id = {str(r.get("id") or ""): r for r in recipes_all}

        att_default = await kitchen_ai._attach_plan_nutrition(self.db, self.user, raw_rows, "vegan")
        att_fast = await kitchen_ai._attach_plan_nutrition(
            self.db,
            self.user,
            raw_rows,
            "vegan",
            recipes_by_id=by_id,
            targets=plan["nutrition_targets"],
        )
        self.assertEqual(att_default, att_fast)

        miss_default = await kitchen_ai.compute_meal_plan_missing_shopping(self.db, self.user, raw_rows)
        miss_fast = await kitchen_ai.compute_meal_plan_missing_shopping(
            self.db,
            self.user,
            raw_rows,
            pantry_items=pantry_dicts,
            recipes_by_id=by_id,
        )
        self.assertEqual(miss_default, miss_fast)

        view = await kitchen_ai.get_meal_plan_view(self.db, self.user, days=3, auto_generate=False, now_utc=now)
        self.assertEqual(len(view["items"]), 9)
        self.assertEqual(view["missing_shopping"], miss_default)

    async def test_4_decomposed_adapt_and_recipe_import_and_card_render(self) -> None:
        now = datetime.datetime(2026, 12, 6, 10, 0, 0)
        await repo.upsert_wellness(self.db, self.uid, meal_profile="vegan")

        # Offline text recipe import
        raw_recipe = (
            "Запиши рецепт: Быстрый боул\n"
            "Время: 15 мин, 2 порции\n"
            "Ингредиенты:\n"
            "- Тофу 200 г\n"
            "- Помидор 2 шт\n"
            "- Соевый соус 1 ст. л.\n"
            "Приготовление:\n"
            "1. Нарезать тофу кубиками и обжарить 5 минут.\n"
            "2. Добавить томаты и полить соевым соусом.\n"
        )
        imp = await kitchen_ai.parse_recipe_from_input(raw_recipe, profile="vegan")
        self.assertTrue(imp["ok"])
        self.assertEqual(imp["recipe"]["title"], "Быстрый боул")
        self.assertEqual(len(imp["recipe"]["ingredients"]), 3)
        self.assertEqual(len(imp["recipe"]["steps"]), 2)

        # Save user recipe and test adapt_recipe_to_pantry + _render_recipe_card_payload
        saved_rec = await repo.upsert_user_recipe(
            self.db,
            self.uid,
            title="Боул с зеленью",
            desc="Лёгкий ужин",
            time_minutes=15,
            base_servings=2,
            tags=["vegan", "dinner"],
            ingredients=[
                {"name": "Тофу", "qty": 200, "unit": "г"},
                {"name": "Помидор", "qty": 2, "unit": "шт"},
                {"name": "Шпинат", "qty": 100, "unit": "г"},
            ],
            steps=["Смешать и подать."],
        )
        rec_id = str(saved_rec["id"])
        await repo.upsert_pantry_item_merged(self.db, self.uid, "Тофу", 300, "g", None, "белок")
        await repo.upsert_pantry_item_merged(self.db, self.uid, "Помидор", 3, "шт", None, "овощи")
        await repo.upsert_pantry_item_merged(self.db, self.uid, "Петрушка", 30, "g", "2026-12-07", "овощи")

        adapted = await kitchen_ai.adapt_recipe_to_pantry(self.db, self.user, rec_id, servings=2, now_utc=now)
        self.assertTrue(adapted["ok"])
        self.assertFalse(adapted["already_complete"])
        self.assertEqual(adapted["substitutions"][0]["action"], "replace")
        self.assertEqual(adapted["substitutions"][0]["replacement"], "Петрушка")

        pantry_rows = [dict(r) for r in await repo.list_pantry_items(self.db, self.uid)]
        text, kb = kitchen_handler._render_recipe_card_payload(
            adapted["adapted_recipe"],
            pantry_rows,
            servings=2,
            category="all",
            page=0,
            adapted_id="ad1",
            substitutions=adapted["substitutions"],
            viewer_user_id=self.uid,
        )
        self.assertIn("Замены под холодильник", text)
        self.assertIn("Петрушка", text)
        self.assertTrue(kb.inline_keyboard)

    async def test_5_nutrition_precomputed_entries_advice_wellness_and_meal_check(self) -> None:
        now = datetime.datetime(2026, 12, 6, 19, 30, 0)  # 22:30 MSK if Europe/Moscow
        await repo.set_body_profile(self.db, self.uid, 175.0, "loss")
        await repo.update_user_body(self.db, self.uid, height_cm=175, age_years=30, activity_level="light")
        await repo.update_user_gender(self.db, self.uid, "male")
        self.user = dict(await repo.get_user(self.db, self.uid))
        await repo.upsert_wellness(self.db, self.uid, meal_profile="vegetarian")
        await repo.add_weight(self.db, self.uid, 78.0)
        local_d = kitchen_ai.local_date_str(now, self.user.get("timezone") or "UTC")
        await repo.add_meal_log(
            self.db, self.uid, local_d, "Овсянка", meal_slot="breakfast", kcal=420, protein_g=14.4, fat_g=10.2, carbs_g=65.5
        )
        await repo.add_meal_log(
            self.db, self.uid, local_d, "Суп с тофу", meal_slot="lunch", kcal=380, protein_g=21.1, fat_g=12.3, carbs_g=42.2
        )

        # Match key sanity
        self.assertNotEqual(fitness_nutrition._match_nutrition_key("кола без сахара"), "сахар")
        self.assertEqual(fitness_nutrition._match_nutrition_key("творог без сахара"), "творог")
        self.assertEqual(fitness_nutrition._match_nutrition_key("яичница"), "яйцо")
        self.assertEqual(fitness_nutrition._match_nutrition_key("зелёный чай"), "чай")

        # Estimate nutrition on a stripped recipe
        est = fitness_nutrition.estimate_recipe_nutrition(
            {
                "base_servings": 2,
                "ingredients": [
                    {"name": "Овсяные хлопья", "qty": 100, "unit": "г"},
                    {"name": "Банан", "qty": 1, "unit": "шт"},
                ],
            }
        )
        self.assertGreater(est["kcal"], 150)
        self.assertTrue(est["estimated"])

        # Compare get_daily_nutrition_advice with vs without wellness= kwarg and count SQL calls
        sql_calls_default: list[str] = []
        await self.db.set_trace_callback(sql_calls_default.append)
        adv_default = await fitness_nutrition.get_daily_nutrition_advice(self.db, self.user, now_utc=now)
        await self.db.set_trace_callback(None)

        wellness_row = await repo.get_wellness(self.db, self.uid)
        latest_w = await repo.get_latest_weight(self.db, self.uid)
        w_stats = await repo.workout_stats_week(self.db, self.uid, local_d)
        sql_calls_with_wellness: list[str] = []
        await self.db.set_trace_callback(sql_calls_with_wellness.append)
        adv_fast = await fitness_nutrition.get_daily_nutrition_advice(
            self.db, self.user, now_utc=now, wellness=wellness_row
        )
        await self.db.set_trace_callback(None)

        sql_calls_all_preloaded: list[str] = []
        await self.db.set_trace_callback(sql_calls_all_preloaded.append)
        adv_preloaded = await fitness_nutrition.get_daily_nutrition_advice(
            self.db,
            self.user,
            now_utc=now,
            wellness=wellness_row,
            workout_stats=w_stats,
            latest_weight=latest_w,
        )
        await self.db.set_trace_callback(None)

        self.assertEqual(adv_default["eaten"], adv_fast["eaten"])
        self.assertEqual(adv_default, adv_preloaded)
        self.assertEqual(len(sql_calls_all_preloaded), 1)
        # Also verify latest_weight=None skips repo.get_latest_weight without falling back to DB
        with patch.object(repo, "get_latest_weight", AsyncMock(side_effect=AssertionError("should not be called"))):
            adv_none_w = await fitness_nutrition.get_daily_nutrition_advice(
                self.db,
                self.user,
                now_utc=now,
                wellness=wellness_row,
                workout_stats=w_stats,
                latest_weight=None,
            )
            self.assertTrue(adv_none_w["targets"]["is_estimated"])
        self.assertEqual(adv_default["eaten"], {
            "kcal": 800,
            "protein_g": 35.5,
            "fat_g": 22.5,
            "carbs_g": 107.7,
            "meals_count": 2,
        })
        self.assertEqual(adv_default["remaining"], adv_fast["remaining"])
        self.assertEqual(adv_default["eat_more"], adv_fast["eat_more"])
        self.assertLess(len(sql_calls_with_wellness), len(sql_calls_default))
        # Ensure daily_nutrition_totals SQL was eliminated in default path
        self.assertFalse(any("SUM(kcal)" in q for q in sql_calls_default))

        # Ensure patched repo.daily_nutrition_totals fallback still works
        mock_totals = AsyncMock(
            return_value={"kcal": 111, "protein_g": 11.0, "fat_g": 2.0, "carbs_g": 12.0, "meals_count": 1}
        )
        with patch.object(repo, "daily_nutrition_totals", mock_totals):
            adv_mocked = await fitness_nutrition.get_daily_nutrition_advice(self.db, self.user, now_utc=now)
        mock_totals.assert_awaited_once()
        self.assertEqual(adv_mocked["eaten"]["kcal"], 111)

        # parse_meal_input & evaluate_meal_check
        parsed_label = await fitness_nutrition.parse_meal_input(
            raw_text="Творог на 100 г 120 ккал б18 ж2 у3, съел 200 г",
            allow_web_lookup=False,
        )
        self.assertTrue(parsed_label["ok"])
        self.assertEqual(parsed_label["kcal"], 240)
        self.assertEqual(parsed_label["protein_g"], 36.0)

        parsed_zero = await fitness_nutrition.parse_meal_input(
            raw_text="кола зеро 330 мл",
            allow_web_lookup=False,
        )
        self.assertTrue(parsed_zero["ok"])
        self.assertEqual(parsed_zero["kcal"], 0)

        chk = await fitness_nutrition.evaluate_meal_check(
            self.db,
            {**self.user, "timezone": "Europe/Moscow", "sleep_time": "23:00"},
            "капучино 300 мл",
            now_utc=now,
        )
        self.assertTrue(chk["ok"])
        self.assertIn("кофеин", chk["advice_html"].lower())


if __name__ == "__main__":
    unittest.main()
