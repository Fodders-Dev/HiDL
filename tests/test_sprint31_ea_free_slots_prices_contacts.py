"""Sprint 31 regression tests: month-end bills, find_free_slots, price compare, contacts & prefs."""

from __future__ import annotations

import datetime
import json
import unittest
from types import SimpleNamespace

import aiosqlite

from db import repositories as repo
from db.database import init_db
from llm_client import ToolCall
from services import calendar_service, context_builder, ea_agent_service, inbox_service
from utils.user import ensure_user


class Sprint31EAFreeSlotsPricesContactsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.db.row_factory = aiosqlite.Row
        await init_db(self.db)
        self.addAsyncCleanup(self.db.close)

        self.user = dict(await ensure_user(self.db, 310001, "Артём"))
        self.uid = int(self.user["id"])
        await self.db.execute(
            "UPDATE users SET timezone = 'Europe/Moscow', wake_up_time = '09:00', sleep_time = '22:00' WHERE id = ?",
            (self.uid,),
        )
        await self.db.commit()
        self.user["timezone"] = "Europe/Moscow"
        self.user["wake_up_time"] = "09:00"
        self.user["sleep_time"] = "22:00"

        self.partner = dict(await ensure_user(self.db, 310002, "Наталья"))
        self.partner_id = int(self.partner["id"])

    async def test_bills_due_soon_month_end_and_leap_february(self) -> None:
        # Dec 29, 30, 31
        await repo.upsert_bill(self.db, self.uid, "Интернет 29", 700, 29)
        await repo.upsert_bill(self.db, self.uid, "Аренда 31", 50000, 31)
        due_dec29 = await repo.bills_due_soon(self.db, self.uid, "2026-12-29", days_ahead=3)
        self.assertEqual({b["due_date"] for b in due_dec29}, {"2026-12-29", "2026-12-31"})

        due_dec30 = await repo.bills_due_soon(self.db, self.uid, "2026-12-30", days_ahead=2)
        self.assertEqual({b["due_date"] for b in due_dec30}, {"2026-12-31"})

        # Non-leap Feb 2027 clamps 31 -> Feb 28
        due_feb27 = await repo.bills_due_soon(self.db, self.uid, "2027-02-27", days_ahead=2)
        self.assertEqual({b["due_date"] for b in due_feb27}, {"2027-02-28"})

        # Leap Feb 2028 clamps 31 -> Feb 29 (not Feb 28!)
        due_feb28_leap = await repo.bills_due_soon(self.db, self.uid, "2028-02-28", days_ahead=2)
        self.assertEqual({b["due_date"] for b in due_feb28_leap}, {"2028-02-29"})

    async def test_find_free_slots_conflicts_tz_duration_and_isolation(self) -> None:
        # Own timed busy events (10:00–12:00 and overlapping 11:30–13:00 -> merged 10:00–13:00)
        await repo.upsert_single_calendar_event(
            self.db,
            self.uid,
            "google_oauth",
            {
                "external_uid": "ev1",
                "title": "Созвон 1",
                "event_date": "2026-12-30",
                "start_time": "10:00",
                "end_time": "12:00",
            },
        )
        await repo.upsert_single_calendar_event(
            self.db,
            self.uid,
            "google_oauth",
            {
                "external_uid": "ev2",
                "title": "Созвон 2",
                "event_date": "2026-12-30",
                "start_time": "11:30",
                "end_time": "13:00",
            },
        )
        # Partner's event 14:00–17:00 MUST NOT shrink self.user's free slots
        await repo.upsert_single_calendar_event(
            self.db,
            self.partner_id,
            "google_oauth",
            {
                "external_uid": "p_ev",
                "title": "Чужая встреча",
                "event_date": "2026-12-30",
                "start_time": "14:00",
                "end_time": "17:00",
            },
        )
        # Request 90-min slots: 09:00–10:00 (60m) must be excluded; 13:00–22:00 remains
        slots = await calendar_service.find_free_slots(
            self.db, self.user, "2026-12-30", duration_min=90, after_hhmm="09:00", before_hhmm="22:00"
        )
        self.assertEqual(len(slots), 1)
        self.assertEqual(slots[0]["start_hhmm"], "13:00")
        self.assertEqual(slots[0]["end_hhmm"], "22:00")
        self.assertEqual(slots[0]["duration_min"], 540)

        # EA tool wraps find_free_slots cleanly
        now = datetime.datetime(2026, 12, 30, 6, 0, tzinfo=datetime.timezone.utc)
        tool_out = await ea_agent_service._execute_tool(
            self.db,
            self.user,
            ToolCall(id="fs1", name="find_free_slots", arguments={"date": "2026-12-30", "duration_min": 60}),
            inbox_id=1,
            now_utc=now,
            llm_client_instance=SimpleNamespace(),
            actions_created=[],
        )
        self.assertTrue(tool_out["ok"])
        self.assertEqual(tool_out["slots"][0]["start_hhmm"], "09:00")
        self.assertEqual(tool_out["slots"][1]["start_hhmm"], "13:00")

    async def test_compare_shopping_prices_honest_and_student_blocked(self) -> None:
        now = datetime.datetime(2026, 12, 30, 6, 0, tzinfo=datetime.timezone.utc)

        async def _fake_web(_sys: str, q: str, **_kw):
            return SimpleNamespace(
                ok=True,
                error="",
                data={
                    "summary": f"В Москве паста и соус дешевле в Самокате (~320 ₽) vs Лавка (~390 ₽). Запрос: {q}",
                    "options": [{"store": "Самокат", "price_approx": "320 ₽"}],
                    "sources": [{"title": "Самокат", "url": "https://samokat.example"}],
                },
            )

        fake_llm = SimpleNamespace(search_web_json=_fake_web)
        res = await ea_agent_service._execute_tool(
            self.db,
            self.user,
            ToolCall(id="p1", name="compare_shopping_prices", arguments={"query": "спагетти, томаты"}),
            inbox_id=1,
            now_utc=now,
            llm_client_instance=fake_llm,
            actions_created=[],
        )
        self.assertTrue(res["ok"])
        self.assertIs(res["ordered"], False)
        self.assertIn("Самокате", res["summary"])
        self.assertEqual(len(res["options"]), 1)

        # Student mode: omitted from schemas AND blocked in executor
        student_schemas = ea_agent_service._build_tool_schemas(student=True)
        self.assertNotIn("compare_shopping_prices", [s["function"]["name"] for s in student_schemas])
        student_user = dict(self.user)
        student_user["profile_mode"] = "student"
        blocked = await ea_agent_service._execute_tool(
            self.db,
            student_user,
            ToolCall(id="p2", name="compare_shopping_prices", arguments={"query": "молоко"}),
            inbox_id=1,
            now_utc=now,
            llm_client_instance=fake_llm,
            actions_created=[],
        )
        self.assertFalse(blocked["ok"])

    async def test_remember_contact_or_fact_persistence_fold_enrichment_and_isolation(self) -> None:
        now = datetime.datetime(2026, 12, 30, 6, 0, tzinfo=datetime.timezone.utc)
        # Save contact + fact via EA tool
        r1 = await ea_agent_service._execute_tool(
            self.db,
            self.user,
            ToolCall(id="c1", name="remember_contact_or_fact", arguments={"kind": "contact", "key": "Вася", "value": "@vasya_dev, клиент"}),
            inbox_id=1,
            now_utc=now,
            llm_client_instance=SimpleNamespace(),
            actions_created=[],
        )
        self.assertTrue(r1["ok"])
        await ea_agent_service._execute_tool(
            self.db,
            self.user,
            ToolCall(id="f1", name="remember_contact_or_fact", arguments={"kind": "fact", "key": "мама", "value": "любит орхидеи"}),
            inbox_id=1,
            now_utc=now,
            llm_client_instance=SimpleNamespace(),
            actions_created=[],
        )

        # Preserved across offline deterministic portrait fallback
        mem_off = await context_builder.refresh_user_portrait_if_needed(
            self.db,
            self.user,
            now_utc=now,
            force=True,
            use_llm=True,
            llm_client_instance=SimpleNamespace(is_configured=lambda: False),
        )
        self.assertIn("Вася", mem_off["portrait_text"])
        self.assertIn("орхидеи", mem_off["portrait_text"])

        # Preserved across LLM portrait fold
        async def _fake_fold(_sys: str, _usr: str, **_kw):
            return SimpleNamespace(
                ok=True,
                text="Что важно:\n• Спокойный ритм\nПаттерны (силы и триггеры):\n• Любит тихие прогулки\nОткрытые нити:\n• Как прошёл созвон?",
            )

        mem_llm = await context_builder.refresh_user_portrait_if_needed(
            self.db,
            self.user,
            now_utc=now,
            force=True,
            use_llm=True,
            llm_client_instance=SimpleNamespace(is_configured=lambda: True, complete_text=_fake_fold),
        )
        self.assertIn("Люди и факты:", mem_llm["portrait_text"])
        self.assertIn("@vasya_dev", mem_llm["portrait_text"])

        # Enriches draft_message automatically
        draft = await ea_agent_service._execute_tool(
            self.db,
            self.user,
            ToolCall(id="d1", name="draft_message", arguments={"recipient_name": "Вася", "draft_text": "Опоздаю на 15 мин"}),
            inbox_id=1,
            now_utc=now,
            llm_client_instance=SimpleNamespace(),
            actions_created=[],
        )
        self.assertIs(draft["sent"], False)
        self.assertIn("@vasya_dev", draft.get("saved_contact", ""))

        # Partner MUST NOT see self.user's contacts/facts
        p_mem = await repo.get_or_create_profile_memory(self.db, self.partner_id)
        self.assertNotIn("vasya_dev", str(p_mem.get("portrait_text") or ""))
        self.assertNotIn("орхидеи", str(p_mem.get("portrait_text") or ""))

    async def test_propose_update_preference_confirm_validation_and_guards(self) -> None:
        now = datetime.datetime(2026, 12, 30, 6, 0, tzinfo=datetime.timezone.utc)
        inbox_row, _ = await repo.create_inbox_message_if_new(
            self.db,
            user_id=self.uid,
            chat_id=310001,
            telegram_message_id=9101,
            source="text",
            local_date="2026-12-30",
            raw_text="поменяй настройки",
        )
        inbox_id = int(inbox_row["id"])

        # Invalid enum rejected
        bad = await ea_agent_service._execute_tool(
            self.db,
            self.user,
            ToolCall(id="u0", name="propose_update_preference", arguments={"field": "tone", "value": "aggressive"}),
            inbox_id=inbox_id,
            now_utc=now,
            llm_client_instance=SimpleNamespace(),
            actions_created=[],
        )
        self.assertFalse(bad["ok"])

        # Student blocked from meal_profile and food disabled_pulse_slots
        student_user = dict(self.user)
        student_user["profile_mode"] = "student"
        for field, val in (("meal_profile", "omnivore"), ("disabled_pulse_slots", ["lunch"])):
            sb = await ea_agent_service._execute_tool(
                self.db,
                student_user,
                ToolCall(id="sb", name="propose_update_preference", arguments={"field": field, "value": val}),
                inbox_id=inbox_id,
                now_utc=now,
                llm_client_instance=SimpleNamespace(),
                actions_created=[],
            )
            self.assertFalse(sb["ok"])

        # Valid tone, meal_profile, disabled_pulse_slots, pause_days proposals + owner confirm
        cases = [
            ("tone", "soft"),
            ("meal_profile", "omnivore"),
            ("disabled_pulse_slots", ["lunch"]),
            ("pause_days", 3),
        ]
        for idx, (field, val) in enumerate(cases, 1):
            created: list[dict] = []
            prop = await ea_agent_service._execute_tool(
                self.db,
                self.user,
                ToolCall(id=f"u{idx}", name="propose_update_preference", arguments={"field": field, "value": val}),
                inbox_id=inbox_id,
                now_utc=now,
                llm_client_instance=SimpleNamespace(),
                actions_created=created,
            )
            self.assertTrue(prop["ok"])
            self.assertEqual(created[0]["item_kind"], "ea_update_pref")
            self.assertEqual(created[0]["status"], "awaiting_confirm")

            # Stranger confirm blocked!
            ok_stranger, _ = await inbox_service.confirm_inbox_action(self.db, self.partner, int(created[0]["id"]))
            self.assertFalse(ok_stranger)

            # Owner confirm succeeds!
            ok, _msg = await inbox_service.confirm_inbox_action(self.db, self.user, int(created[0]["id"]))
            self.assertTrue(ok)

        w = dict(await repo.get_wellness(self.db, self.uid))
        self.assertEqual(w["tone"], "soft")
        self.assertEqual(w["meal_profile"], "omnivore")
        u_after = dict(await repo.get_user(self.db, self.uid))
        self.assertEqual(json.loads(u_after["disabled_pulse_slots_json"]), ["lunch"])
        self.assertTrue(u_after["pause_until"])

    def test_should_use_ea_agent_sprint31_routing(self) -> None:
        for fast_txt in ("съел яблоко", "встал!", "купить молоко", "привет", "потратил 300 на кофе"):
            self.assertFalse(ea_agent_service.should_use_ea_agent(fast_txt), f"Should stay fast: {fast_txt}")

        for ea_txt in (
            "Когда я свободен в пятницу на час?",
            "Сравни цены на доставку продуктов для пасты",
            "Запомни, что Вася — @vasya_dev, клиент",
            "Выключи обед в пульсе и поменяй тон на мягкий",
        ):
            self.assertTrue(ea_agent_service.should_use_ea_agent(ea_txt), f"Should hit EA: {ea_txt}")


if __name__ == "__main__":
    unittest.main()
