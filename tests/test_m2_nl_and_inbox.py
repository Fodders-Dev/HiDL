"""Tests for Milestone M2: NL Understanding, STT Vocabulary Context & Persistent Dialog Continuity."""

from __future__ import annotations

import ast
import datetime
import json
import os
import pathlib
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiosqlite

from db import repositories as repo
from db.database import init_db
from handlers import inbox as inbox_handler
from handlers import natural as natural_handler
from llm_client import LLMClient, LLMResult
from services import context_builder, inbox_parser, inbox_service, pulse_service, stt
from utils.profile import get_disabled_pulse_slots
from utils.time import local_date_str
from utils.user import ensure_user


class _OfflineLLM(LLMClient):
    def is_configured(self) -> bool:
        return False


class _CapturingLLM(LLMClient):
    def __init__(self, result: LLMResult) -> None:
        super().__init__()
        self._result = result
        self.prompts: list[tuple[str, str]] = []

    def is_configured(self) -> bool:
        return True

    async def complete_json(self, system_prompt: str, user_prompt: str, **kwargs) -> LLMResult:
        self.prompts.append((system_prompt, user_prompt))
        return self._result

    async def complete_text(self, system_prompt: str, user_prompt: str, **kwargs) -> LLMResult:
        self.prompts.append((system_prompt, user_prompt))
        return self._result


class _MemFSM:
    def __init__(self) -> None:
        self.state = None
        self.data: dict = {}

    async def get_state(self):
        return self.state

    async def set_state(self, state) -> None:
        self.state = state

    async def update_data(self, **kwargs) -> None:
        self.data.update(kwargs)

    async def get_data(self) -> dict:
        return dict(self.data)

    async def clear(self) -> None:
        self.state = None
        self.data.clear()


class M2StaticAndUnitTests(unittest.TestCase):
    def test_zero_utcnow_and_zero_inline_re_in_m2_files(self) -> None:
        root = pathlib.Path(__file__).resolve().parent.parent
        for rel in (
            "services/stt.py",
            "services/context_builder.py",
            "services/inbox_parser.py",
            "services/inbox_service.py",
            "handlers/inbox.py",
            "handlers/natural.py",
        ):
            src = (root / rel).read_text(encoding="utf-8")
            self.assertNotIn("utcnow()", src, f"Forbidden utcnow() in {rel}")
        for rel in ("services/inbox_parser.py", "services/inbox_service.py"):
            src = (root / rel).read_text(encoding="utf-8")
            tree = ast.parse(src)
            inline_calls = [
                (n.lineno, n.func.attr)
                for n in ast.walk(tree)
                if isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id == "re"
                and n.func.attr != "compile"
            ]
            self.assertEqual(inline_calls, [], f"Inline re.* calls in {rel}: {inline_calls}")
        natural_src = (root / "handlers/natural.py").read_text(encoding="utf-8")
        self.assertNotIn("pantry_patterns", natural_src)


class M2NlAndInboxTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)

        self.tg_id = 77001
        self.user = dict(await ensure_user(self.db, self.tg_id, "Наталья"))
        self.uid = int(self.user["id"])
        await repo.update_user_timezone(self.db, self.uid, "Europe/Moscow")
        await repo.upsert_wellness(
            self.db,
            self.uid,
            meal_profile="vegan",
            meal_times="12:30,20:30",
        )
        self.user = dict(await repo.get_user(self.db, self.uid))
        self.now = datetime.datetime(2026, 11, 25, 10, 0, 0)
        inbox_service.clear_dialog_history()

    async def asyncTearDown(self) -> None:
        inbox_service.clear_dialog_history()

    async def test_1_multiclause_lifestyle_meal_times_activity_preserves_meal_profile(self) -> None:
        # #150: "Работа офис, сидячая.\nНе обедаю. Ужин в 20-00"
        out = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=self.tg_id,
            message_id=101,
            text="Работа офис, сидячая.\nНе обедаю. Ужин в 20-00",
            now_utc=self.now,
            llm_client_instance=_OfflineLLM(),
        )
        self.assertEqual(out.status, "processed")
        self.user = dict(await repo.get_user(self.db, self.uid))
        self.assertIn("lunch", get_disabled_pulse_slots(self.user))
        self.assertEqual(self.user["activity_level"], "sedentary")

        w = await repo.get_wellness(self.db, self.uid)
        self.assertEqual(w["meal_times"], "12:30,20:00")
        self.assertEqual(w["meal_profile"], "vegan")  # MUST NOT be touched!

        # No bogus diary entry created
        diary = await repo.list_journal_entries(self.db, self.uid, entry_type="diary")
        self.assertEqual(diary, [])

        # All 3 updates are recorded in inbox_actions and rendered in unified summary
        kinds = {a["item_kind"] for a in out.actions}
        self.assertEqual(kinds, {"pulse_slot_toggle", "profile_update"})
        self.assertIn("Обед", out.reply_text)
        self.assertIn("Ужин в 20:00", out.reply_text)
        self.assertIn("Малоподвижный", out.reply_text)

        # Updating breakfast adds breakfast slot while preserving lunch & dinner
        out_bf = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=self.tg_id,
            message_id=102,
            text="Завтрак в 09:00",
            now_utc=self.now,
            llm_client_instance=_OfflineLLM(),
        )
        self.assertEqual(out_bf.actions[0]["item_kind"], "profile_update")
        w2 = await repo.get_wellness(self.db, self.uid)
        self.assertEqual(w2["meal_times"], "09:00,12:30,20:00")
        self.assertEqual(w2["meal_profile"], "vegan")

        # Updating lunch preserves breakfast & dinner
        out_lu = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=self.tg_id,
            message_id=103,
            text="Обед в 13:30",
            now_utc=self.now,
            llm_client_instance=_OfflineLLM(),
        )
        self.assertEqual(out_lu.actions[0]["item_kind"], "profile_update")
        w3 = await repo.get_wellness(self.db, self.uid)
        self.assertEqual(w3["meal_times"], "09:00,13:30,20:00")

        # Undo lunch update restores 09:00,12:30,20:00
        await inbox_service.undo_inbox_message(self.db, self.user, out_lu.inbox_id)
        w4 = await repo.get_wellness(self.db, self.uid)
        self.assertEqual(w4["meal_times"], "09:00,12:30,20:00")

        # LLM path receives already_applied metadata and stripped text
        stub_llm = _CapturingLLM(
            LLMResult(
                ok=True,
                text='{"intent":"capture","items":[{"kind":"diary","title":"Не обедаю","source_quote":"Не обедаю"},{"kind":"profile_update","title":"Активность","source_quote":"Много хожу","category":"activity_level:light"}]}',
                data={
                    "intent": "capture",
                    "items": [
                        {"kind": "diary", "title": "Не обедаю", "source_quote": "Не обедаю"},
                        {
                            "kind": "profile_update",
                            "title": "Много хожу",
                            "source_quote": "Много хожу",
                            "category": "activity_level:light",
                        },
                    ],
                },
            )
        )
        await pulse_service.set_pulse_slot_enabled(self.db, self.user, "lunch", True, now_utc=self.now)
        self.user = dict(await repo.get_user(self.db, self.uid))
        out_llm = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=self.tg_id,
            message_id=104,
            text="Хочу наладить режим. В обед не ем.",
            now_utc=self.now,
            llm_client_instance=stub_llm,
        )
        self.assertTrue(stub_llm.prompts)
        self.assertIn("pulse_slot:lunch=off", stub_llm.prompts[0][1])
        self.assertEqual(len(await repo.list_journal_entries(self.db, self.uid, entry_type="diary")), 0)
        self.user = dict(await repo.get_user(self.db, self.uid))
        self.assertEqual(self.user["activity_level"], "light")
        self.assertIn("lunch", get_disabled_pulse_slots(self.user))
        self.assertEqual({a["item_kind"] for a in out_llm.actions}, {"pulse_slot_toggle", "profile_update"})

    async def test_2_nl_pantry_expiry_and_undo(self) -> None:
        lavash_id = await repo.create_pantry_item(self.db, self.uid, "Лаваш", 1.0, "шт", None, "выпечка")
        milk_id = await repo.create_pantry_item(self.db, self.uid, "Молоко овсяное", 1.0, "l", None, "напитки")

        # #138: "Лаваш написано сделан 23.11, трое суток" -> 2026-11-26
        out1 = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=self.tg_id,
            message_id=201,
            text="Лаваш написано сделан 23.11, трое суток",
            now_utc=self.now,
            llm_client_instance=_OfflineLLM(),
        )
        self.assertEqual(out1.status, "processed")
        self.assertEqual(out1.actions[0]["item_kind"], "pantry_expiry")
        p_rows = {r["id"]: dict(r) for r in await repo.list_pantry_items(self.db, self.uid)}
        self.assertEqual(p_rows[lavash_id]["expires_at"], "2026-11-26")

        # Undo clears expires_at back to None
        await inbox_service.undo_inbox_message(self.db, self.user, out1.inbox_id)
        p_rows_after_undo = {r["id"]: dict(r) for r in await repo.list_pantry_items(self.db, self.uid)}
        self.assertIsNone(p_rows_after_undo[lavash_id]["expires_at"])

        # Voice punctuation variant: "Лаваш сделан 23, 11 ... 3 дня" -> 2026-11-26
        out2 = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=self.tg_id,
            message_id=202,
            text="Лаваш сделан 23, 11 ... 3 дня",
            now_utc=datetime.datetime(2026, 12, 13, 10, 0, 0),
            llm_client_instance=_OfflineLLM(),
        )
        self.assertEqual(out2.actions[0]["item_kind"], "pantry_expiry")
        p_rows2 = {r["id"]: dict(r) for r in await repo.list_pantry_items(self.db, self.uid)}
        self.assertEqual(p_rows2[lavash_id]["expires_at"], "2026-11-26")

        # "Молоко годен до 15.12" -> 2026-12-15
        out3 = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=self.tg_id,
            message_id=203,
            text="Молоко годен до 15.12",
            now_utc=datetime.datetime(2026, 12, 13, 10, 0, 0),
            llm_client_instance=_OfflineLLM(),
        )
        self.assertEqual(out3.actions[0]["item_kind"], "pantry_expiry")
        p_rows3 = {r["id"]: dict(r) for r in await repo.list_pantry_items(self.db, self.uid)}
        self.assertEqual(p_rows3[milk_id]["expires_at"], "2026-12-15")

    async def test_3_stt_prompt_hint_kwarg_guard_and_phonetic_pantry_resolution(self) -> None:
        await repo.create_pantry_item(self.db, self.uid, "Нут", 0.5, "kg", None, "крупы")
        await repo.upsert_user_recipe(
            self.db,
            self.uid,
            title="Плов с нутом и барбарисом",
            ingredients=[{"name": "Нут", "qty": 150, "unit": "г"}],
            steps=["Сварить нут"],
        )
        local_d = local_date_str(self.now, "Europe/Moscow")
        await repo.add_day_plan_item(self.db, self.uid, local_d, "Наколоть орехи")

        hint = await inbox_service._build_stt_prompt_hint(self.db, self.uid, local_date=local_d)
        self.assertLessEqual(len(hint), 220)
        self.assertIn("Нут", hint)
        self.assertIn("Плов с нутом", hint)
        self.assertIn("Наколоть орехи", hint)

        # 3a. Both capture_and_process_voice and retry_inbox_stt pass prompt_hint
        voice_stub = SimpleNamespace(file_id="v_hint_1", file_unique_id="u_hint_1", duration=4, mime_type="audio/ogg")
        seen_hints: list[str] = []

        async def _stt_with_hint(audio_bytes: bytes, *, filename: str, mime_type: str, prompt_hint: str = ""):
            seen_hints.append(prompt_hint)
            return stt.STTResult(ok=True, text="пообедал пловом из мута", provider="whisper")

        with patch("services.stt.download_telegram_voice", new=AsyncMock(return_value=(b"ogg", None))):
            o_voice = await inbox_service.capture_and_process_voice(
                self.db,
                SimpleNamespace(),
                self.user,
                chat_id=self.tg_id,
                message_id=301,
                voice=voice_stub,
                now_utc=self.now,
                stt_fn=_stt_with_hint,
                llm_client_instance=_OfflineLLM(),
            )
        self.assertEqual(len(seen_hints), 1)
        self.assertIn("Нут", seen_hints[0])
        # #142: "пловом из мута" -> "пловом из нута" without bogus clarification!
        self.assertEqual(o_voice.status, "processed")
        self.assertEqual(o_voice.actions[0]["item_kind"], "meal_log")
        self.assertIn("нута", o_voice.actions[0]["title"].lower())
        self.assertNotIn("мута", o_voice.actions[0]["title"].lower())
        self.assertIsNone(await repo.get_active_pending_meal(self.db, self.uid, now_utc=self.now))

        # 3b. Legacy stt_fn without prompt_hint kwarg works via inspect.signature guard
        async def _legacy_stt(audio_bytes: bytes, *, filename: str, mime_type: str):
            return stt.STTResult(ok=True, text="купил молоко 1 л", provider="legacy")

        with patch("services.stt.download_telegram_voice", new=AsyncMock(return_value=(b"ogg", None))):
            o_leg = await inbox_service.capture_and_process_voice(
                self.db,
                SimpleNamespace(),
                self.user,
                chat_id=self.tg_id,
                message_id=302,
                voice=SimpleNamespace(file_id="v_leg", file_unique_id="u_leg", duration=3, mime_type="audio/ogg"),
                now_utc=self.now,
                stt_fn=_legacy_stt,
                llm_client_instance=_OfflineLLM(),
            )
        self.assertEqual(o_leg.status, "processed")
        self.assertEqual(o_leg.actions[0]["item_kind"], "pantry_add")

        # 3c. retry_inbox_stt passes prompt_hint too
        with patch("services.stt.stt_enabled", return_value=True), patch(
            "services.stt.download_telegram_voice", new=AsyncMock(return_value=(b"ogg", None))
        ), patch("services.stt.transcribe_voice", new=AsyncMock(return_value=stt.STTResult(ok=False, error="err"))):
            o_fail = await inbox_service.capture_and_process_voice(
                self.db,
                SimpleNamespace(),
                self.user,
                chat_id=self.tg_id,
                message_id=303,
                voice=SimpleNamespace(file_id="v_retry", file_unique_id="u_retry", duration=3, mime_type="audio/ogg"),
                now_utc=self.now,
                llm_client_instance=_OfflineLLM(),
            )
        self.assertEqual(o_fail.status, "failed_stt")

        retry_mock = AsyncMock(return_value=stt.STTResult(ok=True, text="пообедал пловом из мута", provider="whisper"))
        with patch("services.stt.download_telegram_voice", new=AsyncMock(return_value=(b"ogg", None))), patch(
            "services.stt.transcribe_voice", new=retry_mock
        ):
            o_retry = await inbox_service.retry_inbox_stt(
                self.db,
                SimpleNamespace(),
                self.user,
                o_fail.inbox_id,
                now_utc=self.now,
                llm_client_instance=_OfflineLLM(),
            )
        self.assertEqual(o_retry.status, "processed")
        self.assertIn("prompt_hint", retry_mock.await_args.kwargs)
        self.assertIn("Нут", retry_mock.await_args.kwargs["prompt_hint"])

        # 3d. stt.transcribe_voice forwards prompt_hint to OpenAI/Whisper and Qwen
        posted_payloads: list[dict] = []

        class _FakeResp:
            def __init__(self, status: int, data: dict) -> None:
                self.status = status
                self._data = data

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def json(self, content_type=None):
                return self._data

        class _FakeSession:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def post(self, url, **kwargs):
                posted_payloads.append({"url": url, **kwargs})
                if "chat/completions" in url:
                    return _FakeResp(200, {"choices": [{"message": {"content": "пообедал пловом"}}]})
                return _FakeResp(200, {"text": "пообедал пловом"})

        from config import STTRouteSettings, STTSettings

        fake_settings = STTSettings(
            provider="openai_compatible",
            routes=(
                STTRouteSettings(provider="openai", api_key="k1", base_url="https://api.example/v1", model="whisper-1"),
            ),
            language="ru",
            timeout_sec=10.0,
            max_duration_sec=120,
        )
        with patch("services.stt.get_stt_settings", return_value=fake_settings), patch(
            "services.stt.aiohttp.ClientSession", new=_FakeSession
        ):
            r_whisper = await stt.transcribe_voice(b"audio", prompt_hint="Нут, Тофу")
        self.assertTrue(r_whisper.ok)
        field_names = [f[0]["name"] for f in posted_payloads[-1]["data"]._fields]
        self.assertIn("prompt", field_names)

        fake_qwen = STTSettings(
            provider="qwen",
            routes=(
                STTRouteSettings(provider="qwen", api_key="k2", base_url="https://dash.example/v1", model="qwen-audio"),
            ),
            language="ru",
            timeout_sec=10.0,
            max_duration_sec=120,
        )
        with patch("services.stt.get_stt_settings", return_value=fake_qwen), patch(
            "services.stt.aiohttp.ClientSession", new=_FakeSession
        ):
            r_qwen = await stt.transcribe_voice(b"audio", prompt_hint="Нут, Тофу")
        self.assertTrue(r_qwen.ok)
        qwen_msgs = posted_payloads[-1]["json"]["messages"]
        self.assertEqual(qwen_msgs[0]["role"], "system")
        self.assertIn("Нут, Тофу", qwen_msgs[0]["content"])

    async def test_4_persistent_dialog_continuity_and_habitual_pending_meal(self) -> None:
        # Persist assistant open question & simulate restart (_DIALOG_HISTORY.clear())
        await repo.append_dialog_turns(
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
            now_utc=self.now,
        )
        inbox_service._DIALOG_HISTORY.clear()

        # #149: "Да!" reloads persisted context and does NOT dump into diary
        out_yes = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=self.tg_id,
            message_id=401,
            text="Да!",
            now_utc=self.now + datetime.timedelta(minutes=1),
            llm_client_instance=_OfflineLLM(),
        )
        self.assertEqual(out_yes.status, "answered")
        self.assertEqual(await repo.list_journal_entries(self.db, self.uid, entry_type="diary"), [])

        # #153: "Выбираю крепкие напитки водку" after restart uses persisted context (not diary!)
        inbox_service._DIALOG_HISTORY.clear()
        out_choice = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=self.tg_id,
            message_id=402,
            text="Выбираю крепкие напитки водку",
            now_utc=self.now + datetime.timedelta(minutes=2),
            llm_client_instance=_OfflineLLM(),
        )
        self.assertEqual(out_choice.status, "answered")
        self.assertEqual(await repo.list_journal_entries(self.db, self.uid, entry_type="diary"), [])

        # #154: "Спасибо за совет!" -> chat, not diary
        out_thx = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=self.tg_id,
            message_id=403,
            text="Спасибо за совет!",
            now_utc=self.now + datetime.timedelta(minutes=3),
            llm_client_instance=_OfflineLLM(),
        )
        self.assertEqual(out_thx.status, "replied")
        self.assertEqual(await repo.list_journal_entries(self.db, self.uid, entry_type="diary"), [])

        # #151: Habitual reply "Я так всегда ем!" resolves active pending_meal cleanly
        local_d = local_date_str(self.now, "Europe/Moscow")
        await repo.create_pending_meal_clarification(
            self.db,
            self.uid,
            self.tg_id,
            local_d,
            "Завтрак овсянка",
            "Овсянка",
            "breakfast",
            {"title": "Овсянка", "kcal": 320, "protein_g": 10.0, "fat_g": 6.0, "carbs_g": 54.0, "meal_slot": "breakfast"},
            "Какая порция?",
            now_utc=self.now,
        )
        out_hab = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=self.tg_id,
            message_id=404,
            text="Я так всегда ем!",
            now_utc=self.now + datetime.timedelta(minutes=4),
            llm_client_instance=_OfflineLLM(),
        )
        self.assertEqual(out_hab.status, "processed")
        self.assertIsNone(await repo.get_active_pending_meal(self.db, self.uid, now_utc=self.now))
        meals = await repo.list_meal_logs(self.db, self.uid, local_d)
        self.assertEqual(len(meals), 1)
        self.assertEqual(await repo.list_journal_entries(self.db, self.uid, entry_type="diary"), [])

    async def test_5_context_snapshot_failed_guard_ownership_and_delete_first_natural(self) -> None:
        # 5a. Richer context_builder snapshot
        local_d = local_date_str(self.now, "Europe/Moscow")
        await repo.create_pantry_item(self.db, self.uid, "Шпинат", 1.0, "уп", "2026-11-20", "овощи")  # expired
        await repo.create_pantry_item(self.db, self.uid, "Гречка", 1.0, "kg", "2027-01-01", "крупы")  # fresh
        await pulse_service.set_pulse_slot_enabled(self.db, self.user, "lunch", False, now_utc=self.now)
        await repo.update_user_body(self.db, self.uid, activity_level="sedentary")
        await repo.append_dialog_turns(
            self.db,
            self.uid,
            [{"role": "assistant", "text": "Отличного дня!", "ts": self.now.isoformat(), "meta": {}}],
            now_utc=self.now,
        )
        self.user = dict(await repo.get_user(self.db, self.uid))
        snap = await context_builder.build_user_day_snapshot(self.db, self.user, now_utc=self.now)
        self.assertEqual(snap["pantry_active_count"], 2)
        self.assertEqual(snap["pantry_expired_count"], 1)
        self.assertEqual(snap["disabled_pulse_slots"], ["lunch"])
        self.assertEqual(snap["meal_profile"], "vegan")
        self.assertEqual(snap["meal_times"], "12:30,20:30")
        self.assertEqual(snap["activity_level"], "sedentary")
        self.assertIn("Отличного дня", snap["last_assistant_turn"])

        ctx_txt = context_builder.format_context_for_llm(snap)
        self.assertIn("просрочено 1", ctx_txt)
        self.assertIn("отключены слоты: lunch", ctx_txt)
        self.assertIn("12:30,20:30", ctx_txt)
        self.assertIn("sedentary", ctx_txt)
        self.assertIn("Отличного дня", ctx_txt)

        # 5b. Unhandled error in _analyze_and_persist -> status='failed' (#159-#161)
        with patch("services.inbox_service._analyze_and_persist_inner", side_effect=RuntimeError("boom_db")):
            out_err = await inbox_service.capture_and_process_text(
                self.db,
                self.user,
                chat_id=self.tg_id,
                message_id=501,
                text="алло?",
                now_utc=self.now,
            )
        self.assertEqual(out_err.status, "failed")
        row_err = await repo.get_inbox_message(self.db, self.uid, out_err.inbox_id)
        self.assertEqual(row_err["status"], "failed")
        self.assertIn("RuntimeError: boom_db", row_err["llm_error"])

        # 5c. mark_day_plan_item_done receives user_id=uid
        tid = await repo.add_day_plan_item(self.db, self.uid, local_d, "Отправить отчёт")
        with patch("services.inbox_service.repo.mark_day_plan_item_done", wraps=repo.mark_day_plan_item_done) as spy_done:
            out_done = await inbox_service.capture_and_process_text(
                self.db,
                self.user,
                chat_id=self.tg_id,
                message_id=502,
                text="Уже отправил отчёт",
                now_utc=self.now,
                llm_client_instance=_OfflineLLM(),
            )
            self.assertEqual(spy_done.await_args.kwargs.get("user_id"), self.uid)
            await inbox_service.undo_inbox_message(self.db, self.user, out_done.inbox_id)
            self.assertEqual(spy_done.await_args.kwargs.get("user_id"), self.uid)

        # 5d. Delete-first natural.py: "купил молоко 1 л" goes through inbox_service + undo
        msg = SimpleNamespace(
            text="купил молоко 1 л",
            message_id=503,
            from_user=SimpleNamespace(id=self.tg_id, full_name="Наталья"),
            chat=SimpleNamespace(id=self.tg_id),
            reply_to_message=None,
            bot=None,
            answer=AsyncMock(),
        )
        with patch.dict(os.environ, {"LLM_ENABLED": "0"}, clear=False):
            await natural_handler.natural_handler(msg, self.db, _MemFSM())
        pantry_now = [dict(r) for r in await repo.list_pantry_items(self.db, self.uid)]
        milk_row = next((r for r in pantry_now if r["name"] == "Молоко"), None)
        self.assertIsNotNone(milk_row)
        self.assertEqual(float(milk_row["amount"]), 1.0)
        self.assertEqual(milk_row["unit"], "l")
        inbox_msgs = await repo.list_inbox_messages(self.db, self.uid, limit=1)
        self.assertEqual(inbox_msgs[0]["raw_text"], "купил молоко 1 л")
        acts = await repo.list_inbox_actions(self.db, self.uid, int(inbox_msgs[0]["id"]))
        self.assertEqual(acts[0]["item_kind"], "pantry_add")
        await inbox_service.undo_inbox_message(self.db, self.user, int(inbox_msgs[0]["id"]))
        pantry_after = [dict(r) for r in await repo.list_pantry_items(self.db, self.uid)]
        self.assertIsNone(next((r for r in pantry_after if r["name"] == "Молоко"), None))

    async def test_6_challenger_bugfixes_split_vocab_undo_neg_and_student(self) -> None:
        # 6.1 HH:MM. period split preserves DD.MM and 2.5 while splitting after 20:00.
        parsed_split = inbox_parser.parse_inbox_fallback(
            "Ужин в 20:00. Работа офис, сидячая. Не обедаю.",
            self.now,
            "Europe/Moscow",
        )
        kinds_split = [it.kind for it in parsed_split]
        self.assertNotIn("diary", kinds_split)
        self.assertIn("profile_update", kinds_split)
        self.assertIn("pulse_slot_toggle", kinds_split)
        clauses_keep = inbox_parser._split_clauses("Лаваш сделан 23.11, вес 2.5 кг")
        self.assertEqual(clauses_keep, ["Лаваш сделан 23.11, вес 2.5 кг"])

        # 6.2 Meal time without "в", "работа из дома", and comma-joined multi-clause + undo empty activity_level
        await repo.update_user_body(self.db, self.uid, activity_level="")
        self.user = dict(await repo.get_user(self.db, self.uid))
        self.assertEqual(self.user.get("activity_level") or "", "")
        out_comma = await inbox_service.capture_and_process_text(
            self.db,
            self.user,
            chat_id=self.tg_id,
            message_id=601,
            text="в обед не ем, ужин 21:15, работа из дома",
            now_utc=self.now,
            llm_client_instance=_OfflineLLM(),
        )
        self.assertEqual(len(await repo.list_journal_entries(self.db, self.uid, entry_type="diary")), 0)
        w_after = await repo.get_wellness(self.db, self.uid)
        self.assertEqual(w_after["meal_times"], "12:30,21:15")
        u_after = dict(await repo.get_user(self.db, self.uid))
        self.assertEqual(u_after["activity_level"], "sedentary")
        self.assertIn("lunch", get_disabled_pulse_slots(u_after))

        # 6.3 Undo restores unset activity_level back to ""
        await inbox_service.undo_inbox_message(self.db, u_after, out_comma.inbox_id)
        u_undone = dict(await repo.get_user(self.db, self.uid))
        self.assertEqual(u_undone.get("activity_level") or "", "")

        # 6.4 Phonetic vocab false-match guards while preserving "пловом из мута" -> "нута"
        vocab = ["Нут", "Сок", "Мак", "Сом", "Лен", "Соя"]
        for benign in ("там нет соли", "я не мок под дождем", "сам поел", "лин поел", "зоя пришла"):
            norm_b, reps_b = inbox_parser.normalize_text_with_vocab(benign, vocab)
            self.assertEqual(norm_b, benign, f"Unexpected rewrite for {benign!r}: {norm_b!r}")
            self.assertEqual(reps_b, [])
        norm_mut, reps_mut = inbox_parser.normalize_text_with_vocab("пообедал пловом из мута", vocab)
        self.assertEqual(norm_mut, "пообедал пловом из нута")
        self.assertTrue(reps_mut)

        # 6.5 Negative follow-up "нет" after persisted open question with _DIALOG_HISTORY cleared
        await repo.append_dialog_turns(
            self.db,
            self.uid,
            [{"role": "assistant", "text": "Подобрать ещё варианты ужина?", "ts": self.now.isoformat(), "meta": {"query_type": "food", "open_question": True}}],
            now_utc=self.now,
        )
        inbox_service._DIALOG_HISTORY.clear()
        out_neg = await inbox_service.capture_and_process_text(
            self.db,
            u_undone,
            chat_id=self.tg_id,
            message_id=602,
            text="нет",
            now_utc=self.now,
            llm_client_instance=_OfflineLLM(),
        )
        self.assertEqual(out_neg.actions, [])
        self.assertEqual(len(await repo.list_journal_entries(self.db, self.uid, entry_type="diary")), 0)

        # Same negative follow-up with configured LLM must NOT call LLM or save diary
        await repo.append_dialog_turns(
            self.db,
            self.uid,
            [{"role": "assistant", "text": "Подобрать ещё варианты ужина?", "ts": self.now.isoformat(), "meta": {"query_type": "food", "open_question": True}}],
            now_utc=self.now,
        )
        inbox_service._DIALOG_HISTORY.clear()
        stub_neg_llm = _CapturingLLM(
            LLMResult(
                ok=True,
                text='{"intent":"capture","items":[{"kind":"diary","title":"Нет","source_quote":"нет"}]}',
                data={"intent": "capture", "items": [{"kind": "diary", "title": "Нет", "source_quote": "нет"}]},
            )
        )
        out_neg_llm = await inbox_service.capture_and_process_text(
            self.db,
            u_undone,
            chat_id=self.tg_id,
            message_id=6020,
            text="нет",
            now_utc=self.now,
            llm_client_instance=stub_neg_llm,
        )
        self.assertEqual(stub_neg_llm.prompts, [])
        self.assertEqual(out_neg_llm.actions, [])
        self.assertEqual(len(await repo.list_journal_entries(self.db, self.uid, entry_type="diary")), 0)

        # 6.6 Student mode isolation (no pantry leak, no karma summary, pantry_expiry -> diary) + vegan meal_plan filter
        await repo.create_pantry_item(self.db, self.uid, "Овсянка", 1.0, "kg", None, "крупы")
        await repo.upsert_wellness(self.db, self.uid, meal_profile="vegan")
        partner = await ensure_user(self.db, 88802, "Партнер")
        p_uid = int(partner["id"])
        local_d = local_date_str(self.now, "Europe/Moscow")
        # Seed household + non-vegan partner meal plan entry
        hh_id = await repo.get_or_create_household(self.db, p_uid)
        await repo.set_user_household(self.db, self.uid, hh_id)
        await repo.upsert_meal_plan_slot(self.db, p_uid, local_d, "dinner", title="Стейк из говядины с сыром")
        snap_vegan = await context_builder.build_user_day_snapshot(self.db, u_undone, now_utc=self.now)
        titles_vegan = [str(m.get("title") or "").lower() for m in snap_vegan.get("meal_plan_today") or []]
        self.assertFalse(any("стейк" in t for t in titles_vegan))

        await repo.update_user_profile_mode(self.db, self.uid, "student")
        student_user = dict(await repo.get_user(self.db, self.uid))
        with patch("services.context_builder.repo.list_pantry_items", side_effect=AssertionError("must not query pantry for student")):
            snap_stu = await context_builder.build_user_day_snapshot(self.db, student_user, now_utc=self.now)
        ctx_stu = context_builder.format_context_for_llm(snap_stu)
        self.assertNotIn("холодильник", ctx_stu.lower())
        self.assertNotIn("веган", ctx_stu.lower())
        self.assertNotIn("последнее событие кармы", ctx_stu.lower())
        out_stu_exp = await inbox_service.capture_and_process_text(
            self.db,
            student_user,
            chat_id=self.tg_id,
            message_id=603,
            text="Лаваш сделан 23.11, трое суток",
            now_utc=self.now,
            llm_client_instance=_OfflineLLM(),
        )
        self.assertEqual(out_stu_exp.actions[0]["item_kind"], "diary")


if __name__ == "__main__":
    unittest.main()
