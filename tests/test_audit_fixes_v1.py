"""Regression tests for all fixes from the 4-day production audit (Section 7 of docs/hidl-object-map.md)."""

from __future__ import annotations

import datetime
import json
import logging
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.types import Chat, Message, Update, User

from db.database import connect, init_db
from db import repositories as repo
from handlers import kitchen as kitchen_handler
from handlers import pulse as pulse_handler
from middlewares.telemetry import UpdateTelemetryMiddleware
from scheduler.reminder import ReminderScheduler
from services import inbox_service, kitchen_ai, pulse_service
from services.inbox_parser import (
    InboxParseResult,
    ParsedInboxItem,
    is_explicit_recipe_capture,
    is_sick_signal,
)
from utils.user import ensure_user


class _DummyBot:
    def __init__(self) -> None:
        self.id = 1
        self.sent_messages: list[dict] = []
        self.edited_messages: list[dict] = []
        self.edited_markups: list[dict] = []
        self.deleted_messages: list[dict] = []
        self.chat_actions: list[tuple[int, str]] = []
        self._seq = 100

    async def send_message(self, chat_id: int, text: str, reply_markup=None, **kwargs):
        self._seq += 1
        entry = {
            "message_id": self._seq,
            "chat_id": chat_id,
            "text": text,
            "reply_markup": reply_markup,
        }
        self.sent_messages.append(entry)
        return SimpleNamespace(message_id=self._seq, chat=SimpleNamespace(id=chat_id))

    async def edit_message_text(self, chat_id: int, message_id: int, text: str, reply_markup=None, **kwargs):
        self.edited_messages.append(
            {"chat_id": chat_id, "message_id": message_id, "text": text, "reply_markup": reply_markup}
        )

    async def edit_message_reply_markup(self, chat_id: int, message_id: int, reply_markup=None, **kwargs):
        self.edited_markups.append({"chat_id": chat_id, "message_id": message_id, "reply_markup": reply_markup})

    async def delete_message(self, chat_id: int, message_id: int, **kwargs):
        self.deleted_messages.append({"chat_id": chat_id, "message_id": message_id})

    async def send_chat_action(self, chat_id: int, action: str):
        self.chat_actions.append((chat_id, action))


class _DummyMessage:
    def __init__(self, chat_id: int = 12345, message_id: int = 55) -> None:
        self.chat = SimpleNamespace(id=chat_id)
        self.message_id = message_id
        self.edited: list[tuple[str, object]] = []

    async def edit_text(self, text: str, reply_markup=None, **kwargs):
        self.edited.append((text, reply_markup))


class _DummyCallback:
    def __init__(self, data: str, tg_id: int = 99001, name: str = "Артем") -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=tg_id, full_name=name)
        self.message = _DummyMessage(chat_id=tg_id, message_id=77)
        self.answers: list[tuple[str, bool]] = []
        self.bot = _DummyBot()

    async def answer(self, text: str = "", show_alert: bool = False):
        self.answers.append((text, show_alert))


class AuditFixesV1TestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self._tmp.close()
        self.db = await connect(f"sqlite:///{self._tmp.name}")
        await init_db(self.db)
        self.tg_id = 99001
        user_row = await ensure_user(self.db, self.tg_id, "Артем")
        self.uid = int(user_row["id"])
        await self.db.execute(
            "UPDATE users SET timezone = 'Europe/Moscow', pulse_enabled = 1, legacy_pings_enabled = 0, wake_up_time = '06:50', sleep_time = '23:30' WHERE id = ?",
            (self.uid,),
        )
        await self.db.commit()
        inbox_service.clear_dialog_history(self.uid)

    async def asyncTearDown(self) -> None:
        await self.db.close()
        try:
            os.unlink(self._tmp.name)
        except OSError:
            pass

    async def _user(self) -> dict:
        row = await repo.get_user(self.db, self.uid)
        return dict(row)

    async def test_1_sick_signal_offers_freeze_button_and_respects_negation_and_student(self) -> None:
        self.assertTrue(is_sick_signal("я заболел"))
        self.assertFalse(is_sick_signal("я не заболел, просто устал"))

        user = await self._user()
        outcome = await inbox_service.capture_and_process_text(
            self.db,
            user,
            chat_id=self.tg_id,
            message_id=1001,
            text="я заболел",
            now_utc=datetime.datetime(2026, 11, 30, 14, 31),
        )
        self.assertIn("Заморозить штрафы на 24ч", outcome.reply_text)
        cbs = [
            btn.callback_data
            for row in outcome.reply_markup.inline_keyboard
            for btn in row
        ]
        self.assertIn("pulse:sick:confirm", cbs)

        await self.db.execute("UPDATE users SET profile_mode = 'student' WHERE id = ?", (self.uid,))
        await self.db.commit()
        stu = await self._user()
        out_stu = await inbox_service.capture_and_process_text(
            self.db,
            stu,
            chat_id=self.tg_id,
            message_id=1002,
            text="я заболел",
            now_utc=datetime.datetime(2026, 11, 30, 14, 35),
        )
        cbs_stu = [
            btn.callback_data
            for row in out_stu.reply_markup.inline_keyboard
            for btn in row
        ]
        self.assertNotIn("pulse:sick:confirm", cbs_stu)

    async def test_2_explicit_recipe_capture_saves_to_user_recipes_and_supports_undo(self) -> None:
        lasagna_text = (
            'Запиши рецепт:\n'
            '"ВЕГАНСКАЯ ЛАЗАНЬЯ ЗА 40 МИНУТ: идеальный ужин после рабочей недели\n\n'
            'Ингредиенты для 3-4 порций:\n'
            '• 300 г растительного фарша;\n'
            '• 1 луковица;\n'
            '• 2 зубчика чеснока;\n'
            '• 350–400 г протёртых томатов или томатов в собственном соку;\n'
            '• 1 ст. л. томатной пасты;\n'
            '• 300 мл несладкого растительного молока;\n'
            '• 25 г муки;\n'
            '• 25 г растительного масла;\n'
            '• 100 г веганского сыра;\n'
            '• листы для лазаньи или тонкий лаваш;\n'
            '• соль, перец, орегано и базилик по вкусу.\n\n'
            'Приготовление:\n'
            '1. Мелко нарезаем лук и чеснок, обжариваем на сковороде.\n'
            '2. Добавляем томатную пасту, томаты, специи и тушим 7–10 минут.\n'
            '3. Готовим соус бешамель с растительным молоком.\n'
            'Отправляем в духовку при 180 °C на 20 минут."'
        )
        self.assertTrue(is_explicit_recipe_capture(lasagna_text))
        user = await self._user()

        with patch("services.inbox_service.analyze_inbox_text", side_effect=AssertionError("LLM must not run")):
            outcome = await inbox_service.capture_and_process_text(
                self.db,
                user,
                chat_id=self.tg_id,
                message_id=1010,
                text=lasagna_text,
                now_utc=datetime.datetime(2026, 11, 30, 19, 57),
            )

        self.assertFalse(outcome.used_llm)
        self.assertEqual(len(outcome.actions), 1)
        act = outcome.actions[0]
        self.assertEqual(act["item_kind"], "recipe_add")
        self.assertEqual(act["target_table"], "user_recipes")

        recipes = await repo.list_user_recipes(self.db, self.uid)
        self.assertEqual(len(recipes), 1)
        self.assertIn("лазанья", recipes[0]["title"].lower())
        self.assertEqual(recipes[0]["time_minutes"], 40)
        self.assertEqual(recipes[0]["base_servings"], 4)
        self.assertGreaterEqual(len(recipes[0]["ingredients"]), 10)
        self.assertGreaterEqual(len(recipes[0]["steps"]), 4)

        diary_rows = await repo.list_journal_entries(self.db, self.uid)
        self.assertEqual(len(diary_rows), 0)

        cbs = [b.callback_data for r in outcome.reply_markup.inline_keyboard for b in r]
        self.assertTrue(any(cb.startswith(f"kitchen:cook_view:{recipes[0]['id']}:") for cb in cbs))

        await inbox_service.undo_inbox_message(self.db, user, outcome.inbox_id)
        self.assertEqual(len(await repo.list_user_recipes(self.db, self.uid)), 0)

    async def test_3_pantry_add_merges_synonyms_prioritizes_weight_sets_category_and_undo_restores(self) -> None:
        carrot_id = await repo.create_pantry_item(self.db, self.uid, "Морковь", 275.0, "g", None, "овощи")
        bread_id = await repo.create_pantry_item(self.db, self.uid, "Хлеб цельнозерновой", 330.0, "g", None, "крупы")
        user = await self._user()

        fake_parsed = InboxParseResult(
            intent="capture",
            used_llm=True,
            items=[
                ParsedInboxItem(kind="pantry_add", title="Морковка", source_quote="600 г морковки", quantity=600, unit="грамм"),
                ParsedInboxItem(kind="pantry_add", title="Цельнозерновой хлеб", source_quote="хлеб 300 г", quantity=300, unit="г"),
                ParsedInboxItem(kind="pantry_add", title="Хурма", source_quote="4 штучки хурмы по массе это 1 килограмм 150 грамм", quantity=4, unit="шт"),
                ParsedInboxItem(kind="pantry_add", title="Соус для макарон с томатами", source_quote="2 банки соуса, обе банки по 260 грамм", quantity=2, unit="банки"),
                ParsedInboxItem(kind="pantry_add", title="Хумус с кедровыми орешками", source_quote="хумус 200 грамм", quantity=200, unit="грамм"),
            ],
        )
        with patch("services.inbox_service.analyze_inbox_text", AsyncMock(return_value=fake_parsed)):
            outcome = await inbox_service.capture_and_process_text(
                self.db,
                user,
                chat_id=self.tg_id,
                message_id=1020,
                text="добавил покупки",
                now_utc=datetime.datetime(2026, 11, 27, 11, 45),
            )

        items = {dict(r)["name"]: dict(r) for r in await repo.list_pantry_items(self.db, self.uid)}
        self.assertEqual(items["Морковь"]["id"], carrot_id)
        self.assertEqual(items["Морковь"]["amount"], 875.0)
        self.assertEqual(items["Морковь"]["category"], "овощи")

        self.assertEqual(items["Хлеб цельнозерновой"]["id"], bread_id)
        self.assertEqual(items["Хлеб цельнозерновой"]["amount"], 630.0)
        self.assertEqual(items["Хлеб цельнозерновой"]["category"], "крупы")

        self.assertEqual(items["Хурма"]["amount"], 1.15)
        self.assertEqual(items["Хурма"]["unit"], "kg")
        self.assertEqual(items["Хурма"]["category"], "фрукты")

        self.assertEqual(items["Соус для макарон с томатами"]["amount"], 520.0)
        self.assertEqual(items["Соус для макарон с томатами"]["unit"], "g")
        self.assertEqual(items["Соус для макарон с томатами"]["category"], "соусы/масла")

        self.assertEqual(items["Хумус с кедровыми орешками"]["unit"], "g")
        self.assertEqual(items["Хумус с кедровыми орешками"]["category"], "белок")

        # Undo restores previous balances instead of deleting pre-existing items
        await inbox_service.undo_inbox_message(self.db, user, outcome.inbox_id)
        after = {dict(r)["name"]: dict(r) for r in await repo.list_pantry_items(self.db, self.uid)}
        self.assertEqual(after["Морковь"]["amount"], 275.0)
        self.assertEqual(after["Хлеб цельнозерновой"]["amount"], 330.0)
        self.assertNotIn("Хурма", after)

    async def test_4_recipe_deduction_handles_spoons_without_quarter_gram_bug(self) -> None:
        await repo.create_pantry_item(self.db, self.uid, "Масло оливковое", 500.0, "ml", None, "соусы/масла")
        await repo.create_pantry_item(self.db, self.uid, "Хумус Шеф Перекрёсток", 300.0, "g", None, "белок")
        await repo.create_pantry_item(self.db, self.uid, "Авокадо Хасс", 620.0, "g", None, "фрукты")
        rec = await repo.upsert_user_recipe(
            self.db,
            self.uid,
            title="Тост с хумусом и авокадо",
            base_servings=1,
            time_minutes=10,
            ingredients=[
                {"name": "Масло оливковое", "qty": 1, "unit": "ст. л."},
                {"name": "Хумус", "qty": 2, "unit": "ст. л."},
                {"name": "Авокадо", "qty": 1, "unit": "шт"},
            ],
            steps=["Смешать"],
        )
        user = await self._user()
        res = await kitchen_ai.commit_cooked_recipe(
            self.db, user, rec["id"], servings=1, now_utc=datetime.datetime(2026, 12, 1, 10, 0)
        )
        self.assertTrue(res["ok"])
        items = {dict(r)["name"]: dict(r) for r in await repo.list_pantry_items(self.db, self.uid)}
        self.assertEqual(items["Масло оливковое"]["amount"], 485.0)
        self.assertEqual(items["Хумус Шеф Перекрёсток"]["amount"], 250.0)
        self.assertEqual(items["Авокадо Хасс"]["amount"], 490.0)

    async def test_5_cappuccino_matches_oat_milk_but_black_coffee_does_not(self) -> None:
        pantry = [
            {"id": 49, "name": "Напиток овсяный Nemoloko лайт 1.5%", "amount": 2.9, "unit": "l"},
            {"id": 31, "name": "Йогурт овсяный Nemoloko Груша", "amount": 260.0, "unit": "g"},
        ]
        m_cap = kitchen_ai.find_pantry_matches_for_meal_text(pantry, "400 мл капучино")
        self.assertEqual(len(m_cap), 1)
        self.assertEqual(m_cap[0]["pantry_id"], 49)
        self.assertAlmostEqual(m_cap[0]["deduct_qty"], 0.24, places=2)

        m_blk = kitchen_ai.find_pantry_matches_for_meal_text(pantry, "чёрный кофе американо")
        self.assertEqual(m_blk, [])

    def test_6_savory_oatmeal_and_legume_booster_selection(self) -> None:
        savory_oat = {
            "title": "Несладкая овсянка с шампиньонами и соевым соусом",
            "ingredients": [{"name": "овсяные хлопья"}, {"name": "шампиньоны"}, {"name": "соевый соус"}],
        }
        self.assertFalse(kitchen_ai._is_sweet_breakfast(savory_oat))

        pantry = [
            {"name": "Арахисовая паста без сахара", "unit": "g"},
            {"name": "Тофу", "unit": "kg"},
            {"name": "Нут консервированный", "unit": "g"},
            {"name": "Фрикадельки растительные HI Hiballs", "unit": "g"},
        ]
        b_oat = kitchen_ai._pick_pantry_protein_booster(
            pantry,
            meal_slot="breakfast",
            recipe=savory_oat,
            meal_profile="vegan",
            used_boosters=set(),
            max_kcal=400,
        )
        self.assertIsNotNone(b_oat)
        self.assertEqual(b_oat["key"], "tofu")

        taco_rec = {
            "title": "Тёплые тако с фасолью",
            "ingredients": [{"name": "тортильи"}, {"name": "фасоль красная"}, {"name": "кукуруза"}],
        }
        b_taco = kitchen_ai._pick_pantry_protein_booster(
            pantry,
            meal_slot="lunch",
            recipe=taco_rec,
            meal_profile="vegan",
            used_boosters=set(),
            max_kcal=400,
        )
        self.assertIsNotNone(b_taco)
        self.assertEqual(b_taco["key"], "tofu")

    def test_7_legacy_pings_inactive_when_only_pulse_disabled(self) -> None:
        self.assertFalse(ReminderScheduler._legacy_pings_active({"pulse_enabled": 0, "legacy_pings_enabled": 0}))
        self.assertTrue(ReminderScheduler._legacy_pings_active({"pulse_enabled": 0, "legacy_pings_enabled": 1}))

    async def test_8_pulse_midnight_bedtime_ignore_cap_recovery_and_calendar_wake(self) -> None:
        bot = _DummyBot()
        user = await self._user()

        # 1) Bedtime ignored after midnight logs karma on yesterday's local_date and stays silent
        b_chk = await repo.upsert_pulse_checkin(
            self.db,
            self.uid,
            "2026-11-30",
            "bedtime",
            "sleep",
            "2026-11-30T20:15:00",
            "2026-11-30T21:11:00",
            status="pending",
        )
        await repo.update_pulse_checkin(self.db, b_chk["id"], ping_count=3)
        await pulse_service.process_pulse_tick(
            self.db, bot, now_utc=datetime.datetime(2026, 11, 30, 21, 12)  # 00:12 MSK 2026-12-01
        )
        ev_rows = [dict(r) for r in await repo.list_karma_events(self.db, self.uid, limit=5)]
        self.assertEqual(ev_rows[0]["local_date"], "2026-11-30")
        self.assertEqual(ev_rows[0]["delta"], -10)
        self.assertFalse(any("Отбой" in m["text"] and "пропущен" in m["text"] for m in bot.sent_messages))

        # 2) Anti-death-spiral cap: 2 ignored slots on 2026-11-30 -> 3rd goes to skipped without penalty
        l_chk = await repo.upsert_pulse_checkin(
            self.db, self.uid, "2026-11-30", "lunch", "food",
            "2026-11-30T09:30:00", "2026-11-30T10:30:00", status="ignored",
        )
        await repo.update_pulse_checkin(self.db, l_chk["id"], ping_count=3)
        d_chk = await repo.upsert_pulse_checkin(
            self.db, self.uid, "2026-11-30", "dinner", "food",
            "2026-11-30T17:30:00", "2026-11-30T18:30:00", status="pending",
        )
        await repo.update_pulse_checkin(self.db, d_chk["id"], ping_count=3)
        bot.sent_messages.clear()
        await pulse_service.process_pulse_tick(
            self.db, bot, now_utc=datetime.datetime(2026, 11, 30, 18, 35)
        )
        after_d = await repo.get_pulse_checkin_by_id(self.db, d_chk["id"])
        self.assertEqual(after_d["status"], "skipped")
        state_now = await repo.get_or_create_karma_state(self.db, self.uid)
        self.assertEqual(state_now["score"], 60)

        # 3) Recovery bonus when score < 35 (+3 extra points, -2 debt)
        await repo.update_karma_state(self.db, self.uid, score=0, food_debt=8)
        w_chk = await repo.upsert_pulse_checkin(
            self.db, self.uid, "2026-12-01", "lunch", "food",
            "2026-12-01T09:30:00", "2026-12-01T09:30:00", status="pending",
        )
        await repo.update_pulse_checkin(self.db, w_chk["id"], ping_count=1)
        c_res = await pulse_service.complete_checkin(
            self.db, await self._user(), w_chk["id"], now_utc=datetime.datetime(2026, 12, 1, 9, 40)
        )
        self.assertEqual(c_res["karma"]["delta"], 6)
        self.assertEqual(c_res["karma"]["score_after"], 6)
        self.assertEqual(c_res["karma"]["state"]["food_debt"], 6)

        # 4) Wake deferred during busy calendar event
        await self.db.execute(
            """
            INSERT INTO calendar_events (user_id, source, external_uid, event_date, start_time, end_time, is_all_day, title, is_busy, updated_at)
            VALUES (?, 'google', 'ev1', '2026-12-01', '08:00', '09:00', 0, 'Урок Андрей', 1, '2026-12-01T04:00:00')
            """,
            (self.uid,),
        )
        await self.db.commit()
        wake_chk = await repo.upsert_pulse_checkin(
            self.db, self.uid, "2026-12-01", "wake", "sleep",
            "2026-12-01T03:50:00", "2026-12-01T04:55:00", status="pending",
        )
        bot.sent_messages.clear()
        await pulse_service.process_pulse_tick(
            self.db, bot, now_utc=datetime.datetime(2026, 12, 1, 5, 5)  # 08:05 MSK during lesson
        )
        wake_after = await repo.get_pulse_checkin_by_id(self.db, wake_chk["id"])
        self.assertEqual(wake_after["next_ping_at_utc"], "2026-12-01T06:05:00")
        self.assertEqual(len(bot.sent_messages), 0)

    async def test_9_pulse_done_1tap_plan_log_and_pantry_clean_expired(self) -> None:
        now_utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        today_local = (now_utc + datetime.timedelta(hours=3)).date().isoformat()
        rec = await repo.upsert_user_recipe(
            self.db,
            self.uid,
            title="Быстрое чили с фасолью",
            base_servings=1,
            time_minutes=15,
            ingredients=[{"name": "фасоль", "qty": 250, "unit": "g"}],
            steps=["Прогреть"],
            nutrition={"kcal": 410, "protein_g": 22, "fat_g": 8, "carbs_g": 55},
        )
        plan_row = await repo.upsert_meal_plan_slot(
            self.db,
            self.uid,
            today_local,
            "lunch",
            recipe_id=rec["id"],
            title=rec["title"],
            time_minutes=15,
            ingredients=rec["ingredients"],
            status="planned",
        )
        chk = await repo.upsert_pulse_checkin(
            self.db,
            self.uid,
            today_local,
            "lunch",
            "food",
            now_utc.isoformat(),
            now_utc.isoformat(),
            status="pending",
        )
        await repo.update_pulse_checkin(self.db, chk["id"], ping_count=1)
        cb_done = _DummyCallback(f"pulse:done:{chk['id']}", tg_id=self.tg_id)
        await pulse_handler.cb_pulse_done(cb_done, self.db)
        text, kb = cb_done.message.edited[-1]
        cbs = [b.callback_data for r in kb.inline_keyboard for b in r]
        self.assertIn(f"pulse:log_plan:{plan_row['id']}", cbs)

        cb_log = _DummyCallback(f"pulse:log_plan:{plan_row['id']}", tg_id=self.tg_id)
        await pulse_handler.cb_pulse_log_plan(cb_log, self.db)
        await pulse_handler.cb_pulse_log_plan(cb_log, self.db)  # idempotent 2nd tap
        logs = [dict(r) for r in await repo.list_meal_logs(self.db, self.uid, today_local)]
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["kcal"], 410.0)
        slots_after = await repo.get_meal_plan_for_date(self.db, self.uid, today_local)
        self.assertEqual(slots_after[0]["status"], "cooked")

        # Expired cleanup removes only expires_at < today
        yesterday = ((now_utc + datetime.timedelta(hours=3)).date() - datetime.timedelta(days=1)).isoformat()
        next_week = ((now_utc + datetime.timedelta(hours=3)).date() + datetime.timedelta(days=7)).isoformat()
        await repo.create_pantry_item(self.db, self.uid, "Старый шпинат", 100, "g", yesterday, "овощи")
        await repo.create_pantry_item(self.db, self.uid, "Свежие яблоки", 500, "g", next_week, "фрукты")
        cb_clean = _DummyCallback("pantry:clean_expired", tg_id=self.tg_id)
        await kitchen_handler.fridge_clean_expired(cb_clean, self.db)
        names = [dict(r)["name"] for r in await repo.list_pantry_items(self.db, self.uid)]
        self.assertNotIn("Старый шпинат", names)
        self.assertIn("Свежие яблоки", names)

    async def test_10_scheduler_outbox_precheck_and_telemetry_privacy(self) -> None:
        sched = ReminderScheduler(_DummyBot(), self.db)
        self.assertEqual(sched.scheduler._job_defaults.get("misfire_grace_time"), 120)
        with patch("db.database.independent_connection", side_effect=AssertionError("Must not open writer")):
            self.assertEqual(await sched._tick_desk_outbox(), 0)

        mw = UpdateTelemetryMiddleware()
        msg = Message(
            message_id=12,
            date=datetime.datetime.now(datetime.timezone.utc),
            chat=Chat(id=self.tg_id, type="private"),
            from_user=User(id=self.tg_id, is_bot=False, first_name="Fodder"),
            text="/start desk_SECRET_TOKEN_XYZ личный текст",
        )
        upd = Update(update_id=777, message=msg)

        async def _ok_handler(event, data):
            return "done"

        with self.assertLogs("hidl.telemetry", level=logging.INFO) as captured:
            out = await mw(_ok_handler, upd, {})
        self.assertEqual(out, "done")
        joined = "\n".join(captured.output)
        self.assertIn("upd=777", joined)
        self.assertIn("kind=cmd:/start", joined)
        self.assertNotIn("SECRET_TOKEN", joined)
        self.assertNotIn("личный текст", joined)
