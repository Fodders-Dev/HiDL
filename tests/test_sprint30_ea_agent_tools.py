"""Sprint 30 regression tests: tool-calling LLM runtime, calendar search/reschedule & EA agent."""

from __future__ import annotations

import datetime
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiosqlite

from db import repositories as repo
from db.database import init_db
from llm_client import LLMClient, LLMRoute, ToolCall, ToolCompletionResult
from services import calendar_service, ea_agent_service, inbox_service
from utils.time import local_date_str
from utils.user import ensure_user


class _FakeHTTPResp:
    def __init__(self, status: int, body: dict) -> None:
        self.status = status
        self._body = body

    async def text(self) -> str:
        return json.dumps(self._body, ensure_ascii=False)

    async def json(self, content_type=None) -> dict:
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _FakeSession:
    def __init__(self, responses: list[_FakeHTTPResp]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    def post(self, url: str, json: dict | None = None, **_kw):
        self.calls.append((url, json or {}))
        return self._responses.pop(0)


class Sprint30EAAgentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.db.row_factory = aiosqlite.Row
        await init_db(self.db)
        self.addAsyncCleanup(self.db.close)

        self.user = dict(await ensure_user(self.db, 300001, "Артём"))
        self.uid = int(self.user["id"])
        await self.db.execute("UPDATE users SET timezone = 'Europe/Moscow' WHERE id = ?", (self.uid,))
        await self.db.commit()
        self.user["timezone"] = "Europe/Moscow"

        self.partner = dict(await ensure_user(self.db, 300002, "Наталья"))
        self.partner_id = int(self.partner["id"])

    async def test_llm_complete_with_tools_parsing_malformed_and_failover(self) -> None:
        client = LLMClient()
        # Configure primary (openai) + secondary (deepseek) explicitly
        primary = LLMRoute(
            provider="openai",
            base_url="https://api.openai.test/v1",
            api_key="sk-primary",
            model="gpt-test",
            reasoning_effort="low",
        )
        secondary = LLMRoute(
            provider="deepseek",
            base_url="https://api.deepseek.test/v1",
            api_key="sk-secondary",
            model="ds-test",
            reasoning_effort="none",
        )
        # Primary fails 429 (twice or single), secondary succeeds with 2 tool calls (one malformed JSON)
        fake_session = _FakeSession(
            [
                _FakeHTTPResp(400, {"error": {"message": "bad request"}}),
                _FakeHTTPResp(
                    200,
                    {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": None,
                                    "tool_calls": [
                                        {
                                            "id": "call_ok",
                                            "type": "function",
                                            "function": {
                                                "name": "search_calendar_events",
                                                "arguments": '{"query": "Вася"}',
                                            },
                                        },
                                        {
                                            "id": "call_bad",
                                            "type": "function",
                                            "function": {
                                                "name": "draft_message",
                                                "arguments": "{not valid json",
                                            },
                                        },
                                    ],
                                }
                            }
                        ]
                    },
                ),
            ]
        )
        tools = [
            {
                "type": "function",
                "function": {"name": "search_calendar_events", "parameters": {"type": "object", "properties": {}}},
            }
        ]
        with patch.object(client, "_resolve_routes", return_value=(True, [primary, secondary], 10.0, 0)), patch(
            "llm_client.get_shared_session", return_value=fake_session
        ):
            res = await client.complete_with_tools(
                [{"role": "user", "content": "найди Васю"}],
                tools,
                user_id=300001,
            )
        self.assertEqual(res.error, "")
        self.assertEqual(res.provider, "deepseek")
        self.assertEqual(len(res.tool_calls), 2)
        self.assertEqual(res.tool_calls[0].name, "search_calendar_events")
        self.assertEqual(res.tool_calls[0].arguments, {"query": "Вася"})
        self.assertEqual(res.tool_calls[1].name, "draft_message")
        self.assertEqual(res.tool_calls[1].arguments, {})
        self.assertEqual(res.tool_calls[1].raw_arguments, "{not valid json")

    async def test_calendar_search_and_reschedule_local_gcal_and_cross_user_block(self) -> None:
        # 1. Seed a synced Google Calendar event for self.user (90 min)
        await repo.upsert_single_calendar_event(
            self.db,
            self.uid,
            "google_oauth",
            {
                "external_uid": "gcal_vasya_1",
                "title": "Встреча с Васей",
                "event_date": "2026-12-30",
                "start_time": "11:00",
                "end_time": "12:30",
                "location": "Офис",
                "description": "Обсудить проект",
            },
        )
        # Seed partner's private event
        await repo.upsert_single_calendar_event(
            self.db,
            self.partner_id,
            "google_oauth",
            {
                "external_uid": "gcal_partner_secret",
                "title": "Секретная встреча партнёра",
                "event_date": "2026-12-30",
                "start_time": "12:00",
                "end_time": "13:00",
            },
        )
        # Connect GCal for self.user
        await repo.upsert_calendar_connection(
            self.db,
            self.uid,
            provider="google_oauth",
            calendar_id="primary",
            access_token="tok_abc",
            refresh_token="ref_abc",
            token_expires_at=(datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1)).isoformat(),
        )

        # Search finds own event by stem and hides partner's event
        found = await calendar_service.search_events(self.db, self.user, query="встреча вася")
        self.assertEqual(len(found), 1)
        ev_id = int(found[0]["id"])
        self.assertEqual(found[0]["google_event_id"], "gcal_vasya_1")

        # Cross-user reschedule MUST fail
        partner_attempt = await calendar_service.reschedule_unified_event(
            self.db,
            self.partner,
            ev_id,
            new_start_utc=datetime.datetime(2026, 12, 31, 11, 0, tzinfo=datetime.timezone.utc),
        )
        self.assertFalse(partner_attempt["ok"])

        # Authorized reschedule preserves 90-min duration and calls GCal PATCH
        patched_calls: list[tuple[str, dict]] = []

        async def _fake_patch(url: str, access_token: str, payload: dict):
            patched_calls.append((url, payload))
            return 200, {"id": "gcal_vasya_1"}

        res = await calendar_service.reschedule_unified_event(
            self.db,
            self.user,
            ev_id,
            new_start_utc=datetime.datetime(2026, 12, 31, 11, 0, tzinfo=datetime.timezone.utc),  # 14:00 MSK
            patcher=_fake_patch,
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["gcal_synced"])
        self.assertEqual(len(patched_calls), 1)
        self.assertIn("gcal_vasya_1", patched_calls[0][0])
        self.assertEqual(res["event"]["event_date"], "2026-12-31")
        self.assertEqual(res["event"]["start_time"], "14:00")
        self.assertEqual(res["event"]["end_time"], "15:30")

    async def test_e2e_ea_reschedule_and_draft_message_confirm_flow(self) -> None:
        now = datetime.datetime(2026, 12, 29, 9, 0, tzinfo=datetime.timezone.utc)
        ev_res = await calendar_service.create_unified_event(
            self.db,
            self.user,
            title="Встреча с Васей",
            event_date="2026-12-30",
            start_time="11:00",
            end_time="12:00",
            now_utc=now,
        )
        ev_id = int(ev_res["event"]["id"])
        inbox_row, _ = await repo.create_inbox_message_if_new(
            self.db,
            user_id=self.uid,
            chat_id=300001,
            telegram_message_id=9001,
            source="text",
            local_date="2026-12-29",
            raw_text="Перенеси встречу с Васей...",
        )
        inbox_id = int(inbox_row["id"])

        # 3-step mocked EA LLM: 1) search_calendar_events, 2) propose_reschedule_event + draft_message, 3) honest final reply
        step_results = [
            ToolCompletionResult(
                text="",
                tool_calls=[
                    ToolCall(id="t1", name="search_calendar_events", arguments={"query": "Вася"}),
                ],
                provider="fake",
                model="fake",
            ),
            ToolCompletionResult(
                text="",
                tool_calls=[
                    ToolCall(
                        id="t2",
                        name="propose_reschedule_event",
                        arguments={
                            "event_id": ev_id,
                            "new_start_iso": "2026-12-31T14:00:00",
                            "reason": "после обеда в четверг",
                        },
                    ),
                    ToolCall(
                        id="t3",
                        name="draft_message",
                        arguments={
                            "recipient_name": "Вася",
                            "draft_text": "Вась, привет! Опоздаю минут на 15, скоро буду.",
                            "channel": "telegram",
                        },
                    ),
                ],
                provider="fake",
                model="fake",
            ),
            ToolCompletionResult(
                text="Подготовила перенос встречи с Васей на четверг 14:00 — подтверди кнопкой ниже. Сообщение не отправляла, вот черновик: «Вась, привет! Опоздаю минут на 15, скоро буду.»",
                tool_calls=[],
                provider="fake",
                model="fake",
            ),
        ]
        captured_user_ids: list[int | None] = []

        async def _fake_complete(messages, tools, **kwargs):
            captured_user_ids.append(kwargs.get("user_id"))
            return step_results.pop(0)

        fake_llm = SimpleNamespace(is_configured=lambda: True, complete_with_tools=_fake_complete)
        reply, actions, err = await ea_agent_service.run_ea_agent(
            self.db,
            self.user,
            "Перенеси встречу с Васей на четверг после обеда и напиши ему, что я опоздаю на 15 минут",
            inbox_id=inbox_id,
            llm_client_instance=fake_llm,
            now_utc=now,
        )
        self.assertEqual(err, "")
        self.assertIn("не отправляла", reply)
        # Verified Telegram ID (300001), NOT DB row id (1), passed for quota guard
        self.assertEqual(captured_user_ids[0], 300001)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["item_kind"], "ea_reschedule_event")
        self.assertEqual(actions[0]["status"], "awaiting_confirm")

        # Event MUST NOT have moved before confirmation!
        before = await repo.get_schedule_event(self.db, self.uid, ev_id)
        self.assertEqual(before["event_date"], "2026-12-30")

        # Confirm executes reschedule cleanly via inbox_service.confirm_inbox_action
        ok, msg = await inbox_service.confirm_inbox_action(self.db, self.user, int(actions[0]["id"]))
        self.assertTrue(ok)
        self.assertIn("14:00", msg)
        after = await repo.get_schedule_event(self.db, self.uid, ev_id)
        self.assertEqual(after["event_date"], "2026-12-31")
        self.assertEqual(after["start_time"], "14:00")
        self.assertEqual(after["end_time"], "15:00")

    async def test_search_journal_isolation_and_student_pantry_block(self) -> None:
        now = datetime.datetime(2026, 12, 29, 9, 0, tzinfo=datetime.timezone.utc)
        today = local_date_str(now, "Europe/Moscow")
        await repo.create_journal_entry(
            self.db,
            user_id=self.uid,
            entry_type="diary",
            entry_date=today,
            source="text",
            user_text="Сомневаюсь насчёт проекта HiDL и боюсь снова выгореть",
            title="Сомнения",
        )
        await repo.create_journal_entry(
            self.db,
            user_id=self.partner_id,
            entry_type="diary",
            entry_date=today,
            source="text",
            user_text="СЕКРЕТ_ПАРТНЁРА_ПРОЕКТ_НЕ_ЧИТАТЬ",
            title="Личное партнёра",
        )
        found = await ea_agent_service._search_owner_journal(
            self.db, self.uid, query="проект", days=30, limit=8, local_today=today
        )
        joined = json.dumps(found, ensure_ascii=False)
        self.assertIn("HiDL", joined)
        self.assertNotIn("СЕКРЕТ_ПАРТНЁРА", joined)

        # Student mode: pantry tool omitted from schemas AND blocked in executor
        student_schemas = ea_agent_service._build_tool_schemas(student=True)
        names = [s["function"]["name"] for s in student_schemas]
        self.assertNotIn("search_pantry_and_recipes", names)
        student_user = dict(self.user)
        student_user["profile_mode"] = "student"
        blocked = await ea_agent_service._execute_tool(
            self.db,
            student_user,
            ToolCall(id="x", name="search_pantry_and_recipes", arguments={"query": ""}),
            inbox_id=1,
            now_utc=now,
            llm_client_instance=SimpleNamespace(),
            actions_created=[],
        )
        self.assertFalse(blocked["ok"])

    async def test_propose_replan_week_shifts_deadlines_and_blocks_stranger(self) -> None:
        now = datetime.datetime(2026, 12, 29, 9, 0, tzinfo=datetime.timezone.utc)
        t1 = await repo.add_day_plan_item(self.db, self.uid, "2026-12-30", "Дедлайн А")
        t2 = await repo.add_day_plan_item(self.db, self.uid, "2026-12-30", "Дедлайн Б")
        stranger_t = await repo.add_day_plan_item(self.db, self.partner_id, "2026-12-30", "Чужой дедлайн")
        inbox_row, _ = await repo.create_inbox_message_if_new(
            self.db,
            user_id=self.uid,
            chat_id=300001,
            telegram_message_id=9002,
            source="text",
            local_date="2026-12-29",
            raw_text="Перекрой мне неделю",
        )
        inbox_id = int(inbox_row["id"])

        actions_created: list[dict] = []
        out = await ea_agent_service._execute_tool(
            self.db,
            self.user,
            ToolCall(
                id="r1",
                name="propose_replan_week",
                arguments={
                    "summary": "Разгрузить среду",
                    "shifts": [
                        {"task_kind": "day_plan_item", "task_id": t1, "new_date": "2027-01-01"},
                        {"task_kind": "day_plan_item", "task_id": t2, "new_date": "2027-01-03"},
                        {"task_kind": "day_plan_item", "task_id": stranger_t, "new_date": "2027-01-05"},
                    ],
                },
            ),
            inbox_id=inbox_id,
            now_utc=now,
            llm_client_instance=SimpleNamespace(),
            actions_created=actions_created,
        )
        self.assertTrue(out["ok"])
        self.assertEqual(out["shifts_count"], 2)  # Stranger task silently excluded!

        ok, msg = await inbox_service.confirm_inbox_action(self.db, self.user, int(actions_created[0]["id"]))
        self.assertTrue(ok)
        self.assertIn("2", msg)
        d1 = await repo.get_day_plan_item(self.db, self.uid, t1)
        d2 = await repo.get_day_plan_item(self.db, self.uid, t2)
        dp1 = await self.db.execute_fetchall("SELECT plan_date FROM day_plans WHERE id = ?", (d1["plan_id"],))
        dp2 = await self.db.execute_fetchall("SELECT plan_date FROM day_plans WHERE id = ?", (d2["plan_id"],))
        self.assertEqual(dp1[0]["plan_date"], "2027-01-01")
        self.assertEqual(dp2[0]["plan_date"], "2027-01-03")
        # Confirm stranger's task never moved
        stranger_row = await repo.get_day_plan_item(self.db, self.partner_id, stranger_t)
        sp = await self.db.execute_fetchall("SELECT plan_date FROM day_plans WHERE id = ?", (stranger_row["plan_id"],))
        self.assertEqual(sp[0]["plan_date"], "2026-12-30")

    def test_should_use_ea_agent_routing(self) -> None:
        # Fast simple logs stay off EA loop
        for fast_txt in ("съел яблоко", "встал!", "купить молоко", "привет", "потратил 450 на кофе"):
            self.assertFalse(ea_agent_service.should_use_ea_agent(fast_txt), f"Should stay fast: {fast_txt}")

        # EA-worthy asks enter EA loop
        for ea_txt in (
            "Перенеси встречу с Васей на четверг после обеда и напиши ему, что я опоздаю на 15 минут",
            "На следующей неделе три дедлайна, перекрой мне неделю так, чтобы я выжил",
            "Закажи доставку продуктов и сравни цены",
            "Вчера я тебе говорил про сомнения — почему я снова откладываю проект?",
            "Напиши черновик письма начальнику про отпуск",
        ):
            self.assertTrue(ea_agent_service.should_use_ea_agent(ea_txt), f"Should hit EA: {ea_txt}")


if __name__ == "__main__":
    unittest.main()
