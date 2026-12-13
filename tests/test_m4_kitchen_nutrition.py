from __future__ import annotations

import datetime as dt
import json
import pathlib
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from db import repositories as repo
from db.database import connect, init_db
from db.repos import pantry_repo, recipes_repo
from handlers import kitchen, nutrition
from llm_client import LLMResult
from services import fitness_nutrition, inbox_service, kitchen_ai
from utils.rows import rows_to_dicts


class _MemFSM:
    def __init__(self, initial_state=None, initial_data=None) -> None:
        self._state = initial_state
        self._data = dict(initial_data or {})

    async def set_state(self, st) -> None:
        self._state = st

    async def get_state(self):
        return self._state

    async def update_data(self, **kw) -> None:
        self._data.update(kw)

    async def get_data(self) -> dict:
        return dict(self._data)

    async def clear(self) -> None:
        self._state = None
        self._data.clear()


def _fake_msg(tg_id: int, full_name: str, text: str = ""):
    return SimpleNamespace(
        text=text,
        chat=SimpleNamespace(id=tg_id),
        from_user=SimpleNamespace(id=tg_id, full_name=full_name, first_name=full_name),
        answer=AsyncMock(),
        edit_text=AsyncMock(),
    )


def _fake_cb(data: str, *, tg_id: int, full_name: str = "Федор"):
    msg = _fake_msg(tg_id, full_name)
    msg.edit_reply_markup = AsyncMock()
    return SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=tg_id, full_name=full_name, first_name=full_name),
        message=msg,
        answer=AsyncMock(),
    )


class _CapturingLLM:
    def __init__(self, payload: dict, *, configured: bool = True) -> None:
        self.payload = payload
        self._configured = configured
        self.calls: list[tuple[str, str]] = []

    def is_configured(self) -> bool:
        return self._configured

    async def complete_json(self, system_prompt: str, user_prompt: str, **kwargs) -> LLMResult:
        self.calls.append((system_prompt, user_prompt))
        return LLMResult(ok=True, text=json.dumps(self.payload), data=self.payload)


class M4KitchenNutritionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)

        self.u1_tg = 440001
        self.u1_id = await repo.create_user(
            self.db, self.u1_tg, "Федор", "Europe/Moscow", "08:00", "23:30"
        )
        await repo.upsert_wellness(self.db, self.u1_id, meal_profile="vegan")
        self.u1 = dict(await repo.get_user(self.db, self.u1_id))

        self.u2_tg = 440002
        self.u2_id = await repo.create_user(
            self.db, self.u2_tg, "Наташа", "Asia/Novosibirsk", "06:30", "23:00"
        )
        await repo.upsert_wellness(self.db, self.u2_id, meal_profile="omnivore")
        hid = await repo.get_or_create_household(self.db, self.u1_id)
        await repo.set_user_household(self.db, self.u2_id, hid)
        self.u2 = dict(await repo.get_user(self.db, self.u2_id))

    async def test_1_expired_pantry_excluded_from_bonus_have_and_suggestions_but_visible_in_triage(self) -> None:
        now = dt.datetime(2026, 12, 13, 10, 0, 0)  # 13:00 MSK -> lunch
        today = "2026-12-13"
        expired_day = "2026-11-29"  # 14 days ago

        exp_tofu_id = await repo.create_pantry_item(
            self.db, self.u1_id, "Тофу классический", 300.0, "г", expired_day, "белок"
        )
        fresh_oat_id = await repo.create_pantry_item(
            self.db, self.u1_id, "Овсяные хлопья", 1200.0, "г", "2026-12-20", "крупы"
        )
        no_exp_apple_id = await repo.create_pantry_item(
            self.db, self.u1_id, "Яблоко", 800.0, "г", None, "фрукты"
        )
        empty_exp_id = await repo.create_pantry_item(
            self.db, self.u1_id, "Гречка", 1200.0, "г", "", "крупы"
        )

        # Repo fresh filter excludes expired_day while preserving NULL / '' / >= today
        fresh_rows = rows_to_dicts(
            await repo.list_active_fresh_pantry_items(self.db, self.u1_id, today)
        )
        fresh_ids = {int(r["id"]) for r in fresh_rows}
        self.assertNotIn(exp_tofu_id, fresh_ids)
        self.assertIn(fresh_oat_id, fresh_ids)
        self.assertIn(no_exp_apple_id, fresh_ids)
        self.assertIn(empty_exp_id, fresh_ids)

        # _expiring_pantry_id_set MUST NOT give expiring bonus to already-expired items
        all_pantry = rows_to_dicts(await repo.list_pantry_items(self.db, self.u1_id))
        exp_bonus_ids = kitchen_ai._expiring_pantry_id_set(  # noqa: SLF001
            all_pantry, dt.date.fromisoformat(today), window_days=3
        )
        self.assertNotIn(exp_tofu_id, exp_bonus_ids)

        # Recipe using expired Tofu must NOT mark Tofu as 'have'
        tofu_rec = {
            "id": "ur_exp_tofu",
            "title": "Жареный тофу с гречкой",
            "tags": ["lunch", "vegan"],
            "base_servings": 1,
            "time_minutes": 15,
            "ingredients": [
                {"name": "Тофу", "qty": 200, "unit": "г"},
                {"name": "Гречка", "qty": 100, "unit": "г"},
            ],
            "steps": ["Обжарить тофу с гречкой."],
        }
        m_res = kitchen_ai.match_recipe_to_pantry(tofu_rec, all_pantry, servings=1, local_today=today)
        have_names = [h["name"] for h in m_res["have"]]
        miss_names = [m["name"] for m in m_res["missing"]]
        self.assertNotIn("Тофу", have_names)
        self.assertIn("Тофу", miss_names)
        self.assertIn("Гречка", have_names)

        # Save two competing vegan lunch recipes: one needs expired Tofu, one uses fresh Гречка
        await repo.upsert_user_recipe(
            self.db,
            self.u1_id,
            recipe_key="ur_needs_expired_tofu",
            title="Тофу-боул с гречкой",
            tags=["lunch", "vegan"],
            base_servings=1,
            time_minutes=15,
            ingredients=tofu_rec["ingredients"],
            steps=tofu_rec["steps"],
        )
        await repo.upsert_user_recipe(
            self.db,
            self.u1_id,
            recipe_key="ur_fresh_buckwheat",
            title="Гречка с яблоком и овсянкой",
            tags=["lunch", "vegan"],
            base_servings=1,
            time_minutes=15,
            ingredients=[
                {"name": "Гречка", "qty": 150, "unit": "г"},
                {"name": "Овсяные хлопья", "qty": 120, "unit": "г"},
                {"name": "Яблоко", "qty": 100, "unit": "г"},
            ],
            steps=["Сварить гречку с овсянкой и яблоком."],
        )

        # suggest_meals_now must exclude expired Tofu from have & pantry_count
        sug = await kitchen_ai.suggest_meals_now(
            self.db, self.u1, meal_slot="lunch", limit=30, now_utc=now
        )
        self.assertEqual(sug["pantry_count"], 3)
        tofu_sug = next(s for s in sug["suggestions"] if s["recipe"]["id"] == "ur_needs_expired_tofu")
        self.assertEqual([m["name"] for m in tofu_sug["missing"]], ["Тофу"])
        self.assertEqual([h["name"] for h in tofu_sug["have"]], ["Гречка"])

        # generate_meal_plan must also exclude expired Tofu (no +10 expiring bonus, fresh buckwheat wins or Tofu stays in missing_shopping)
        plan = await kitchen_ai.generate_meal_plan(
            self.db, self.u1, days=1, start_date=today, now_utc=now
        )
        self.assertTrue(plan["items"])
        lunch_slot = next((it for it in plan["items"] if it["meal_slot"] == "lunch"), None)
        self.assertIsNotNone(lunch_slot)
        self.assertNotEqual(lunch_slot["recipe_id"], "ur_needs_expired_tofu")
        self.assertEqual(lunch_slot["recipe_id"], "ur_fresh_buckwheat")

        # Expired Тофу is STILL reported as missing in build_meal_plan_shopping_export if planned
        exp_plan_row = [{
            "plan_date": today,
            "meal_slot": "lunch",
            "recipe_id": "ur_needs_expired_tofu",
            "title": tofu_rec["title"],
            "ingredients": tofu_rec["ingredients"],
            "status": "planned",
        }]
        export_res = await kitchen_ai.build_meal_plan_shopping_export(self.db, self.u1, exp_plan_row)
        self.assertIn("тофу", export_res["plain_text"].casefold())

        # adapt_recipe_to_pantry & adapt_apply_cb exclude expired pantry items
        await repo.create_pantry_item(self.db, self.u1_id, "Шпинат", 100.0, "г", expired_day, "овощи")
        await repo.upsert_user_recipe(
            self.db,
            self.u1_id,
            recipe_key="ur_adapt_herb",
            title="Гречка с петрушкой",
            tags=["lunch", "vegan"],
            base_servings=1,
            time_minutes=15,
            ingredients=[
                {"name": "Гречка", "qty": 100, "unit": "г"},
                {"name": "Петрушка", "qty": 20, "unit": "г"},
            ],
            steps=["Добавить петрушку в гречку."],
        )
        adapt_res = await kitchen_ai.adapt_recipe_to_pantry(
            self.db, self.u1, "ur_adapt_herb", servings=1, now_utc=now, llm_client_instance=_CapturingLLM({}, configured=False)
        )
        self.assertTrue(adapt_res["ok"])
        sub_txt = " ".join(
            f"{s.get('replacement') or ''} {s.get('reason') or ''}" for s in adapt_res["substitutions"]
        ).casefold()
        self.assertNotIn("шпинат", sub_txt)

        aid = "m4test01"
        kitchen._store_adapted_recipe(  # noqa: SLF001
            self.u1_id,
            aid,
            {
                "adapted_recipe": adapt_res["adapted_recipe"],
                "substitutions": adapt_res["substitutions"],
                "orig_rid": "ur_adapt_herb",
                "servings": 1,
                "category": "all",
                "page": 0,
            },
        )
        cb_apply = _fake_cb(f"kitchen:adapt_apply:{aid}:1:all:0", tg_id=self.u1_tg)
        await kitchen.adapt_apply_cb(cb_apply, self.db)
        apply_text = cb_apply.message.edit_text.call_args[0][0]
        self.assertNotIn("Шпинат", apply_text)

        # commit_cooked_recipe MUST NOT deduct expired Tofu
        before_tofu = next(r for r in rows_to_dicts(await repo.list_pantry_items(self.db, self.u1_id)) if int(r["id"]) == exp_tofu_id)
        cook_res = await kitchen_ai.commit_cooked_recipe(
            self.db, self.u1, "ur_needs_expired_tofu", servings=1, now_utc=now
        )
        self.assertTrue(cook_res["ok"])
        after_tofu = next(r for r in rows_to_dicts(await repo.list_pantry_items(self.db, self.u1_id)) if int(r["id"]) == exp_tofu_id)
        self.assertAlmostEqual(float(after_tofu["amount"]), float(before_tofu["amount"]), places=2)
        deducted_names = [d["name"] for d in cook_res.get("deducted") or []]
        self.assertNotIn("Тофу классический", deducted_names)

        # Handler: view_recipe excludes expired Tofu, while fridge & expired triage keep it visible!
        cb_view = _fake_cb("kitchen:cook_view:ur_needs_expired_tofu:1:all:0", tg_id=self.u1_tg)
        await kitchen.view_recipe(cb_view, self.db)
        view_text = cb_view.message.edit_text.call_args[0][0]
        self.assertIn("Не хватает (1):</b> Тофу", view_text)

        fridge_txt, fridge_kb = await kitchen._build_fridge_payload(self.db, self.u1_tg, "Федор")  # noqa: SLF001
        self.assertIn("Тофу классический", fridge_txt)
        fridge_cbs = [b.callback_data for row in fridge_kb.inline_keyboard for b in row]
        self.assertTrue(any(cb.startswith("kitchen:fridge_expired_triage:") for cb in fridge_cbs))

        triage_txt, _ = await kitchen._build_expired_triage_payload(self.db, self.u1, page=0)  # noqa: SLF001
        self.assertIn("Тофу классический", triage_txt)

    async def test_2_stale_meal_plans_archived_and_vegan_profile_isolated_in_household(self) -> None:
        now = dt.datetime(2026, 12, 13, 9, 0, 0)
        today = "2026-12-13"
        old_date = "2026-12-06"

        # Seed stale past 'planned' row and a past 'cooked' row
        await repo.upsert_meal_plan_slot(
            self.db, self.u1_id, old_date, "lunch", title="Старый суп", recipe_id="tomato_lentil_soup", status="planned"
        )
        await repo.upsert_meal_plan_slot(
            self.db, self.u1_id, "2026-12-05", "dinner", title="Приготовленный ужин", recipe_id="buckwheat_mushrooms", status="cooked"
        )

        # Partner (omnivore) plans meat/egg dishes for today + tomorrow
        await repo.upsert_meal_plan_slot(
            self.db,
            self.u2_id,
            today,
            "breakfast",
            title="Омлет классический",
            recipe_id="omlet_classic",
            ingredients=[{"name": "яйца", "qty": 2, "unit": "шт"}],
            status="planned",
        )
        await repo.upsert_meal_plan_slot(
            self.db,
            self.u2_id,
            today,
            "lunch",
            title="Куриный суп с лапшой",
            recipe_id="",
            ingredients=[{"name": "куриное филе", "qty": 200, "unit": "г"}],
            status="planned",
        )
        # Also test tie-breaker: u1 has own breakfast on 2026-12-14 updated EARLIER than u2's breakfast
        await repo.upsert_meal_plan_slot(
            self.db, self.u1_id, "2026-12-14", "breakfast", title="Моя веган овсянка", recipe_id="oatmeal_apple", status="planned"
        )
        await self.db.execute(
            "UPDATE meal_plans SET updated_at = '2026-12-13T01:00:00' WHERE user_id = ? AND plan_date = '2026-12-14'",
            (self.u1_id,),
        )
        await repo.upsert_meal_plan_slot(
            self.db, self.u2_id, "2026-12-14", "breakfast", title="Партнёрский омлет", recipe_id="omlet_classic", status="planned"
        )
        await self.db.execute(
            "UPDATE meal_plans SET updated_at = '2026-12-13T08:00:00' WHERE user_id = ? AND plan_date = '2026-12-14'",
            (self.u2_id,),
        )
        await self.db.commit()

        # list_meal_plans_range prefers requester u1 over partner u2 on 2026-12-14 and annotates owner_meal_profile
        raw_range = await repo.list_meal_plans_range(self.db, self.u1_id, today, "2026-12-14")
        by_key = {(r["plan_date"], r["meal_slot"]): r for r in raw_range}
        self.assertEqual(by_key[("2026-12-14", "breakfast")]["title"], "Моя веган овсянка")
        self.assertEqual(by_key[("2026-12-14", "breakfast")]["owner_meal_profile"], "vegan")
        self.assertEqual(by_key[(today, "breakfast")]["owner_meal_profile"], "omnivore")

        # get_meal_plan_view archives old 'planned' rows, leaves 'cooked' untouched, and hides omnivore/vegetarian partner dishes from vegan u1
        view_u1 = await kitchen_ai.get_meal_plan_view(
            self.db, self.u1, days=3, start_date=today, auto_generate=False, now_utc=now
        )
        view_titles = [it["title"] for it in view_u1["items"]]
        self.assertNotIn("Омлет классический", view_titles)
        self.assertNotIn("Куриный суп с лапшой", view_titles)
        self.assertIn("Моя веган овсянка", view_titles)

        # Past 'planned' row is now 'expired' and excluded from list_meal_plans_range; 'cooked' remains 'cooked'
        old_rows = await self.db.execute(
            "SELECT plan_date, status FROM meal_plans WHERE user_id = ? AND plan_date IN (?, '2026-12-05') ORDER BY plan_date",
            (self.u1_id, old_date),
        )
        status_by_date = {r["plan_date"]: r["status"] for r in await old_rows.fetchall()}
        self.assertEqual(status_by_date[old_date], "expired")
        self.assertEqual(status_by_date["2026-12-05"], "cooked")
        self.assertEqual(await repo.list_meal_plans_range(self.db, self.u1_id, old_date, old_date), [])
        past_rows = await repo.list_meal_plans_range(self.db, self.u1_id, "2026-12-01", old_date)
        self.assertEqual([r["plan_date"] for r in past_rows], ["2026-12-05"])
        self.assertEqual(past_rows[0]["status"], "cooked")

        # If vegan u1 has ONLY incompatible partner rows on today, auto_generate=True builds a vegan plan for u1
        await self.db.execute("DELETE FROM meal_plans WHERE user_id = ?", (self.u1_id,))
        await self.db.commit()
        regen = await kitchen_ai.get_meal_plan_view(
            self.db, self.u1, days=3, start_date=today, auto_generate=True, now_utc=now
        )
        self.assertEqual(regen["meal_profile"], "vegan")
        regen_titles = [it["title"] for it in regen["items"]]
        self.assertNotIn("Омлет классический", regen_titles)
        self.assertNotIn("Куриный суп с лапшой", regen_titles)

        # CRITICAL INVARIANT: wellness_settings.meal_profile is completely untouched for both u1 & u2!
        self.assertEqual((await repo.get_wellness(self.db, self.u1_id))["meal_profile"], "vegan")
        self.assertEqual((await repo.get_wellness(self.db, self.u2_id))["meal_profile"], "omnivore")

        # Kitchen home payload never surfaces partner's non-vegan slot to u1
        home_txt, _ = await kitchen.build_kitchen_home_payload(self.db, self.u1)
        self.assertNotIn("Куриный суп", home_txt)

        # Empty owner_meal_profile + dish without recipe_id ("Омлет без описания") must be hidden from vegan viewer
        await self.db.execute("DELETE FROM wellness_settings WHERE user_id = ?", (self.u2_id,))
        await repo.upsert_meal_plan_slot(
            self.db, self.u2_id, "2026-12-15", "breakfast", title="Омлет без описания", recipe_id="", status="planned"
        )
        await self.db.commit()
        view_empty_prof = await kitchen_ai.get_meal_plan_view(
            self.db, self.u1, days=3, start_date=today, auto_generate=False, now_utc=now
        )
        self.assertNotIn("Омлет без описания", [it["title"] for it in view_empty_prof["items"]])

    async def test_3_phonetic_pantry_resolution_and_habitual_clarifications_no_diary_leak(self) -> None:
        now = dt.datetime(2026, 12, 13, 10, 30, 0)  # 13:30 MSK
        local_d = "2026-12-13"

        # Seed Нут in pantry
        await repo.create_pantry_item(self.db, self.u1_id, "Нут консервированный", 400.0, "г", "2026-12-30", "белок")

        # 3a. Phonetic correction: "пловом из мута" -> "нута" without bogus clarification
        res_direct = await fitness_nutrition.parse_meal_input(
            raw_text="пообедал пловом из мута",
            pantry_names=["Нут консервированный"],
            allow_web_lookup=False,
            llm_client_instance=_CapturingLLM({}, configured=False),
        )
        self.assertTrue(res_direct["ok"])
        self.assertFalse(res_direct["needs_clarification"])
        self.assertIn("нута", res_direct["title"].lower())
        self.assertGreater(res_direct["kcal"], 100)

        # Auto-loading pantry_names from DB + forwarding vocabulary hints to LLM
        capturing_llm = _CapturingLLM(
            {
                "title": "Плов из нута",
                "meal_slot": "lunch",
                "kcal": 420,
                "protein_g": 15.0,
                "fat_g": 11.0,
                "carbs_g": 62.0,
                "needs_clarification": False,
                "clarification_question": "",
            }
        )
        res_db = await fitness_nutrition.parse_meal_input(
            raw_text="пообедал пловом из мута",
            db=self.db,
            user_id=self.u1_id,
            allow_web_lookup=False,
            llm_client_instance=capturing_llm,
        )
        self.assertTrue(res_db["ok"])
        self.assertFalse(res_db["needs_clarification"])
        self.assertEqual(len(capturing_llm.calls), 1)
        self.assertIn("Нут консервированный", capturing_llm.calls[0][1])
        self.assertIn("нута", capturing_llm.calls[0][1].lower())

        # 3b. Broadened looks_like_meal_clarification & offline multi-item gram parsing
        for phrase in (
            "я так всегда ем!",
            "обычная порция",
            "как всегда",
            "Хлеба гр.150. Сыров гр.100",
        ):
            self.assertTrue(fitness_nutrition.looks_like_meal_clarification(phrase), phrase)
        self.assertFalse(fitness_nutrition.looks_like_meal_clarification("Привет"))
        self.assertFalse(fitness_nutrition.looks_like_meal_clarification("Напомни купить 150 г сыра"))

        multi_res = await fitness_nutrition.parse_meal_input(
            raw_text="Хлеба гр.150. Сыров гр.100",
            allow_web_lookup=False,
            allow_clarification=False,
            llm_client_instance=_CapturingLLM({}, configured=False),
        )
        self.assertTrue(multi_res["ok"])
        self.assertGreater(multi_res["kcal"], 650)

        # 3c. Habitual pending meal clarification commits meal WITHOUT leaking into diary
        out_vague = await inbox_service.capture_and_process_text(
            self.db, self.u1, chat_id=self.u1_tg, message_id=701, text="поел суп", now_utc=now
        )
        self.assertEqual(out_vague.status, "needs_clarification")
        out_hab = await inbox_service.capture_and_process_text(
            self.db, self.u1, chat_id=self.u1_tg, message_id=702, text="я так всегда ем!", now_utc=now + dt.timedelta(minutes=1)
        )
        self.assertEqual(out_hab.status, "processed")
        self.assertIsNone(await repo.get_active_pending_meal(self.db, self.u1_id, now_utc=now))
        meals_after = await repo.list_meal_logs(self.db, self.u1_id, local_d)
        self.assertEqual(len(meals_after), 1)
        diary_after = await repo.list_journal_entries(self.db, self.u1_id, limit=10)
        self.assertEqual(len(diary_after), 0)

        # 3d. Handler refinement with habitual reply preserves logged macros
        meal_id = int(meals_after[0]["id"])
        orig_kcal = float(meals_after[0]["kcal"])
        fsm = _MemFSM(
            initial_state=nutrition.MealRefineState.waiting_input,
            initial_data={"refine_meal_id": meal_id, "refine_orig_title": meals_after[0]["title"]},
        )
        msg_ref = _fake_msg(self.u1_tg, "Федор", text="обычная порция")
        await nutrition.kbju_refine_text(msg_ref, fsm, self.db)
        self.assertIsNone(await fsm.get_state())
        meal_kept = await repo.get_meal_log(self.db, self.u1_id, meal_id)
        self.assertAlmostEqual(float(meal_kept["kcal"]), orig_kcal, places=1)

    async def test_4_static_layer_boundary_parity_and_no_utcnow(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1]
        recipes_src = (root / "db" / "repos" / "recipes_repo.py").read_text(encoding="utf-8")
        self.assertNotIn("kitchen_ai", recipes_src)
        self.assertNotIn("from services", recipes_src)

        self.assertIs(repo.list_active_fresh_pantry_items, pantry_repo.list_active_fresh_pantry_items)
        self.assertIs(repo.archive_stale_meal_plans, recipes_repo.archive_stale_meal_plans)

        for folder in ("db", "services", "handlers"):
            for p in (root / folder).rglob("*.py"):
                self.assertNotIn("utcnow(", p.read_text(encoding="utf-8"), str(p))


if __name__ == "__main__":
    unittest.main()
