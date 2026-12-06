"""Targeted unit and integration tests for Sprint 19 (25-scenario audit P0/P1/P2 fixes)."""

from __future__ import annotations

import datetime
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import aiosqlite

from db import repositories as repo
from db.database import init_db
from handlers import day_agent, kitchen, natural, nutrition
from llm_client import LLMClient, LLMResult, LLMRoute
from services import (
    context_builder,
    day_agent_service,
    fitness_nutrition,
    inbox_parser,
    inbox_service,
    life_vault_service,
)
from utils.sender import clamp_telegram_text
from utils.time import local_date_str, utc_now
from utils.user import ensure_user


class _FakeState:
    def __init__(self) -> None:
        self.state = None
        self.data: dict = {}

    async def get_state(self):
        return self.state

    async def set_state(self, state) -> None:
        self.state = state

    async def clear(self) -> None:
        self.state = None
        self.data.clear()

    async def update_data(self, **kwargs) -> None:
        self.data.update(kwargs)

    async def get_data(self) -> dict:
        return dict(self.data)


class _FakeMessage:
    def __init__(self, tg_id: int, full_name: str, text: str = "", message_id: int = 1001) -> None:
        self.from_user = SimpleNamespace(id=tg_id, full_name=full_name)
        self.chat = SimpleNamespace(id=tg_id)
        self.text = text
        self.caption = None
        self.message_id = message_id
        self.reply_to_message = None
        self.answers: list[tuple[str, dict]] = []

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append((text, kwargs))


class _OfflineLLM:
    def is_configured(self) -> bool:
        return False

    async def complete_json(self, *args, **kwargs):
        return LLMResult(ok=False, error="offline")

    async def complete_text(self, *args, **kwargs):
        return LLMResult(ok=False, error="offline")


class Sprint19AuditFixesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)

        self.user = dict(await ensure_user(self.db, 991901, "Артём"))
        self.uid = int(self.user["id"])
        await self.db.execute(
            "UPDATE users SET timezone = 'Europe/Moscow', wake_up_time = '08:00', sleep_time = '23:00' WHERE id = ?",
            (self.uid,),
        )
        await self.db.commit()
        self.user = dict(await repo.get_user(self.db, self.uid))

    async def test_p0_1_free_text_expense_routes_via_inbox_with_undo_and_budget_limit(self) -> None:
        """P0-1: свободная трата идёт через inbox (с Undo), а при лимите категории показывает предупреждение."""
        await repo.upsert_budget_category(self.db, self.uid, "кофе", 1000.0)
        await repo.add_expense(self.db, self.uid, 500.0, "кофе")

        msg = _FakeMessage(991901, "Артём", text="потратил 650 на кофе", message_id=501)
        state = _FakeState()
        with patch("services.inbox_service.default_llm_client", new=_OfflineLLM()):
            await natural.natural_handler(msg, self.db, state)

        self.assertEqual(len(msg.answers), 1)
        reply_text, kwargs = msg.answers[0]
        self.assertIn("650", reply_text)
        self.assertIn("лимит", reply_text.lower())
        self.assertIn("1000", reply_text)

        kb = kwargs.get("reply_markup")
        btn_texts = [b.text for row in kb.inline_keyboard for b in row]
        self.assertTrue(any("Исправить" in t for t in btn_texts))
        self.assertTrue(any("Отменить всё" in t for t in btn_texts))

        # Undo via inbox_service deletes the newly created expense (leaving only the seeded 500)
        undo_cb = next(b.callback_data for row in kb.inline_keyboard for b in row if "Отменить всё" in b.text)
        inbox_id = int(undo_cb.split(":")[-1])
        undone = await inbox_service.undo_inbox_message(self.db, self.user, inbox_id)
        self.assertGreaterEqual(undone, 1)
        spent = await repo.category_expense_sum(self.db, self.uid, "кофе", days=30)
        self.assertAlmostEqual(float(spent), 500.0, places=1)

    async def test_p0_2_telegram_clamp_and_long_inbox_summary(self) -> None:
        """P0-2: HTML-безопасная обрезка <= 3900 символов и защита format_inbox_summary."""
        clamped = clamp_telegram_text("<b>" + "Я" * 5000 + "</b>", limit=3900)
        self.assertLessEqual(len(clamped), 3900)
        self.assertEqual(clamped.count("<b>"), clamped.count("</b>"))
        self.assertIn("</b>", clamped)
        self.assertIn("…", clamped)

        long_text = "запомни " + "очень длинный конспект статьи " * 180
        outcome = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=991901,
            message_id=502,
            text=long_text,
            now_utc=datetime.datetime(2026, 12, 4, 15, 0),
            llm_client_instance=_OfflineLLM(),
        )
        self.assertLessEqual(len(outcome.reply_text), 3900)

    async def test_p0_3_day_agent_night_status_labels_and_rebuild(self) -> None:
        """P0-3: ночью не выводится прошлый блок и нет 'осталось/до старта'; днём метки разделены; есть пересборка."""
        now_night = datetime.datetime(2026, 12, 4, 20, 45)  # 23:45 MSK
        today = local_date_str(now_night, "Europe/Moscow")
        await repo.replace_planned_agent_blocks(
            self.db,
            self.uid,
            today,
            [
                {
                    "start_time": "09:00",
                    "end_time": "10:30",
                    "duration_min": 90,
                    "block_kind": "focus",
                    "title": "Утренний фокус",
                },
                {
                    "start_time": "21:30",
                    "end_time": "22:30",
                    "duration_min": 60,
                    "block_kind": "rest",
                    "title": "Вечерний отдых",
                },
            ],
        )
        blocks = await repo.list_agent_blocks(self.db, self.uid, today)
        cur_n, nxt_n, rem_n = day_agent_service.get_current_and_next_block(
            blocks, "23:45"
        )
        self.assertIsNone(cur_n)
        self.assertIsNone(nxt_n)
        self.assertEqual(rem_n, 0)

        hub_night, _ = await day_agent.render_agent_hub(self.db, self.user, now_utc=now_night)
        self.assertNotIn("осталось/до старта", hub_night)
        self.assertIn("уже прошли", hub_night.lower())

        # During active block -> "идёт, осталось ~"
        hub_active, _ = await day_agent.render_agent_hub(
            self.db, self.user, now_utc=datetime.datetime(2026, 12, 4, 6, 30)  # 09:30 MSK
        )
        self.assertIn("идёт, осталось ~", hub_active)
        self.assertNotIn("осталось/до старта", hub_active)

        # Before block -> "старт через ~"
        hub_before, _ = await day_agent.render_agent_hub(
            self.db, self.user, now_utc=datetime.datetime(2026, 12, 4, 5, 30)  # 08:30 MSK
        )
        self.assertIn("старт через ~", hub_before)

        # Rebuild query at 00:14 MSK includes night recovery note
        out_rebuild = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=991901,
            message_id=503,
            text="агент пересобери план на остаток дня",
            now_utc=datetime.datetime(2026, 12, 4, 21, 14),  # 00:14 MSK
            llm_client_instance=_OfflineLLM(),
        )
        self.assertIn("лучше отдохнуть и поспать", out_rebuild.reply_text.lower())

    async def test_p1_1_kitchen_short_date_rolls_to_next_year(self) -> None:
        """P1-1: короткая дата 05.01 в декабре 2026 переносится на 2027-01-05."""
        fake_dec = datetime.datetime(2026, 12, 4, 20, 0)
        with patch("handlers.kitchen.utc_now", return_value=fake_dec):
            exp_iso, err = kitchen._parse_expires("05.01")
        self.assertIsNone(err)
        self.assertEqual(exp_iso, "2027-01-05")

    async def test_p1_2_culture_window_excludes_workout_and_forwards_request(self) -> None:
        """P1-2: подбор досуга учитывает workout/meal блоки и понимает запрос на необычные выходные."""
        now_day = datetime.datetime(2026, 12, 4, 15, 0)  # 18:00 MSK
        today = local_date_str(now_day, "Europe/Moscow")
        await repo.replace_planned_agent_blocks(
            self.db,
            self.uid,
            today,
            [
                {
                    "start_time": "18:00",
                    "end_time": "20:00",
                    "duration_min": 120,
                    "block_kind": "workout",
                    "title": "Силовая в зале",
                },
                {
                    "start_time": "20:00",
                    "end_time": "21:00",
                    "duration_min": 60,
                    "block_kind": "meal",
                    "title": "Ужин",
                },
            ],
        )
        res = await day_agent_service.suggest_cultural_events(
            self.db,
            self.user,
            now_utc=now_day,
            user_request="посоветуй необычное мероприятие в Москве на эти выходные",
            llm_client_instance=_OfflineLLM(),
        )
        slot_hint = str(res.get("slot_hint") or "")
        # Should NOT offer 18:00-20:00 or 20:00-21:00 which are workout/meal
        self.assertNotIn("18:00", slot_hint)
        self.assertNotIn("19:00–21:00", slot_hint)
        self.assertTrue("выходн" in slot_hint.lower() or "суббот" in slot_hint.lower() or "воскрес" in slot_hint.lower() or "21:" in slot_hint)

    async def test_p1_3_vault_keeps_garantiya_in_title(self) -> None:
        """P1-3: /vault не откусывает слово 'Гарантия' из заголовка."""
        parsed = life_vault_service.parse_vault_input_offline(
            "гарантия на ноутбук лежит в папке Документы"
        )
        self.assertTrue(parsed["title"].lower().startswith("гарантия"))
        self.assertEqual(parsed["kind"], "warranty_sub")

    async def test_p1_4_meal_check_natural_confirm_cancel_and_night_caffeine(self) -> None:
        """P1-4: поздний кофеин даёт предупреждение, кнопка '✅ Съел(а)', 'ок, съел' коммитит, 'не буду' отменяет."""
        night_utc = datetime.datetime(2026, 12, 4, 21, 15)  # 00:15 MSK
        with patch("services.nutrition_web.lookup_food_nutrition", return_value=None):
            chk = await fitness_nutrition.evaluate_meal_check(
                self.db,
                self.user,
                "двойной эспрессо с круассаном",
                now_utc=night_utc,
                llm_client_instance=_OfflineLLM(),
            )
        self.assertTrue(chk.get("ok"))
        self.assertIn("кофеин", chk["advice_html"].lower())

        # Via inbox query -> creates 'check' row and renders "✅ Съел(а)"
        now_live = utc_now()
        with patch("services.nutrition_web.lookup_food_nutrition", return_value=None):
            out = await inbox_service.capture_and_process_text(
                self.db,
                self.user,
                chat_id=991901,
                message_id=504,
                text="думаю съесть 2 сырника, можно?",
                now_utc=now_live,
                llm_client_instance=_OfflineLLM(),
            )
        btns = [b.text for row in out.reply_markup.inline_keyboard for b in row]
        self.assertIn("✅ Съел(а)", btns)
        self.assertNotIn("🍽 Всё-таки съел(а)", btns)

        # Short chat reply "ок, съел" commits the latest meal_check
        msg_ok = _FakeMessage(991901, "Артём", text="ок, съел", message_id=505)
        await natural.natural_handler(msg_ok, self.db, _FakeState())
        self.assertEqual(len(msg_ok.answers), 1)
        self.assertIn("Записала", msg_ok.answers[0][0])
        meals = await repo.list_meal_logs(self.db, self.uid, local_date_str(now_live, "Europe/Moscow"))
        self.assertEqual(len(meals), 1)

        # New meal_check followed by "не буду" cancels cleanly without logging another meal
        with patch("services.nutrition_web.lookup_food_nutrition", return_value=None):
            await inbox_service.capture_and_process_text(
                self.db,
                self.user,
                chat_id=991901,
                message_id=506,
                text="думаю съесть банан, можно?",
                now_utc=now_live,
                llm_client_instance=_OfflineLLM(),
            )
        msg_no = _FakeMessage(991901, "Артём", text="не буду", message_id=507)
        await natural.natural_handler(msg_no, self.db, _FakeState())
        self.assertIn("не записываю", msg_no.answers[0][0].lower())
        meals_after = await repo.list_meal_logs(self.db, self.uid, local_date_str(now_live, "Europe/Moscow"))
        self.assertEqual(len(meals_after), 1)

    async def test_p1_5_offline_combo_split_and_burnout_support(self) -> None:
        """P1-5: офлайн-разбор делит комбо из 5 сущностей и ловит выгорание в support."""
        combo_text = (
            "завтра в 10:30 стоматолог, купить овсяное молоко и бананы, "
            "потратил 790 на кофе, напомни вечером выпить магний "
            "и ещё идея когда-нибудь поехать на Байкал"
        )
        res_combo = inbox_parser.parse_inbox_offline(
            combo_text, datetime.datetime(2026, 12, 4, 15, 0), "Europe/Moscow"
        )
        kinds = [it.kind for it in res_combo.items]
        titles = [it.title for it in res_combo.items]
        self.assertIn("calendar_event", kinds)
        self.assertGreaterEqual(kinds.count("shopping"), 2)
        self.assertTrue(any("молоко" in t.lower() for t in titles))
        self.assertTrue(any("банан" in t.lower() for t in titles))
        self.assertIn("expense", kinds)
        self.assertIn("reminder", kinds)
        self.assertIn("idea", kinds)

        res_sup = inbox_parser.parse_inbox_offline(
            "меня всё заебало и я не могу начать",
            datetime.datetime(2026, 12, 4, 15, 0),
            "Europe/Moscow",
        )
        self.assertEqual(res_sup.intent, "support")

    async def test_p2_duplicate_label_distinction_and_sleep_debt_unit(self) -> None:
        """P2: обновление существующей этикетки отличается от нового сохранения; долг сна имеет 'проп.'."""
        st = _FakeState()
        m1 = _FakeMessage(991901, "Артём", text="Батончик Bombbar, на 100 г 320 ккал б33 ж12 у8, порция 60 г")
        await nutrition.kbju_label_add_text(m1, st, self.db)
        self.assertIn("✅ Этикетка сохранена", m1.answers[0][0])

        m2 = _FakeMessage(991901, "Артём", text="Батончик Bombbar, на 100 г 340 ккал б35 ж12 у9, порция 60 г")
        await nutrition.kbju_label_add_text(m2, _FakeState(), self.db)
        self.assertIn("🔄 Обновила существующую этикетку", m2.answers[0][0])

        await repo.get_or_create_karma_state(self.db, self.uid)
        await self.db.execute(
            "UPDATE user_karma_state SET sleep_debt = 3 WHERE user_id = ?",
            (self.uid,),
        )
        await self.db.commit()
        mem = await context_builder.refresh_user_portrait_if_needed(
            self.db, self.user, now_utc=datetime.datetime(2026, 12, 4, 15, 0), force=True
        )
        self.assertIn("долг сна: 3 проп.", str(mem.get("portrait_text") or ""))


if __name__ == "__main__":
    unittest.main()
