import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import aiosqlite

from db.database import init_db
from db import repositories as repo
from handlers import finance as finance_handler
from handlers import pulse as pulse_handler
from keyboards.common import more_menu_expanded_keyboard, more_menu_keyboard
from llm_client import LLMResult
from services import fitness_nutrition, inbox_parser, inbox_service, karma_service, kitchen_ai
from utils.user import ensure_user


class Wave1QAFixesTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)
        self.user = dict(await ensure_user(self.db, 71001, "QA Adult"))
        self.hid = await repo.get_or_create_household(self.db, int(self.user["id"]))

    def test_finance_legacy_free_text_parser_deleted(self) -> None:
        """Delete-first: старый перехватчик свободных трат удалён, всё идёт в Inbox."""
        self.assertFalse(hasattr(finance_handler, "money_free_parse"))
        self.assertFalse(hasattr(finance_handler, "looks_like_expense"))

    async def test_inbox_expense_gets_undo_and_edit_buttons(self) -> None:
        now = datetime.datetime(2026, 12, 3, 10, 0, 0)
        with patch.object(
            inbox_parser.default_llm_client,
            "is_configured",
            return_value=False,
        ):
            outcome = await inbox_service.capture_and_process_text(
                self.db,
                self.user,
                chat_id=71001,
                message_id=101,
                text="потратил 350 на кофе",
                now_utc=now,
            )
        self.assertEqual(outcome.status, "processed")
        self.assertTrue(any(a.get("item_kind") == "expense" for a in outcome.actions))
        btn_texts = [
            btn.text
            for row in (outcome.reply_markup.inline_keyboard if outcome.reply_markup else [])
            for btn in row
        ]
        self.assertIn("✏️ Исправить", btn_texts)
        self.assertIn("↩️ Отменить всё", btn_texts)

    def test_kitchen_ingredient_matching_onion_and_prepared_guard(self) -> None:
        self.assertTrue(kitchen_ai.ingredients_match("лук", "Луковица белая"))
        self.assertTrue(kitchen_ai.ingredients_match("лук репчатый", "лук"))
        self.assertFalse(
            kitchen_ai.ingredients_match("растительный фарш", "Блинчики HI с растительным фаршем")
        )
        self.assertFalse(
            kitchen_ai.ingredients_match("тофу", "Котлеты овощные с тофу")
        )
        self.assertTrue(kitchen_ai.ingredients_match("листы для лазаньи", "листы для лазаньи"))

    def test_sick_signal_headache_and_burnout(self) -> None:
        self.assertTrue(inbox_parser.is_sick_signal("голова раскалывается с утра"))
        self.assertTrue(inbox_parser.is_sick_signal("жуткая мигрень"))
        self.assertTrue(inbox_parser.is_sick_signal("совсем нет сил сегодня ничего делать"))
        self.assertTrue(inbox_parser.is_sick_signal("кажется я выгорел"))
        self.assertFalse(inbox_parser.is_sick_signal("я не заболел, всё хорошо"))

    async def test_meal_check_blocks_nonsense_sweet_tea_tofu_combo(self) -> None:
        captured_prompts: list[str] = []

        async def _fake_complete_json(sys_p: str, usr_p: str, **kwargs):
            captured_prompts.append(sys_p)
            return LLMResult(
                ok=True,
                data={
                    "title": "Сладкий чай",
                    "grams": 250,
                    "kcal": 70,
                    "protein_g": 0,
                    "fat_g": 0,
                    "carbs_g": 17,
                },
                provider="test",
                model="test-v",
                text="{}",
            )

        async def _fake_complete_text(sys_p: str, usr_p: str, **kwargs):
            captured_prompts.append(sys_p)
            return LLMResult(
                ok=True,
                text="Чай на ночь не страшен, но лучше без лишнего сахара.",
                provider="test",
                model="test-v",
            )

        fake_client = SimpleNamespace(
            is_configured=lambda: True,
            complete_json=_fake_complete_json,
            complete_text=_fake_complete_text,
        )
        res = await fitness_nutrition.evaluate_meal_check(
            self.db,
            self.user,
            "сладкий чай",
            llm_client_instance=fake_client,
        )
        self.assertTrue(res["ok"])
        self.assertTrue(any("сладк" in p.casefold() and "тофу" in p.casefold() for p in captured_prompts))

    async def test_karma_fresh_start_and_keyboard_visibility(self) -> None:
        now = datetime.datetime(2026, 12, 3, 12, 0, 0)
        uid = int(self.user["id"])
        await repo.get_or_create_karma_state(self.db, uid)
        await repo.update_karma_state(self.db, uid, score=6, sleep_debt=2, food_debt=1)

        ok_low = await karma_service.reset_karma_fresh_start(self.db, uid, now_utc=now)
        self.assertTrue(ok_low["ok"])
        st = await repo.get_or_create_karma_state(self.db, uid)
        self.assertEqual(int(st["score"]), 50)
        self.assertEqual(int(st["sleep_debt"]), 0)
        self.assertEqual(int(st["food_debt"]), 0)

        kb_low = pulse_handler._hub_keyboard(score=6)
        cb_low = [b.callback_data for row in kb_low.inline_keyboard for b in row]
        self.assertIn("pulse:fresh_start", cb_low)

        kb_ok = pulse_handler._hub_keyboard(score=50)
        cb_ok = [b.callback_data for row in kb_ok.inline_keyboard for b in row]
        self.assertNotIn("pulse:fresh_start", cb_ok)

        await repo.update_karma_state(self.db, uid, score=5)
        cd_res = await karma_service.reset_karma_fresh_start(
            self.db, uid, now_utc=now + datetime.timedelta(days=2)
        )
        self.assertFalse(cd_res["ok"])
        self.assertEqual(cd_res["reason"], "cooldown")

    def test_more_menu_has_wardrobe_vault_and_renamed_home(self) -> None:
        kb = more_menu_expanded_keyboard()
        labels = [b.text for row in kb.inline_keyboard for b in row]
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("👗 Гардероб", labels)
        self.assertIn("🧠 Память дома", labels)
        self.assertIn("🏠 Наш дом (пара)", labels)
        self.assertIn("🧹 Уборка и быт", labels)
        self.assertIn("wardrobe:hub", cbs)
        self.assertIn("vault:hub", cbs)

    async def test_morning_combo_shopping_gap_and_evening_reflection(self) -> None:
        now = datetime.datetime(2026, 12, 3, 9, 0, 0)
        uid = int(self.user["id"])
        today = "2026-12-03"
        tomorrow = "2026-12-04"
        await repo.add_day_plan_item(self.db, uid, today, "Отправить отчёт", is_important=True)
        await repo.add_day_plan_item(self.db, uid, tomorrow, "Позвонить стоматологу", is_important=True)
        await repo.upsert_single_calendar_event(
            self.db,
            uid,
            "google",
            {
                "external_uid": "ev_morning_1",
                "event_date": today,
                "start_time": "11:00",
                "end_time": "11:45",
                "title": "Созвон с командой",
            },
        )
        await repo.create_pantry_item(self.db, uid, "Молоко старое", 1.0, "л", "2026-12-01", "dairy", 0.0)

        with patch.object(inbox_parser.default_llm_client, "is_configured", return_value=False):
            morning = await inbox_service.capture_and_process_text(
                self.db,
                self.user,
                chat_id=71001,
                message_id=201,
                text="что на сегодня и что на завтрак?",
                now_utc=now,
            )
            self.assertEqual(morning.status, "answered")
            self.assertIn("Утренний брифинг", morning.reply_text)
            self.assertIn("Созвон с командой", morning.reply_text)

            await repo.upsert_meal_plan_slot(
                self.db,
                uid,
                tomorrow,
                "dinner",
                title="Гречка с грибами",
                ingredients=[
                    {"name": "Гречка", "qty": 200, "unit": "г"},
                    {"name": "Шампиньоны", "qty": 300, "unit": "г"},
                ],
            )
            gap = await inbox_service.capture_and_process_text(
                self.db,
                self.user,
                chat_id=71001,
                message_id=202,
                text="что купить не хватает в магазине?",
                now_utc=now,
            )
            self.assertEqual(gap.status, "answered")
            self.assertIn("Что стоит докупить", gap.reply_text)
            self.assertIn("Шампиньоны", gap.reply_text)
            self.assertIn("Молоко старое", gap.reply_text)

            evening = await inbox_service.capture_and_process_text(
                self.db,
                self.user,
                chat_id=71001,
                message_id=203,
                text="Подведи итоги дня, какие главные дела на завтра?",
                now_utc=now,
            )
            self.assertIn("Позвонить стоматологу", evening.reply_text)


if __name__ == "__main__":
    unittest.main()
