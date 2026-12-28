"""Sprint 29 regression tests: 24h dialog continuity, cumulative portrait, warm wake & clean shutdown."""

from __future__ import annotations

import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiosqlite

import main as bot_main
from db import repositories as repo
from db.database import init_db
from keyboards.common import more_menu_expanded_keyboard, more_menu_keyboard
from services import context_builder, inbox_parser, inbox_service, pulse_service, weekly_review_service
from utils.time import local_date_str
from utils.user import ensure_user


class Sprint29LivingMemoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.db.row_factory = aiosqlite.Row
        await init_db(self.db)
        self.addAsyncCleanup(self.db.close)

        self.user = dict(await ensure_user(self.db, 290001, "Артём"))
        self.uid = int(self.user["id"])
        self.partner = dict(await ensure_user(self.db, 290002, "Наталья"))
        self.partner_id = int(self.partner["id"])

    def test_dialog_ttl_24h_and_shortcut_gated_at_20m(self) -> None:
        self.assertEqual(inbox_service._DIALOG_TTL_SEC, 24 * 3600)
        self.assertEqual(inbox_parser._SHORTCUT_TTL_SEC, 20 * 60)

        now = datetime.datetime(2026, 12, 28, 20, 0)
        fresh_ctx = [
            {
                "role": "assistant",
                "text": "Вот варианты ужина",
                "meta": {"query_type": "food"},
                "ts": (now - datetime.timedelta(minutes=10)).isoformat(),
            }
        ]
        stale_ctx = [
            {
                "role": "assistant",
                "text": "Вот варианты ужина",
                "meta": {"query_type": "food"},
                "ts": (now - datetime.timedelta(hours=3)).isoformat(),
            }
        ]
        self.assertEqual(inbox_parser._latest_assistant_query_type(fresh_ctx, now_utc=now), "food")
        self.assertIsNone(inbox_parser._latest_assistant_query_type(stale_ctx, now_utc=now))

    async def test_cumulative_portrait_fold_fallback_and_student_isolation(self) -> None:
        now = datetime.datetime(2026, 12, 28, 18, 0)
        today = local_date_str(now, "UTC")

        prior = (
            "Что важно:\n• Спокойный ритм без сравнения себя с другими.\n"
            "Паттерны (силы и триггеры):\n• Выдыхается после плохого сна.\n"
            "Открытые нити:\n• Как перестать грызть себя за тихие дни?"
        )
        await repo.update_profile_memory(
            self.db,
            self.uid,
            portrait_text=prior,
            patterns_json="[]",
            last_refreshed_at=(now - datetime.timedelta(days=2)).isoformat(),
            events_seen_count=0,
        )
        await repo.create_journal_entry(
            self.db,
            user_id=self.uid,
            entry_type="diary",
            entry_date=today,
            source="text",
            user_text="Сегодня впервые за неделю гулял без наушников и стало легче",
            title="Прогулка",
        )
        await repo.create_journal_entry(
            self.db,
            user_id=self.partner_id,
            entry_type="diary",
            entry_date=today,
            source="text",
            user_text="СЕКРЕТ_ПАРТНЁРА_НЕ_ПОПАДАТЬ_В_ПОРТРЕТ",
            title="Секрет",
        )

        # 1. Mocked LLM folds prior portrait + owner's new journal entry (never partner!)
        captured_prompts: list[str] = []

        async def _fake_complete_text(_sys: str, usr: str, **_kw):
            captured_prompts.append(usr)
            return SimpleNamespace(
                ok=True,
                text=(
                    "Что важно:\n• Спокойный ритм и тихие прогулки без наушников.\n"
                    "Паттерны (силы и триггеры):\n• Прогулка возвращает ясность после напряжённой недели.\n"
                    "Открытые нити:\n• Как перестать грызть себя за тихие дни?\n• Помогла ли тишина без наушников вечером?"
                ),
            )

        fake_llm = SimpleNamespace(is_configured=lambda: True, complete_text=_fake_complete_text)
        mem = await context_builder.refresh_user_portrait_if_needed(
            self.db, self.user, now_utc=now, force=True, use_llm=True, llm_client_instance=fake_llm
        )
        self.assertEqual(len(captured_prompts), 1)
        self.assertIn("гулял без наушников", captured_prompts[0])
        self.assertNotIn("СЕКРЕТ_ПАРТНЁРА", captured_prompts[0])
        self.assertIn("Что важно:", mem["portrait_text"])
        self.assertIn("Открытые нити:", mem["portrait_text"])
        self.assertEqual(
            context_builder.extract_open_thread(mem["portrait_text"]),
            "Как перестать грызть себя за тихие дни?",
        )

        # 2. Offline fallback preserves previous «Открытые нити:» instead of wiping them
        no_llm = SimpleNamespace(is_configured=lambda: False)
        mem_offline = await context_builder.refresh_user_portrait_if_needed(
            self.db, self.user, now_utc=now, force=True, use_llm=True, llm_client_instance=no_llm
        )
        self.assertIn("Открытые нити:", mem_offline["portrait_text"])
        self.assertIn("Как перестать грызть себя за тихие дни?", mem_offline["portrait_text"])

        # 3. Student mode rejects forbidden adult terms in folded LLM output
        student_user = dict(self.user)
        student_user["profile_mode"] = "student"
        bad_student_llm = SimpleNamespace(
            is_configured=lambda: True,
            complete_text=AsyncMock(
                return_value=SimpleNamespace(
                    ok=True,
                    text="Что важно:\n• Холодильник и калории\nОткрытые нити:\n• Карма",
                )
            ),
        )
        folded_bad = await context_builder._fold_cumulative_portrait_llm(
            bad_student_llm,
            previous_portrait="",
            facts_bullets=[],
            journal_snippets=[{"date": today, "text": "Устал готовиться к контрольной"}],
            student=True,
        )
        self.assertIsNone(folded_bad)

    async def test_wake_pulse_card_warm_with_open_thread_and_no_karma_spam(self) -> None:
        user_no_karma = dict(self.user)
        user_no_karma["karma_enabled"] = 0
        await repo.update_profile_memory(
            self.db,
            self.uid,
            portrait_text="Что важно:\n• Сон\nОткрытые нити:\n• Успел ли выдохнуть после тяжёлой встречи?",
            patterns_json="[]",
            last_refreshed_at="2026-12-28T06:00:00",
            events_seen_count=0,
        )
        ctx = await pulse_service._gather_slot_context(self.db, user_no_karma, "2026-12-28", "wake")
        self.assertEqual(ctx.get("open_thread"), "Успел ли выдохнуть после тяжёлой встречи?")

        checkin = {"id": 1, "slot_key": "wake", "domain": "sleep", "meta_json": "{}"}
        text, _kb = pulse_service.build_pulse_message(
            checkin,
            {"score": 0, "sleep_debt": 5},
            level=1,
            is_snooze_reminder=False,
            context=ctx,
            user=user_no_karma,
            wellness={"tone": "soft"},
        )
        self.assertNotIn("Карма", text)
        self.assertIn("Как спалось", text)
        self.assertIn("Успел ли выдохнуть после тяжёлой встречи?", text)

    def test_more_menu_compact_default_and_expanded(self) -> None:
        compact_cbs = [b.callback_data for row in more_menu_keyboard().inline_keyboard for b in row]
        expanded_cbs = [b.callback_data for row in more_menu_expanded_keyboard().inline_keyboard for b in row]
        self.assertIn("more:expand", compact_cbs)
        self.assertNotIn("wardrobe:hub", compact_cbs)
        self.assertLessEqual(len(compact_cbs), 9)
        self.assertIn("wardrobe:hub", expanded_cbs)
        self.assertIn("more:collapse", expanded_cbs)

    async def test_main_bot_command_and_daemon_thread_detection(self) -> None:
        captured_cmds: list = []

        class _FakeCmdBot:
            async def set_my_commands(self, cmds):
                captured_cmds.extend(cmds)

        await bot_main._register_bot_commands(_FakeCmdBot())
        agent_cmd = next(c for c in captured_cmds if c.command == "agent")
        self.assertEqual(agent_cmd.description, "Мой день и расписание")

        main_t = SimpleNamespace(name="MainThread", daemon=False, is_alive=lambda: True)
        worker_daemon = SimpleNamespace(name="asyncio_0", daemon=True, is_alive=lambda: True)
        dead_t = SimpleNamespace(name="dead_worker", daemon=True, is_alive=lambda: False)
        lingering = bot_main._find_lingering_threads(
            [main_t, worker_daemon, dead_t],
            main_thread=main_t,
        )
        self.assertEqual(lingering, ["asyncio_0 (daemon)"])

    def test_extract_open_thread_empty_markers(self) -> None:
        self.assertEqual(context_builder.extract_open_thread(""), "")
        self.assertEqual(context_builder.extract_open_thread("Открытые нити:\n• пока нет\n"), "")
        self.assertEqual(
            context_builder.extract_open_thread("Открытые нити:\n• Хочу меньше сравнивать себя с другими\n"),
            "Хочу меньше сравнивать себя с другими",
        )


if __name__ == "__main__":
    unittest.main()
