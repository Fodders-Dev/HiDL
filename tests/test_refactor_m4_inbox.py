"""Regression & golden-suite tests for M4 Inbox parser and service refactoring."""

from __future__ import annotations

import ast
import datetime
import json
import pathlib
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiosqlite

from db import repositories as repo
from db.database import init_db
from llm_client import LLMClient, LLMResult
from services import inbox_parser, inbox_service
from utils.user import ensure_user


class _OfflineLLM(LLMClient):
    def is_configured(self) -> bool:
        return False


class _StubLLM(LLMClient):
    def __init__(self, result: LLMResult):
        super().__init__()
        self._result = result

    def is_configured(self) -> bool:
        return True

    async def complete_json(self, system_prompt: str, user_prompt: str, **kwargs) -> LLMResult:
        return self._result

    async def complete_text(self, system_prompt: str, user_prompt: str, **kwargs) -> LLMResult:
        return self._result


class M4InboxStaticTests(unittest.TestCase):
    def test_zero_inline_re_calls_and_zero_utcnow(self) -> None:
        root = pathlib.Path(__file__).resolve().parent.parent
        for rel in ("services/inbox_parser.py", "services/inbox_service.py"):
            src = (root / rel).read_text(encoding="utf-8")
            self.assertNotIn("utcnow()", src, f"Forbidden utcnow() in {rel}")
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


class M4InboxGoldenParserTests(unittest.IsolatedAsyncioTestCase):
    async def test_golden_52_russian_phrases_and_temporal(self) -> None:
        now_utc = datetime.datetime(2026, 11, 25, 10, 0, 0)
        tz = "Europe/Moscow"
        llm = _OfflineLLM()

        # (phrase, expected_intent, expected_query_type, expected_item_kinds)
        golden_cases: list[tuple[str, str, str, list[str]]] = [
            (
                "Надо заняться поздравлением папе, дома закончилась гречка. Сегодня устал после уроков. Ещё придумал идею для игрового бота.",
                "capture",
                "none",
                ["task", "shopping", "diary", "idea"],
            ),
            ("Напомни завтра в 12:00 поздравить друга", "capture", "none", ["reminder"]),
            ("Напомни в 8 позвонить врачу", "capture", "none", ["reminder"]),
            ("Напомни через полчаса выпить воду", "capture", "none", ["reminder"]),
            ("Напомни через 2 часа проверить почту", "capture", "none", ["reminder"]),
            ("Сколько варить гречку?", "query", "advice", []),
            ("Напомни в пятницу в 18:30 забрать посылку", "capture", "none", ["reminder"]),
            ("Напомни 19.11.2026 в 09:00 сдать отчёт", "capture", "none", ["reminder"]),
            ("Напомни потом оплатить счёт", "capture", "none", ["reminder"]),
            ("Запиши в календарь завтра в 15:00 стоматолог на час", "capture", "none", ["calendar_event"]),
            ("Поставь встречу в субботу с 11:00 до 12:30 кофе с Олей", "capture", "none", ["calendar_event"]),
            ("Завтра в 16:00 зубной", "capture", "none", ["calendar_event"]),
            ("Купить овсяное молоко и бананы", "capture", "none", ["shopping", "shopping"]),
            ("Закончились яйца и сыр дома", "capture", "none", ["shopping", "shopping"]),
            ("Надо купить 2 пачки тофу", "capture", "none", ["shopping"]),
            ("Гречка нашлась, убери из покупок", "capture", "none", ["shopping_remove"]),
            ("Купил тофу и гречку", "capture", "none", ["pantry_add", "pantry_add"]),
            ("Убери молоко из холодильника", "capture", "none", ["pantry_remove"]),
            ("Потратил 450 рублей на кофе", "capture", "none", ["expense"]),
            ("Купил наушники за 3200", "capture", "none", ["expense"]),
            ("Съел овсянку с бананом 300 г", "capture", "none", ["meal_log"]),
            ("Выпил капучино на овсяном в Surf Coffee", "capture", "none", ["meal_log"]),
            ("На обед был борщ со сметаной", "capture", "none", ["meal_log"]),
            ("Взвесился 84.8, жир 22.1, мышцы 61", "capture", "none", ["weight_log"]),
            ("Сделал 20 минут с гантелями", "capture", "none", ["workout_log"]),
            ("Пробежал 30 мин на дорожке", "capture", "none", ["workout_log"]),
            ("Я уже позавтракал", "capture", "none", ["pulse_log"]),
            ("Выпил стакан воды", "capture", "none", ["pulse_log"]),
            ("Почистил зубы", "capture", "none", ["pulse_log"]),
            ("Ложусь спать", "capture", "none", ["pulse_log"]),
            ("Вот только сейчас проснулся! Завтра подъёмы будут в 6:30!", "capture", "none", ["pulse_log", "shift_wake"]),
            ("Завтра без будильника", "capture", "none", ["shift_wake"]),
            ("Сегодня ложусь в 00:30", "capture", "none", ["shift_bedtime"]),
            ("Перенеси хвосты на завтра", "capture", "none", ["rollover_tasks"]),
            ("Удали задачу починить ванну", "capture", "none", ["task_delete"]),
            ("Удали напоминание про магний", "capture", "none", ["reminder_delete"]),
            ("Хочу когда-нибудь написать книгу", "capture", "none", ["idea"]),
            ("Надо до конца года выучить испанский", "capture", "none", ["idea"]),
            ("Надо когда-нибудь разобрать балкон", "capture", "none", ["idea"]),
            ("Уже оплатил интернет", "capture", "none", ["done"]),
            ("Сейчас еду на занятия", "capture", "none", ["diary"]),
            ("Привет", "chat", "none", []),
            ("Спасибо большое!", "chat", "none", []),
            ("Что у меня на сегодня?", "query", "today", []),
            ("Что купить?", "query", "shopping", []),
            ("Что приготовить на ужин?", "query", "food", []),
            ("Сколько калорий осталось?", "query", "kbju", []),
            ("Думаю съесть мороженое, норм?", "query", "meal_check", []),
            ("Где лежит загранпаспорт?", "query", "vault", []),
            ("Что надеть сегодня?", "query", "wardrobe", []),
            ("Что в холодильнике?", "query", "pantry", []),
            ("Какая у меня карма?", "query", "karma", []),
            ("Что у меня в календаре?", "query", "calendar", []),
            ("Что я писал про папу?", "query", "diary", []),
            ("Куда сходить на выходных?", "query", "culture", []),
            ("Что мне сейчас делать?", "query", "agent", []),
            ("Дай совет, за что взяться", "query", "advice", []),
            ("Очень тревожно и не могу заснуть", "support", "none", ["diary"]),
        ]
        self.assertGreaterEqual(len(golden_cases), 52)

        for phrase, exp_intent, exp_qt, exp_kinds in golden_cases:
            res = await inbox_parser.analyze_inbox_text(phrase, now_utc, tz, llm_client_instance=llm)
            self.assertEqual(res.intent, exp_intent, f"intent mismatch for: {phrase}")
            self.assertEqual(res.query_type, exp_qt, f"query_type mismatch for: {phrase}")
            self.assertEqual([it.kind for it in res.items], exp_kinds, f"kinds mismatch for: {phrase}")

        # Verify resolved schedule specifics on key temporal cases
        s_rel = inbox_parser.resolve_temporal_expression("", "", "Напомни через 45 минут выключить плиту", now_utc, tz)
        self.assertFalse(s_rel.is_ambiguous)
        self.assertEqual(s_rel.resolved_date, "2026-11-25")
        self.assertEqual(s_rel.resolved_time, "13:45")

        s_ampm = inbox_parser.resolve_temporal_expression("", "", "в 8 позвонить", now_utc, tz)
        self.assertTrue(s_ampm.is_ambiguous)
        self.assertEqual(s_ampm.ambiguity_reason, "ambiguous_ampm")
        self.assertEqual(s_ampm.candidate_times, ["08:00", "20:00"])

        s_date = inbox_parser.resolve_temporal_expression("", "", "05.12 в 09:30 врач", now_utc, tz)
        self.assertFalse(s_date.is_ambiguous)
        self.assertEqual(s_date.resolved_date, "2026-12-05")
        self.assertEqual(s_date.resolved_time, "09:30")

        # Guardrails direct verification
        g_wish = inbox_parser._apply_guardrails(
            inbox_parser.ParsedInboxItem(kind="task", title="Купить яхту", source_quote="Хочу когда-нибудь купить яхту"),
            now_utc=now_utc,
            tz_str=tz,
        )
        self.assertEqual(g_wish.kind, "idea")

        g_status = inbox_parser._apply_guardrails(
            inbox_parser.ParsedInboxItem(kind="task", title="Еду", source_quote="Сейчас еду на работу"),
            now_utc=now_utc,
            tz_str=tz,
        )
        self.assertEqual(g_status.kind, "diary")

        g_pulse_to_meal = inbox_parser._apply_guardrails(
            inbox_parser.ParsedInboxItem(kind="pulse_log", title="Обед", source_quote="Съел борщ с хлебом"),
            now_utc=now_utc,
            tz_str=tz,
        )
        self.assertEqual(g_pulse_to_meal.kind, "meal_log")


class M4InboxServicePersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.db.row_factory = aiosqlite.Row
        self.addAsyncCleanup(self.db.close)
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)
        self.tg_id = 884001
        self.user = await ensure_user(self.db, self.tg_id, "Тест М4")
        await repo.update_user_timezone(self.db, int(self.user["id"]), "Europe/Moscow")
        self.user = dict(await repo.get_user(self.db, int(self.user["id"])))
        self.uid = int(self.user["id"])
        self.now = datetime.datetime(2026, 11, 25, 10, 0, 0)
        inbox_service.clear_dialog_history()

    async def asyncTearDown(self) -> None:
        inbox_service.clear_dialog_history()

    async def test_persist_and_rollback_all_domains(self) -> None:
        llm = _OfflineLLM()
        local_date = "2026-11-25"

        # Seed budget category for expense limit test
        await repo.upsert_budget_category(self.db, self.uid, "кофе", 300.0)
        # Seed shopping item for pantry_add sync
        await repo.create_shopping_item(self.db, self.uid, "Тофу", qty=1, unit="шт", scope="household")
        # Seed open task for 'done' completion
        open_tid = await repo.add_day_plan_item(self.db, self.uid, local_date, "Оплатить интернет")

        # 1. Expense with limit exceeded + Undo
        out_exp = await inbox_service.capture_and_process_text(
            self.db, self.user, chat_id=self.tg_id, message_id=101,
            text="Потратил 450 рублей на кофе", now_utc=self.now, llm_client_instance=llm,
        )
        self.assertEqual(out_exp.actions[0]["item_kind"], "expense")
        exp_payload = json.loads(out_exp.actions[0]["payload_json"])
        self.assertTrue(exp_payload["limit_exceeded"])
        self.assertIn("лимит", out_exp.reply_text.lower())
        await inbox_service.undo_inbox_message(self.db, self.user, out_exp.inbox_id)
        cur_exp = await self.db.execute("SELECT id FROM expenses WHERE user_id = ?", (self.uid,))
        self.assertEqual(len(await cur_exp.fetchall()), 0)

        # 2. Pantry add (weight priority + shopping sync) & Undo restores shopping item
        out_pa = await inbox_service.capture_and_process_text(
            self.db, self.user, chat_id=self.tg_id, message_id=102,
            text="Купил тофу", now_utc=self.now, llm_client_instance=llm,
        )
        self.assertEqual(out_pa.actions[0]["item_kind"], "pantry_add")
        self.assertEqual(len(await repo.list_shopping_items(self.db, self.uid, scope="household")), 0)
        pantry_rows = await repo.list_pantry_items(self.db, self.uid)
        self.assertEqual(len(pantry_rows), 1)
        await inbox_service.undo_inbox_message(self.db, self.user, out_pa.inbox_id)
        self.assertEqual(len(await repo.list_pantry_items(self.db, self.uid)), 0)
        self.assertEqual(len(await repo.list_shopping_items(self.db, self.uid, scope="household")), 1)
        self.assertEqual(inbox_service._resolve_pantry_qty_unit(2.0, "пач", "2 пачки по 250 г"), (500.0, "g"))

        # 3. Pantry remove: partial + not_found + eaten fallback to meal_log
        await repo.upsert_pantry_item_with_meta(self.db, self.uid, "Молоко", amount=1000, unit="ml")
        inbox_row_pr_dict, _ = await repo.create_inbox_message_if_new(
            self.db,
            user_id=self.uid,
            chat_id=self.tg_id,
            telegram_message_id=103,
            source="text",
            local_date=local_date,
            raw_text="убери 250 мл молока и убери несуществующее",
            status="received",
        )
        inbox_row_pr = int(inbox_row_pr_dict["id"])
        parsed_pr = inbox_parser.InboxParseResult(
            items=[
                inbox_parser.ParsedInboxItem(kind="pantry_remove", title="Молоко", source_quote="убери 250 мл молока"),
                inbox_parser.ParsedInboxItem(kind="pantry_remove", title="Несуществующее", source_quote="убери несуществующее"),
                inbox_parser.ParsedInboxItem(kind="pantry_remove", title="Овсянка", source_quote="съел овсянку 200 г"),
            ],
            used_llm=False,
        )
        acts_pr, _ = await inbox_service._persist_parsed_items(
            self.db, self.user, dict(inbox_row_pr_dict),
            parsed_pr, local_date, now_utc=self.now, llm_client_instance=llm,
        )
        self.assertEqual([a["item_kind"] for a in acts_pr], ["pantry_remove", "pantry_remove", "meal_log"])
        self.assertEqual(acts_pr[1]["status"], "skipped")
        await inbox_service.undo_inbox_message(self.db, self.user, inbox_row_pr)
        milk_after = await repo.find_pantry_item_by_name(self.db, self.uid, "Молоко")
        self.assertAlmostEqual(float(milk_after["amount"]), 1000.0)

        # 4. Done closes task + karma, Undo reopens task + reverts karma
        out_done = await inbox_service.capture_and_process_text(
            self.db, self.user, chat_id=self.tg_id, message_id=104,
            text="Выполнил задачу оплатить интернет", now_utc=self.now, llm_client_instance=llm,
        )
        self.assertEqual(out_done.actions[0]["item_kind"], "done")
        done_payload = json.loads(out_done.actions[0]["payload_json"])
        self.assertEqual(done_payload.get("completed_task_id"), open_tid)
        await inbox_service.undo_inbox_message(self.db, self.user, out_done.inbox_id)
        tasks_now = [dict(r) for r in await repo.list_day_plan_items(self.db, self.uid, local_date)]
        self.assertEqual(tasks_now[0]["done"], 0)
        k_state = await repo.get_or_create_karma_state(self.db, self.uid)
        self.assertEqual(int(k_state["score"]), 70)

        # 5. Weight + Workout + Rollover + ShiftBedtime + Confirm/Reject
        out_ww = await inbox_service.capture_and_process_text(
            self.db, self.user, chat_id=self.tg_id, message_id=105,
            text="Взвесился 84.5; Сделал 20 минут с гантелями; Перенеси хвосты на завтра; Сегодня ложусь в 00:30",
            now_utc=self.now, llm_client_instance=llm,
        )
        kinds_ww = [a["item_kind"] for a in out_ww.actions]
        self.assertEqual(kinds_ww, ["weight_log", "workout_log", "rollover_tasks", "shift_bedtime"])
        roll_act = next(a for a in out_ww.actions if a["item_kind"] == "rollover_tasks")
        bed_act = next(a for a in out_ww.actions if a["item_kind"] == "shift_bedtime")
        ok_roll, msg_roll = await inbox_service.confirm_inbox_action(self.db, self.user, int(roll_act["id"]), now_utc=self.now)
        self.assertTrue(ok_roll)
        self.assertIn("Перенесла", msg_roll)
        ok_rej = await inbox_service.reject_inbox_action(self.db, self.user, int(bed_act["id"]))
        self.assertTrue(ok_rej)
        await inbox_service.undo_inbox_message(self.db, self.user, out_ww.inbox_id)
        self.assertIsNone(await repo.get_latest_weight(self.db, self.uid))

        # 6. Calendar event & Clarification resolution (both calendar and reminder + as_task + drop)
        out_cal_clar = await inbox_service.capture_and_process_text(
            self.db, self.user, chat_id=self.tg_id, message_id=106,
            text="Запиши в календарь завтра стоматолог", now_utc=self.now, llm_client_instance=llm,
        )
        self.assertEqual(out_cal_clar.status, "needs_clarification")
        clar_act = out_cal_clar.clarifications[0]
        resolved_cal = await inbox_service.resolve_clarification_action(
            self.db, self.user, int(clar_act["id"]), resolved_date="2026-11-26", resolved_time="15:00", now_utc=self.now,
        )
        self.assertEqual(resolved_cal["item_kind"], "calendar_event")
        await inbox_service.undo_inbox_message(self.db, self.user, out_cal_clar.inbox_id)

        out_rem_clar = await inbox_service.capture_and_process_text(
            self.db, self.user, chat_id=self.tg_id, message_id=107,
            text="Напомни завтра позвонить другу", now_utc=self.now, llm_client_instance=llm,
        )
        resolved_task = await inbox_service.resolve_clarification_action(
            self.db, self.user, int(out_rem_clar.clarifications[0]["id"]), as_task=True, now_utc=self.now,
        )
        self.assertEqual(resolved_task["item_kind"], "task")

        # 7. Shift wake no_alarm + rename + reclassify + delete_inbox_action
        out_noalarm = await inbox_service.capture_and_process_text(
            self.db, self.user, chat_id=self.tg_id, message_id=108,
            text="Завтра без будильника", now_utc=self.now, llm_client_instance=llm,
        )
        self.assertEqual(out_noalarm.actions[0]["item_kind"], "shift_wake")
        u_after = dict(await repo.get_user(self.db, self.uid))
        self.assertEqual(u_after["day_off_date"], "2026-11-26")
        await inbox_service.delete_inbox_action(self.db, u_after, int(out_noalarm.actions[0]["id"]))
        u_reverted = dict(await repo.get_user(self.db, self.uid))
        self.assertFalse(u_reverted.get("day_off_date"))

        # Reclassify & Rename
        out_rec = await inbox_service.capture_and_process_text(
            self.db, self.user, chat_id=self.tg_id, message_id=109,
            text="Надо проверить почту", now_utc=self.now, llm_client_instance=llm,
        )
        aid = int(out_rec.actions[0]["id"])
        reclassed = await inbox_service.reclassify_inbox_action(self.db, self.user, aid, "idea", now_utc=self.now)
        self.assertEqual(reclassed["item_kind"], "idea")
        renamed = await inbox_service.rename_inbox_action(self.db, self.user, aid, "Проверить рабочую почту")
        self.assertEqual(renamed["title"], "Проверить рабочую почту")

        # 8. Recipe capture & student-mode remapping (incl. pantry_use / meal_done)
        recipe_txt = (
            "Запиши рецепт: Овсянка с бананом.\n"
            "Ингредиенты:\n- овсянка 60 г\n- банан 100 г\n"
            "Приготовление:\n1. Сварить овсянку и добавить банан."
        )
        out_recipe = await inbox_service.capture_and_process_text(
            self.db, self.user, chat_id=self.tg_id, message_id=110,
            text=recipe_txt, now_utc=self.now, llm_client_instance=llm,
        )
        self.assertEqual(out_recipe.actions[0]["item_kind"], "recipe_add")
        await inbox_service.undo_inbox_message(self.db, self.user, out_recipe.inbox_id)

        student_user = dict(self.user)
        student_user["profile_mode"] = "student"
        inbox_st_row, _ = await repo.create_inbox_message_if_new(
            self.db,
            user_id=self.uid,
            chat_id=self.tg_id,
            telegram_message_id=111,
            source="text",
            local_date=local_date,
            raw_text="тест ученика",
            status="received",
        )
        parsed_st = inbox_parser.InboxParseResult(
            items=[
                inbox_parser.ParsedInboxItem(kind="shopping", title="Тетрадь", source_quote="купить тетрадь"),
                inbox_parser.ParsedInboxItem(kind="pantry_use", title="Сыр", source_quote="использовал сыр"),
                inbox_parser.ParsedInboxItem(kind="meal_done", title="Обед", source_quote="поел"),
                inbox_parser.ParsedInboxItem(kind="expense", title="Книга", source_quote="потратил 500", amount=500),
            ],
            used_llm=False,
        )
        acts_st, _ = await inbox_service._persist_parsed_items(
            self.db, student_user, dict(inbox_st_row),
            parsed_st, local_date, now_utc=self.now, llm_client_instance=llm,
        )
        self.assertEqual([a["item_kind"] for a in acts_st], ["task", "diary", "diary", "diary"])

    async def test_build_query_response_dispatch_coverage(self) -> None:
        llm = _OfflineLLM()
        for qt, raw in (
            ("today", "что у меня на сегодня?"),
            ("calendar", "что в календаре?"),
            ("karma", "какая у меня карма?"),
            ("pantry", "что в холодильнике?"),
            ("advice", "дай совет"),
            ("shopping", "что купить?"),
            ("food", "что приготовить?"),
            ("diary", "что я писал про работу"),
            ("kbju", "сколько калорий осталось?"),
            ("meal_check", "думаю съесть мороженое"),
            ("wardrobe", "что надеть сегодня?"),
            ("vault", "где лежит паспорт?"),
            ("culture", "куда сходить на выходных?"),
            ("agent", "что мне сейчас делать?"),
            ("none", "что-то непонятное"),
        ):
            parsed = inbox_parser.InboxParseResult(
                items=[], used_llm=False, intent="query", query_type=qt, query_term=("мороженое" if qt == "meal_check" else "")
            )
            txt, _kb, meta = await inbox_service._build_query_response(
                self.db, self.user, parsed, raw, llm_client_instance=llm, now_utc=self.now, recent_context=[]
            )
            self.assertTrue(isinstance(txt, str) and len(txt) > 0, f"Empty query response for {qt}")
            self.assertIn("query_type", meta)

        # Student mode hides household queries
        student_user = dict(self.user)
        student_user["profile_mode"] = "student"
        for hidden_qt in ("shopping", "pantry", "food"):
            parsed_h = inbox_parser.InboxParseResult(items=[], used_llm=False, intent="query", query_type=hidden_qt)
            txt_h, kb_h, meta_h = await inbox_service._build_query_response(
                self.db, student_user, parsed_h, "тест", llm_client_instance=llm, now_utc=self.now
            )
            self.assertIsNone(kb_h)
            self.assertEqual(meta_h["query_type"], "hidden_household")
            self.assertIn("Ученик", txt_h)


if __name__ == "__main__":
    unittest.main()
