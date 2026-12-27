"""Sprint 28 regression tests: warm soul, memory, chat-to-config, quiet spam & calm UX."""

from __future__ import annotations

import datetime
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiosqlite

from db import repositories as repo
from db.database import init_db
from handlers import day_agent, help_now, menu, settings
from scheduler.reminder import ReminderScheduler
from services import (
    advice_service,
    context_builder,
    day_agent_service,
    inbox_parser,
    inbox_service,
    karma_service,
    pulse_service,
    weekly_review_service,
)
from utils.user import ensure_user
from utils.time import local_date_str
from utils.tone import tone_label, tone_message


class _FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append({"chat_id": chat_id, "text": text, **kwargs})
        return SimpleNamespace(message_id=len(self.sent) + 100)


class _FakeMessage:
    def __init__(self, tg_id: int, full_name: str = "Тест", text: str = "") -> None:
        self.from_user = SimpleNamespace(id=tg_id, full_name=full_name)
        self.chat = SimpleNamespace(id=tg_id)
        self.text = text
        self.bot = _FakeBot()
        self.edited: list[dict] = []
        self.answered: list[dict] = []

    async def edit_text(self, text: str, **kwargs):
        self.edited.append({"text": text, **kwargs})
        return self

    async def answer(self, text: str, **kwargs):
        self.answered.append({"text": text, **kwargs})
        return self


class _FakeCallback:
    def __init__(self, data: str, tg_id: int, full_name: str = "Тест") -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=tg_id, full_name=full_name)
        self.message = _FakeMessage(tg_id, full_name)
        self.answers: list[dict] = []

    async def answer(self, text: str = "", **kwargs):
        self.answers.append({"text": text, **kwargs})

    def model_copy(self, update: dict | None = None):
        upd = update or {}
        cb = _FakeCallback(upd.get("data", self.data), self.from_user.id, self.from_user.full_name)
        cb.message = self.message
        return cb


class _FakeFSM:
    def __init__(self) -> None:
        self.state = None
        self.data: dict = {}

    async def clear(self) -> None:
        self.state = None
        self.data = {}

    async def set_state(self, st) -> None:
        self.state = st

    async def get_data(self) -> dict:
        return dict(self.data)

    async def update_data(self, **kwargs) -> None:
        self.data.update(kwargs)


class Sprint28SoulAndCalmTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.db.row_factory = aiosqlite.Row
        await init_db(self.db)
        self.addAsyncCleanup(self.db.close)
        advice_service.clear_recent_advice_history()

        self.user = dict(await ensure_user(self.db, 280001, "Артём"))
        self.uid = int(self.user["id"])
        self.partner = dict(await ensure_user(self.db, 280002, "Наталья"))
        self.partner_id = int(self.partner["id"])

    def test_no_all_caps_shaming_in_pulse_and_karma(self) -> None:
        banned = (
            "ТРЕТИЙ СИГНАЛ",
            "ПОСЛЕДНЕЕ ПРЕДУПРЕЖДЕНИЕ",
            "НОЧНАЯ ТРЕВОГА",
            "ПОПАЛСЯ!",
            "Я это запомнила",
            "РЕЖИМ НА ДНЕ",
            "ХВАТИТ ПРОСЫПАТЬ",
            "Хватит откладывать",
            "Строгая мама",
            "ты снова забиваешь на еду",
            "Главный провал",
        )
        for mode in karma_service.KARMA_MODES:
            for b in banned:
                self.assertNotIn(b, mode["label"])
                self.assertNotIn(b, mode["desc"])

        for score in (10, 35, 70, 90):
            karma_state = {
                "score": score,
                "sleep_debt": 3,
                "food_debt": 2,
                "tasks_debt": 2,
                "last_event_summary": "Игнор 3/3 обеда (-6)",
            }
            for slot_key in ("wake", "breakfast", "lunch", "afternoon", "dinner", "winddown", "bedtime"):
                for level in (1, 2, 3):
                    for tone in ("soft", "neutral", "pushy"):
                        checkin = {"id": 1, "slot_key": slot_key, "domain": "sleep", "meta_json": "{}"}
                        text, _kb = pulse_service.build_pulse_message(
                            checkin,
                            karma_state,
                            level=level,
                            is_snooze_reminder=False,
                            context={},
                            user=self.user,
                            wellness={"tone": tone},
                        )
                        for b in banned:
                            self.assertNotIn(b, text, f"Found {b!r} in {slot_key} L{level} s={score} t={tone}")
                        # Wake card must not drag unrelated lunch ignore summary
                        if slot_key == "wake":
                            self.assertNotIn("Игнор 3/3 обеда", text)

        # tone_message no longer appends robotic guilt filler
        self.assertEqual(tone_message("soft", "Поддержать проект"), "Поддержать проект")
        self.assertEqual(tone_label("soft"), "Бережный")
        self.assertEqual(tone_label("neutral"), "Ровный")
        self.assertEqual(tone_label("pushy"), "Прямой")

    async def test_affirm_mode_off_silences_tick_affirmations(self) -> None:
        now = datetime.datetime(2026, 12, 27, 9, 0)
        await repo.upsert_wellness(
            self.db,
            self.uid,
            affirm_enabled=1,
            affirm_mode="off",
            affirm_hours=json.dumps([9]),
        )
        bot = _FakeBot()
        sched = ReminderScheduler(bot, self.db)
        with patch("scheduler.reminder.utc_now", return_value=now):
            await sched._tick_affirmations()
        self.assertEqual(len(bot.sent), 0)

    async def test_set_tone_and_meal_profile_callbacks(self) -> None:
        fsm = _FakeFSM()
        cb_open = _FakeCallback("set:tone", self.user["telegram_id"], "Артём")
        await menu.settings_callbacks(cb_open, self.db, fsm)
        self.assertTrue(cb_open.message.edited)
        self.assertIn("Тон общения", cb_open.message.edited[-1]["text"])

        cb_set = _FakeCallback("settings:tone:soft", self.user["telegram_id"], "Артём")
        await settings.settings_tone_set_cb(cb_set, self.db)
        w = await repo.get_wellness(self.db, self.uid)
        self.assertEqual(dict(w)["tone"], "soft")
        self.assertIn("Бережный", cb_set.answers[-1]["text"])

        await repo.upsert_wellness(self.db, self.uid, meal_profile="vegan")
        cb_mp = _FakeCallback("settings:meal_profile:omnivore", self.user["telegram_id"], "Артём")
        await settings.settings_meal_profile_direct(cb_mp, fsm, self.db)
        w2 = await repo.get_wellness(self.db, self.uid)
        self.assertEqual(dict(w2)["meal_profile"], "omnivore")

        # Confirm settings:affirm:set:off syncs affirm_enabled=0
        cb_aff_off = _FakeCallback("settings:affirm:set:off", self.user["telegram_id"], "Артём")
        await settings.settings_affirm_mode(cb_aff_off, self.db)
        w3 = await repo.get_wellness(self.db, self.uid)
        self.assertEqual(dict(w3)["affirm_mode"], "off")
        self.assertEqual(dict(w3)["affirm_enabled"], 0)

    async def test_help_now_ack_returns_warm_confirmation(self) -> None:
        cb = _FakeCallback("help:ack", self.user["telegram_id"], "Артём")
        await help_now.help_now_ack(cb)
        self.assertTrue(cb.message.edited)
        self.assertIn("достаточно", cb.message.edited[-1]["text"])
        self.assertTrue(cb.answers)

    async def test_evening_empty_day_not_contradictory(self) -> None:
        now = datetime.datetime(2026, 12, 27, 18, 0)
        text, _kb = await day_agent.render_evening_review_view(self.db, self.user, now_utc=now)
        self.assertNotIn("Все задачи дня закрыты", text)
        self.assertIn("не было", text)

    async def test_weekly_review_uses_only_owners_journal_text(self) -> None:
        now = datetime.datetime(2026, 12, 27, 18, 0)
        today = local_date_str(now, "UTC")
        await repo.create_journal_entry(
            self.db,
            user_id=self.uid,
            entry_type="diary",
            entry_date=today,
            source="text",
            user_text="Мой личный текст про усталость и поиск спокойствия в декабре",
            title="Личная запись Артёма",
        )
        await repo.create_journal_entry(
            self.db,
            user_id=self.partner_id,
            entry_type="diary",
            entry_date=today,
            source="text",
            user_text="СЕКРЕТНЫЙ_ТЕКСТ_ПАРТНЁРА_НЕ_УТЕКАТЬ",
            title="Секрет партнёра",
        )
        captured_payloads: list[dict] = []

        async def _fake_llm(_client, facts: dict):
            captured_payloads.append(facts)
            return {
                "headline": "Тёплая спокойная неделя",
                "wins": ["Честно заметил усталость"],
                "friction": [],
                "next_week": ["Выбрать один мягкий шаг"],
            }

        with patch("services.weekly_review_service._synthesize_weekly_insights_llm", side_effect=_fake_llm):
            await weekly_review_service.build_weekly_review(self.db, self.user, now_utc=now)

        self.assertEqual(len(captured_payloads), 1)
        snips = json.dumps(captured_payloads[0].get("journal_snippets", []), ensure_ascii=False)
        self.assertIn("усталость и поиск спокойствия", snips)
        self.assertNotIn("СЕКРЕТНЫЙ_ТЕКСТ_ПАРТНЁРА", snips)

    async def test_inbox_parser_no_greeting_hijack_with_llm_and_meal_profile_signal(self) -> None:
        self.assertTrue(inbox_parser.is_meal_profile_change_signal("Я больше не веган"))
        self.assertTrue(inbox_parser.is_meal_profile_change_signal("забил на веганство, ем мясо"))
        self.assertFalse(inbox_parser.is_meal_profile_change_signal("я не ем мясо"))
        self.assertFalse(inbox_parser.is_meal_profile_change_signal("а ты веган?"))

        fake_client = SimpleNamespace(
            is_configured=lambda: True,
            complete_json=AsyncMock(
                return_value=SimpleNamespace(
                    ok=True,
                    data={
                        "intent": "chat",
                        "reply": "Привет! Как ты сегодня спал и с каким настроением встал?",
                        "query_type": "none",
                        "query_term": "",
                        "items": [],
                    },
                    error="",
                    provider="fake",
                    model="fake",
                    text="{}",
                )
            ),
        )
        parsed = await inbox_parser.analyze_inbox_text(
            "привет",
            datetime.datetime(2026, 12, 27, 9, 0),
            "Europe/Moscow",
            llm_client_instance=fake_client,
        )
        fake_client.complete_json.assert_awaited()
        self.assertTrue(parsed.used_llm)
        self.assertIn("Как ты сегодня", parsed.reply_text)

        # Button attached for meal profile change signal (non-student vegan user)
        await repo.upsert_wellness(self.db, self.uid, meal_profile="vegan")
        user_with_vegan = dict(self.user)
        user_with_vegan["meal_profile"] = "vegan"
        kb = inbox_service.build_inbox_keyboard(
            inbox_id=1,
            actions=[],
            raw_text="Я больше не веган, ем всё",
            user=user_with_vegan,
        )
        cb_data = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("settings:meal_profile:omnivore", cb_data)

    async def test_advice_rotation_across_calls_without_exclude_ids(self) -> None:
        now = datetime.datetime(2026, 12, 27, 8, 0)
        no_llm = SimpleNamespace(is_configured=lambda: False)
        _t1, meta1 = await advice_service.build_situational_advice_reply(
            self.db, self.user, "", llm_client_instance=no_llm, now_utc=now
        )
        _t2, meta2 = await advice_service.build_situational_advice_reply(
            self.db, self.user, "", llm_client_instance=no_llm, now_utc=now
        )
        self.assertNotEqual(meta1["card"]["id"], meta2["card"]["id"])


if __name__ == "__main__":
    unittest.main()
