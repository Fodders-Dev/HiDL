"""Regression tests for Challenger Shard 1 (NL, STT vocab, dialog continuity, student isolation)."""

from __future__ import annotations

import datetime
import unittest

import aiosqlite

from db import repositories as repo
from db.database import init_db
from llm_client import LLMClient
from services import context_builder, inbox_parser, inbox_service
from utils.profile import get_disabled_pulse_slots
from utils.user import ensure_user


class _OfflineLLM(LLMClient):
    def is_configured(self) -> bool:
        return False


class ChallengerShard1Regressions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)

        self.tg_id = 88101
        self.user = dict(await ensure_user(self.db, self.tg_id, "Challenger"))
        self.uid = int(self.user["id"])
        await repo.update_user_timezone(self.db, self.uid, "Europe/Moscow")
        await repo.upsert_wellness(
            self.db,
            self.uid,
            meal_profile="vegan",
            meal_times="12:30,20:30",
        )
        self.user = dict(await repo.get_user(self.db, self.uid))
        self.now = datetime.datetime(2026, 12, 13, 10, 0, 0)
        inbox_service.clear_dialog_history()

    async def asyncTearDown(self) -> None:
        inbox_service.clear_dialog_history()

    async def test_multiclause_period_after_time_without_prep_and_undo_activity(self) -> None:
        # 1. Period directly after HH:MM ("20:00. Работа офис...") must still split clauses
        out1 = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=self.tg_id,
            message_id=101,
            text="Ужин в 20:00. Работа офис, сидячая. Не обедаю.",
            now_utc=self.now,
            llm_client_instance=_OfflineLLM(),
        )
        self.assertEqual(out1.status, "processed")
        u1 = dict(await repo.get_user(self.db, self.uid))
        w1 = dict(await repo.get_wellness(self.db, self.uid))
        self.assertIn("lunch", get_disabled_pulse_slots(u1))
        self.assertEqual(w1["meal_times"], "12:30,20:00")
        self.assertEqual(w1["meal_profile"], "vegan")
        self.assertEqual(u1.get("activity_level"), "sedentary")
        self.assertEqual(await repo.list_journal_entries(self.db, self.uid, entry_type="diary"), [])

        # Undo when initial activity_level was unset (None/"") must clear activity_level back,
        # and when it was 'light' must restore 'light'.
        await inbox_service.undo_inbox_message(self.db, self.user, out1.inbox_id)
        u1_undo = dict(await repo.get_user(self.db, self.uid))
        self.assertEqual(u1_undo.get("activity_level"), "light")
        self.assertNotIn("lunch", get_disabled_pulse_slots(u1_undo))

        await self.db.execute("UPDATE users SET activity_level = NULL WHERE id = ?", (self.uid,))
        await self.db.commit()
        self.user = dict(await repo.get_user(self.db, self.uid))
        out_null_act = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=self.tg_id,
            message_id=1011,
            text="Работа офис, сидячая.",
            now_utc=self.now,
            llm_client_instance=_OfflineLLM(),
        )
        self.assertEqual(dict(await repo.get_user(self.db, self.uid)).get("activity_level"), "sedentary")
        await inbox_service.undo_inbox_message(self.db, self.user, out_null_act.inbox_id)
        self.assertFalse(dict(await repo.get_user(self.db, self.uid)).get("activity_level"))

        # 2. "завтрак 9:00" without preposition "в" must update meal_times without diary entry
        self.user = dict(await repo.get_user(self.db, self.uid))
        out2 = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=self.tg_id,
            message_id=102,
            text="завтрак 9:00",
            now_utc=self.now,
            llm_client_instance=_OfflineLLM(),
        )
        self.assertEqual(out2.status, "processed")
        w2 = dict(await repo.get_wellness(self.db, self.uid))
        self.assertEqual(w2["meal_times"], "09:00,12:30,20:30")
        self.assertEqual(w2["meal_profile"], "vegan")
        self.assertEqual(await repo.list_journal_entries(self.db, self.uid, entry_type="diary"), [])

        # 3. Comma-separated multi-clause with "работа из дома"
        out3 = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=self.tg_id,
            message_id=103,
            text="в обед не ем, ужин 20:30, работа из дома",
            now_utc=self.now,
            llm_client_instance=_OfflineLLM(),
        )
        self.assertEqual(out3.status, "processed")
        u3 = dict(await repo.get_user(self.db, self.uid))
        w3 = dict(await repo.get_wellness(self.db, self.uid))
        self.assertIn("lunch", get_disabled_pulse_slots(u3))
        self.assertEqual(w3["meal_times"], "09:00,12:30,20:30")
        self.assertEqual(u3.get("activity_level"), "sedentary")
        self.assertEqual(await repo.list_journal_entries(self.db, self.uid, entry_type="diary"), [])

    async def test_phonetic_vocab_no_false_match_on_common_short_words(self) -> None:
        vocab = ["Нут", "Сок", "Мак", "Лён", "Сом", "Соя"]
        fixed, _ = inbox_parser.normalize_text_with_vocab("пообедал пловом из мута", vocab)
        self.assertEqual(fixed, "пообедал пловом из нута")

        for safe_phrase in (
            "там нет соли",
            "я не мок под дождем",
            "сам поел",
            "зоя пришла",
        ):
            norm, reps = inbox_parser.normalize_text_with_vocab(safe_phrase, vocab)
            self.assertEqual(norm, safe_phrase, f"Unexpected false-match replacement: {reps}")

    async def test_dialog_negative_reply_after_restart_not_dumped_to_diary(self) -> None:
        await repo.save_dialog_history(
            self.db,
            self.uid,
            [
                {"role": "user", "text": "Алкоголем можно?", "ts": self.now.isoformat(), "meta": {}},
                {
                    "role": "assistant",
                    "text": "Если выбираешь изредка, что именно предпочитаешь?",
                    "ts": self.now.isoformat(),
                    "meta": {"query_type": "advice", "open_question": True},
                },
            ],
        )
        inbox_service.clear_dialog_history()
        out_no = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=self.tg_id,
            message_id=201,
            text="нет",
            now_utc=self.now + datetime.timedelta(minutes=2),
            llm_client_instance=_OfflineLLM(),
        )
        self.assertIn(out_no.status, {"answered", "replied"})
        self.assertEqual(await repo.list_journal_entries(self.db, self.uid, entry_type="diary"), [])

    async def test_student_mode_context_and_inbox_isolation(self) -> None:
        await self.db.execute("UPDATE users SET profile_mode = 'student' WHERE id = ?", (self.uid,))
        await self.db.commit()
        await repo.create_pantry_item(self.db, self.uid, "Секретный тофу", 1.0, "шт", "2026-12-01", "белок")
        await repo.insert_karma_event(self.db, self.uid, "2026-12-13", "food", "checkin_ignored", -5, 60, "Игнор обеда")
        await repo.insert_karma_event(self.db, self.uid, "2026-12-12", "food", "checkin_ignored", -5, 55, "Игнор обеда")
        await repo.update_karma_state(
            self.db, self.uid, score=55, food_debt=2, last_event_summary="Игнор обеда (-5)"
        )
        student = dict(await repo.get_user(self.db, self.uid))

        snap = await context_builder.build_user_day_snapshot(self.db, student, now_utc=self.now)
        ctx_txt = context_builder.format_context_for_llm(snap)
        self.assertNotIn("холодильник", ctx_txt.lower())
        self.assertNotIn("веган", ctx_txt.lower())
        self.assertNotIn("Последнее событие кармы", ctx_txt)

        out_exp = await inbox_service.capture_and_process_text(
            self.db,
            student,
            chat_id=self.tg_id,
            message_id=301,
            text="молоко сделано 10.12, 5 суток",
            now_utc=self.now,
            llm_client_instance=_OfflineLLM(),
        )
        self.assertNotIn("холодильник", out_exp.reply_text.lower())
        self.assertEqual([a["item_kind"] for a in out_exp.actions], ["diary"])


if __name__ == "__main__":
    unittest.main()
