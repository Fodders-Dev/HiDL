"""Tests for Sprint 25: unified HiDL 'Мой день', smart planner windows, rich weekly digest, pulse slots & grace refund, NL fixes, and prod bug fixes."""

from __future__ import annotations

import asyncio
import datetime
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiosqlite
from aiogram.exceptions import TelegramBadRequest

from db import repositories as repo
from db.database import init_db
from handlers import day_agent, pulse, stats, wellness
from llm_client import LLMResult
from scheduler.reminder import ReminderScheduler
from services import (
    analytics_service,
    day_agent_service,
    fitness_nutrition,
    inbox_parser,
    inbox_service,
    karma_service,
    pulse_service,
    weekly_review_service,
)
from utils.profile import get_disabled_pulse_slots
from utils.time import local_date_str, utc_now


class _MemFSM:
    def __init__(self) -> None:
        self.state = None
        self.data: dict = {}

    async def set_state(self, state) -> None:
        self.state = state

    async def get_state(self):
        return self.state

    async def update_data(self, **kwargs) -> None:
        self.data.update(kwargs)

    async def get_data(self) -> dict:
        return dict(self.data)

    async def clear(self) -> None:
        self.state = None
        self.data.clear()


class _FakeMessage:
    def __init__(self, tg_id: int, full_name: str, text: str = "") -> None:
        self.from_user = SimpleNamespace(id=tg_id, first_name=full_name, full_name=full_name)
        self.chat = SimpleNamespace(id=tg_id)
        self.text = text
        self.answers: list[tuple[str, dict]] = []
        self.edits: list[tuple[str, dict]] = []

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append((text, kwargs))

    async def edit_text(self, text: str, **kwargs) -> None:
        self.edits.append((text, kwargs))


class _FakeCallback:
    def __init__(
        self,
        data: str,
        tg_id: int,
        full_name: str,
        *,
        stale_query: bool = False,
    ) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=tg_id, first_name=full_name, full_name=full_name)
        self.message = _FakeMessage(tg_id, full_name)
        self.bot = None
        self.stale_query = stale_query
        self.answered: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False, **kwargs) -> None:
        if self.stale_query:
            raise TelegramBadRequest(
                method="answerCallbackQuery",
                message="Bad Request: query is too old and response timeout expired or query ID is invalid",
            )
        self.answered.append((text, show_alert))


class _FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_message(self, chat_id: int, text: str, **kwargs):
        msg_id = len(self.sent) + 1
        self.sent.append({"chat_id": chat_id, "text": text, "kwargs": kwargs, "message_id": msg_id})
        return SimpleNamespace(chat=SimpleNamespace(id=chat_id), message_id=msg_id)

    async def edit_message_reply_markup(self, **kwargs) -> None:
        return None


class Sprint25Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.db.row_factory = aiosqlite.Row
        await init_db(self.db)
        self.addAsyncCleanup(self.db.close)

    async def test_1_prod_bug_fixes_day_plans_race_water_confirm_and_analytics(self) -> None:
        # 1a. Concurrent day_plans creation (sync_overdue + rollover) causes zero IntegrityError
        uid = await repo.create_user(self.db, 25001, "Артём", "Europe/Moscow", "06:30", "23:30")
        yesterday = "2026-12-12"
        today = "2026-12-13"
        await repo.add_day_plan_item(self.db, uid, yesterday, "Накалить орехи")
        await repo.add_day_plan_item(self.db, uid, "2026-12-11", "Починить ванну")

        await asyncio.gather(
            repo.sync_overdue_day_plan_items(self.db, uid, today),
            repo.sync_overdue_day_plan_items(self.db, uid, today),
            repo.rollover_unfinished_day_plan_items(self.db, uid, yesterday, today),
        )
        items_today = list(await repo.list_day_plan_items(self.db, uid, today))
        self.assertEqual(len(items_today), 2)

        # 1b. water_confirm survives stale TelegramBadRequest & hides karma text when karma_enabled=0
        await repo.update_user_karma_enabled(self.db, uid, False)
        cb_stale = _FakeCallback(f"waterconfirm:{today}:yes", 25001, "Артём", stale_query=True)
        await wellness.water_confirm(cb_stale, self.db)
        self.assertTrue(cb_stale.message.edits)
        self.assertIn("Водный баланс", cb_stale.message.edits[-1][0])
        self.assertNotIn("кармы", cb_stale.message.edits[-1][0])

        # 1c. analytics_service counts removed pantry items (is_active=0) updated in 7d
        item_id = await repo.create_pantry_item(self.db, uid, "Тофу", 1.0, "kg", None, "белок")
        await repo.delete_pantry_item(self.db, uid, item_id)
        rep = await analytics_service.build_retention_report(self.db, now_utc=utc_now())
        self.assertGreaterEqual(int(rep["volume_7d"]["pantry_updated_7d"]), 1)

    async def test_2_meal_clarification_regex_and_pending_meal_refinement(self) -> None:
        # Exact prod failure string + guardrails
        prod_clar = "Кофе без молока, две чайных ложки сахара. Хлеба гр.150. Сыров гр.100"
        self.assertTrue(fitness_nutrition.looks_like_meal_clarification(prod_clar))
        self.assertTrue(fitness_nutrition.looks_like_meal_clarification("2 ложки сметаны и кусок хлеба"))
        self.assertFalse(fitness_nutrition.looks_like_meal_clarification("Привет"))
        self.assertFalse(fitness_nutrition.looks_like_meal_clarification("Напомни купить 150 г сыра"))
        self.assertFalse(fitness_nutrition.looks_like_meal_clarification("Проснулся"))

        uid = await repo.create_user(self.db, 25002, "Наталья", "Asia/Novosibirsk", "06:30", "23:00")
        user = dict(await repo.get_user(self.db, uid))
        now = datetime.datetime(2026, 12, 11, 2, 10, 0)
        local_d = local_date_str(now, "Asia/Novosibirsk")
        est = {
            "ok": True,
            "used_llm": True,
            "title": "Кофе, хлеб и сыры",
            "meal_slot": "breakfast",
            "kcal": 520,
            "protein_g": 20.0,
            "fat_g": 25.0,
            "carbs_g": 52.0,
            "needs_clarification": True,
            "clarification_question": "Сколько хлеба и сыра?",
        }
        await repo.create_pending_meal_clarification(
            self.db,
            uid,
            25002,
            local_d,
            "Завтрак кофе, хлеб, сыр творожный, сыр копченый. Общий вес 200гр.",
            est["title"],
            est["meal_slot"],
            est,
            est["clarification_question"],
            source="text",
        )
        await self.db.execute(
            "UPDATE pending_meal_clarifications SET created_at = ?, auto_commit_after = ? WHERE user_id = ?",
            (
                (now - datetime.timedelta(minutes=1)).isoformat(),
                (now + datetime.timedelta(minutes=9)).isoformat(),
                uid,
            ),
        )
        await self.db.commit()

        refined_mock = AsyncMock(
            return_value={
                "ok": True,
                "used_llm": True,
                "title": "Кофе с сахаром, хлеб 150 г и сыры 100 г",
                "meal_slot": "breakfast",
                "kcal": 710,
                "protein_g": 31.0,
                "fat_g": 29.0,
                "carbs_g": 82.0,
                "source": "text",
                "lookup_source": "",
            }
        )
        with patch("services.fitness_nutrition.parse_meal_input", refined_mock):
            outcome = await inbox_service.capture_and_process_text(
                self.db,
                user,
                chat_id=25002,
                message_id=101,
                text=prod_clar,
                now_utc=now,
            )

        self.assertEqual(outcome.status, "processed")
        self.assertIn("Уточнила и записала", outcome.reply_text)
        self.assertIn("710 ккал", outcome.reply_text)
        meals = await repo.list_meal_logs(self.db, uid, local_d)
        self.assertEqual(len(meals), 1)
        self.assertAlmostEqual(float(meals[0]["kcal"]), 710.0)
        journal = await repo.list_journal_entries(self.db, uid, limit=5)
        self.assertEqual(len(journal), 0)

    async def test_3_smart_planner_biological_windows_timezone_city_and_unified_ui(self) -> None:
        # Novosibirsk timezone -> Новосибирск city by default
        uid = await repo.create_user(self.db, 25003, "Наталья", "Asia/Novosibirsk", "06:30", "23:00")
        prof = await repo.get_or_create_agent_profile(self.db, uid)
        self.assertEqual(prof["city"], "Новосибирск")

        # Moscow user building schedule at 21:37 MSK MUST NOT place Breakfast/Lunch/Workout or walk
        m_uid = await repo.create_user(self.db, 25004, "Артём", "Europe/Moscow", "06:30", "23:30")
        m_user = dict(await repo.get_user(self.db, m_uid))
        late_utc = datetime.datetime(2026, 12, 8, 18, 37, 0)  # 21:37 MSK
        late_date = local_date_str(late_utc, "Europe/Moscow")
        await repo.add_day_plan_item(self.db, m_uid, late_date, "Собрать и отправить посылку на почту")

        late_plan = await day_agent_service.build_day_schedule(
            self.db,
            m_user,
            local_date=late_date,
            now_utc=late_utc,
            force_rebuild=True,
            use_llm=False,
        )
        late_titles = [str(b.get("title") or "") for b in late_plan["blocks"]]
        late_kinds = [str(b.get("block_kind") or "") for b in late_plan["blocks"]]
        self.assertFalse(any("Завтрак" in t for t in late_titles), late_titles)
        self.assertFalse(any("Обед" in t for t in late_titles), late_titles)
        self.assertNotIn("workout", late_kinds)
        self.assertFalse(any("прогулка" in t.lower() for t in late_titles), late_titles)
        self.assertFalse(any("почт" in t.lower() for t in late_titles), late_titles)
        self.assertIn("rest", late_kinds)

        # Morning schedule skips disabled lunch AND already-eaten breakfast
        await repo.update_user_disabled_pulse_slots(self.db, m_uid, ["lunch"])
        morning_utc = datetime.datetime(2026, 12, 9, 4, 30, 0)  # 07:30 MSK
        morning_date = local_date_str(morning_utc, "Europe/Moscow")
        await repo.add_meal_log(
            self.db, m_uid, morning_date, "Овсянка", meal_slot="breakfast", kcal=350, protein_g=12, fat_g=8, carbs_g=55
        )
        m_user = dict(await repo.get_user(self.db, m_uid))
        morn_plan = await day_agent_service.build_day_schedule(
            self.db,
            m_user,
            local_date=morning_date,
            now_utc=morning_utc,
            force_rebuild=True,
            use_llm=False,
        )
        meal_titles = [b["title"] for b in morn_plan["blocks"] if b["block_kind"] == "meal"]
        self.assertFalse(any("Завтрак" in t for t in meal_titles), meal_titles)
        self.assertFalse(any("Обед" in t for t in meal_titles), meal_titles)
        self.assertTrue(any("Ужин" in t for t in meal_titles), meal_titles)

        # Unified "🧭 Мой день" branding + /weekly_report alias
        hub_txt, _ = await day_agent.render_agent_hub(self.db, m_user, now_utc=morning_utc)
        self.assertIn("Мой день", hub_txt)
        self.assertNotIn("Личный Агент дня", hub_txt)

        rep_msg = _FakeMessage(25004, "Артём", text="/weekly_report")
        await stats.weekly_report(rep_msg, self.db)
        self.assertIn("Итоги недели", rep_msg.answers[-1][0])

    async def test_4_rich_weekly_review_and_sunday_delivery(self) -> None:
        uid = await repo.create_user(self.db, 25005, "Лера", "Europe/Moscow", "08:00", "23:00")
        hid = await repo.get_or_create_household(self.db, uid)
        pid = await repo.create_user(self.db, 25006, "Макс", "Europe/Moscow", "08:00", "23:00")
        await repo.set_user_household(self.db, pid, hid)
        user = dict(await repo.get_user(self.db, uid))
        partner = dict(await repo.get_user(self.db, pid))

        sun_utc = datetime.datetime(2026, 12, 13, 16, 30, 0)  # Sunday 19:30 MSK
        sun_date = local_date_str(sun_utc, "Europe/Moscow")

        # Seed done task, stale task (>5d), 3 ignored lunch checkins, fridge item, shared chore, and partner secret
        done_id = await repo.add_day_plan_item(self.db, uid, sun_date, "Разобрать архив фото")
        await repo.mark_day_plan_item_done(self.db, done_id, done=True)
        stale_id = await repo.add_day_plan_item(self.db, uid, "2026-12-01", "Сходить к терапевту")
        await self.db.execute(
            "UPDATE day_plan_items SET created_at = '2026-12-01T10:00:00' WHERE id = ?",
            (stale_id,),
        )
        for day_s in ("2026-12-10", "2026-12-11", "2026-12-12"):
            chk = await repo.upsert_pulse_checkin(
                self.db, uid, day_s, "lunch", "food", f"{day_s}T10:00:00", f"{day_s}T10:00:00"
            )
            await repo.update_pulse_checkin(self.db, int(chk["id"]), status="ignored", resolved_at_utc=f"{day_s}T11:00:00")
        await repo.create_pantry_item(self.db, uid, "Молоко овсяное", 1.0, "l", "2026-12-01", "напитки")

        # Partner shared regular task done + private diary that MUST NOT leak
        await repo.upsert_regular_task(self.db, pid, "Помыть полы", 7, None, sun_date)
        p_regs = await repo.list_regular_tasks(self.db, pid, due_only=False, local_date=sun_date)
        rt_id = int(p_regs[0]["id"])
        await repo.mark_regular_done(self.db, pid, rt_id, sun_date, actor_name="Макс")
        await repo.create_journal_entry(
            self.db,
            user_id=pid,
            entry_type="diary",
            entry_date=sun_date,
            source="text",
            user_text="Секретный личный дневник партнёра XYZ",
            title="Секрет Макса XYZ",
        )
        await self.db.commit()

        # Offline deterministic synthesis
        off_rev = await weekly_review_service.build_weekly_review(
            self.db, user, now_utc=sun_utc, use_llm=False
        )
        txt = off_rev["text_html"]
        self.assertIn("Разобрать архив фото", txt)
        self.assertIn("Сходить к терапевту", txt)
        self.assertIn("Обед", txt)
        self.assertIn("Наш дом (вместе):", txt)
        self.assertNotIn("Секрет Макса XYZ", txt)
        self.assertTrue(off_rev["has_stale"])
        self.assertTrue(off_rev["mod_kitchen"])

        # Mocked LLM synthesis
        fake_llm = SimpleNamespace(
            is_configured=lambda: True,
            complete_json=AsyncMock(
                return_value=LLMResult(
                    ok=True,
                    data={
                        "headline": "Спокойная неделя с хорошим фокусом на делах.",
                        "wins": ["Закрыт архив фото и общие домашние дела"],
                        "friction": ["Обед выпал 3 раза — проверь слоты дня"],
                        "next_week": ["Записаться к терапевту в понедельник"],
                    },
                )
            ),
        )
        llm_rev = await weekly_review_service.build_weekly_review(
            self.db, user, now_utc=sun_utc, use_llm=True, llm_client_instance=fake_llm
        )
        self.assertTrue(llm_rev["used_llm"])
        self.assertIn("Спокойная неделя с хорошим фокусом", llm_rev["text_html"])

        # Sunday auto-delivery runs for adults with proactive_enabled=0, skips weekly_digest_enabled=0 & non-proactive student
        await repo.update_user_weekly_digest_enabled(self.db, pid, False)
        stu_id = await repo.create_user(self.db, 25007, "Дима", "Europe/Moscow", "08:00", "23:00")
        await repo.update_user_profile_mode(self.db, stu_id, "student")

        bot = _FakeBot()
        sched = ReminderScheduler(bot, self.db)
        with patch("services.weekly_review_service.default_llm_client.is_configured", return_value=False):
            c1 = await sched._tick_weekly_review(now_utc=sun_utc)  # noqa: SLF001
            c2 = await sched._tick_weekly_review(now_utc=sun_utc)  # noqa: SLF001
        self.assertEqual(c1, 1)
        self.assertEqual(c2, 0)
        self.assertEqual(len(bot.sent), 1)
        self.assertEqual(bot.sent[0]["chat_id"], 25005)
        self.assertNotIn("bad_stub", str(partner.get("name")))

    async def test_5_pulse_slots_grace_refund_and_nl_inbox_fixes(self) -> None:
        uid = await repo.create_user(self.db, 25008, "Наталья", "Europe/Moscow", "06:30", "23:30")
        user = dict(await repo.get_user(self.db, uid))
        now = datetime.datetime(2026, 12, 13, 8, 0, 0)  # 11:00 MSK
        local_d = local_date_str(now, "Europe/Moscow")

        # 5a. One-off skip MUST NOT permanently disable lunch
        out_once = await inbox_service.capture_and_process_text(
            self.db, user, chat_id=25008, message_id=201, text="Сегодня не буду обедать", now_utc=now
        )
        user = dict(await repo.get_user(self.db, uid))
        self.assertNotIn("lunch", get_disabled_pulse_slots(user))
        self.assertIsNotNone(out_once)

        # Seed open pending lunch checkin and test habitual "Я не обедаю"
        lunch_chk = await repo.upsert_pulse_checkin(
            self.db, uid, local_d, "lunch", "food", now.isoformat(), now.isoformat()
        )
        out_habit = await inbox_service.capture_and_process_text(
            self.db, user, chat_id=25008, message_id=202, text="Я не обедаю", now_utc=now
        )
        user = dict(await repo.get_user(self.db, uid))
        self.assertIn("lunch", get_disabled_pulse_slots(user))
        self.assertIn("Отключила слот", out_habit.reply_text)
        lunch_after = await repo.get_pulse_checkin_by_id(self.db, int(lunch_chk["id"]))
        self.assertEqual(lunch_after["status"], "skipped")
        daily_slots = pulse_service.compute_daily_slots(user, None, local_d)
        self.assertNotIn("lunch", {s["slot_key"] for s in daily_slots})

        # Pulse slots menu toggle callback
        cb_slot = _FakeCallback("pulse:slot_toggle:lunch", 25008, "Наталья")
        await pulse.cb_pulse_slot_toggle(cb_slot, self.db)
        user = dict(await repo.get_user(self.db, uid))
        self.assertNotIn("lunch", get_disabled_pulse_slots(user))

        # 5b. 60-min grace window refund after ignored penalty
        chk_ign = await repo.upsert_pulse_checkin(
            self.db, uid, local_d, "dinner", "food", now.isoformat(), now.isoformat()
        )
        await karma_service.record_karma_event(
            self.db, user, domain="food", event_type="checkin_ignored", delta=-10, reason="Игнор Ужина", now_utc=now
        )
        await repo.update_pulse_checkin(
            self.db, int(chk_ign["id"]), status="ignored", resolved_at_utc=now.isoformat()
        )
        grace_res = await pulse_service.complete_checkin(
            self.db, user, int(chk_ign["id"]), now_utc=now + datetime.timedelta(seconds=25)
        )
        self.assertTrue(grace_res["ok"])
        self.assertTrue(grace_res["grace_refunded"])
        self.assertEqual(grace_res["karma"]["delta"], 10)
        # Repeat call cannot double-refund
        repeat_res = await pulse_service.complete_checkin(
            self.db, user, int(chk_ign["id"]), now_utc=now + datetime.timedelta(seconds=50)
        )
        self.assertTrue(repeat_res["already_resolved"])
        self.assertFalse(repeat_res.get("grace_refunded", False))

        # 5c. "Проснулся и позавтракал" -> both wake + breakfast offline AND via LLM guardrail
        parsed_off = await inbox_parser.analyze_inbox_text(
            "Проснулся и позавтракал",
            now,
            "Europe/Moscow",
            llm_client_instance=SimpleNamespace(is_configured=lambda: False),
        )
        slots_off = [(it.kind, it.category, it.title) for it in parsed_off.items]
        self.assertEqual(len(slots_off), 2, slots_off)
        self.assertIn(("pulse_log", "wake", "Подъём"), slots_off)
        self.assertIn(("pulse_log", "breakfast", "Завтрак"), slots_off)

        llm_half = SimpleNamespace(
            is_configured=lambda: True,
            complete_json=AsyncMock(
                return_value=LLMResult(
                    ok=True,
                    data={
                        "intent": "capture",
                        "query_type": "none",
                        "items": [
                            {
                                "kind": "pulse_log",
                                "category": "breakfast",
                                "title": "Breakfast",
                                "source_quote": "позавтракал",
                            }
                        ],
                    },
                )
            ),
        )
        parsed_llm = await inbox_parser.analyze_inbox_text(
            "Проснулся и позавтракал", now, "Europe/Moscow", llm_client_instance=llm_half
        )
        slots_llm = [(it.kind, it.category, it.title) for it in parsed_llm.items]
        self.assertIn(("pulse_log", "wake", "Подъём"), slots_llm)
        self.assertIn(("pulse_log", "breakfast", "Завтрак"), slots_llm)

        # 5d. Household regular_tasks completion from inbox ("Поменял постельное белье.", "полотенца чистые")
        await repo.ensure_regular_tasks(self.db, uid, local_d)
        await inbox_service.capture_and_process_text(
            self.db,
            user,
            chat_id=25008,
            message_id=203,
            text="Поменял постельное белье.",
            now_utc=now,
            llm_client_instance=SimpleNamespace(is_configured=lambda: False),
        )
        await inbox_service.capture_and_process_text(
            self.db,
            user,
            chat_id=25008,
            message_id=204,
            text="полотенца чистые",
            now_utc=now,
            llm_client_instance=SimpleNamespace(is_configured=lambda: False),
        )
        regs = {r["title"]: r for r in await repo.list_regular_tasks(self.db, uid, due_only=False, local_date=local_d)}
        self.assertEqual(regs["Постельное бельё"]["last_done_date"], local_d)
        self.assertEqual(regs["Полотенца"]["last_done_date"], local_d)


if __name__ == "__main__":
    unittest.main()
