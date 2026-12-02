import datetime
import unittest
from unittest.mock import AsyncMock, patch

import aiosqlite

from db.database import init_db
from db import repositories as repo
from scheduler.reminder import ReminderScheduler
from services import antiparalysis_service, inbox_parser, inbox_service, life_vault_service
from utils import today as today_util
from utils.user import ensure_user


class LifeVaultAndAntiparalysisTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)
        self.owner = dict(await ensure_user(self.db, 93001, "Alice"))
        self.partner = dict(await ensure_user(self.db, 93002, "Bob"))
        hid = await repo.get_or_create_household(self.db, int(self.owner["id"]))
        await repo.set_user_household(self.db, int(self.partner["id"]), hid)

    async def test_vault_crud_privacy_isolation_and_natural_search(self) -> None:
        uid = int(self.owner["id"])
        pid = int(self.partner["id"])

        # health_doc ВСЕГДА остаётся personal даже при попытке выставить scope='household'
        med = await repo.create_life_vault_item(
            self.db,
            uid,
            kind="health_doc",
            title="Анализ крови (ферритин 24)",
            subject="Инвитро",
            details="Ферритин 24, витамин D 19",
            scope="household",
            event_date="2026-12-01",
        )
        self.assertEqual(med["scope"], "personal")
        toggled = await repo.toggle_life_vault_scope(self.db, uid, med["id"])
        self.assertFalse(toggled["ok"])
        self.assertEqual(toggled["error"], "private_kind")
        self.assertIsNone(await repo.get_life_vault_item(self.db, pid, med["id"]))

        # place / medkit по умолчанию видны партнёру для чтения, но редактировать/удалять может только владелец
        passport = await repo.create_life_vault_item(
            self.db,
            uid,
            kind="place",
            title="Загранпаспорта",
            subject="Верхний ящик комода",
            details="В синей папке",
            telegram_file_id="FID_PASSPORT_DRAWER",
        )
        self.assertEqual(passport["scope"], "household")
        shared_view = await repo.get_life_vault_item(self.db, pid, passport["id"])
        self.assertIsNotNone(shared_view)
        self.assertIsNone(await repo.update_life_vault_item(self.db, pid, passport["id"], title="Чужое"))
        self.assertFalse(await repo.delete_life_vault_item(self.db, pid, passport["id"]))

        # Владелец может скрыть запись в personal
        made_private = await repo.toggle_life_vault_scope(self.db, uid, passport["id"])
        self.assertTrue(made_private["ok"])
        self.assertEqual(made_private["item"]["scope"], "personal")
        self.assertIsNone(await repo.get_life_vault_item(self.db, pid, passport["id"]))
        # Возвращаем в household и проверяем поиск через inbox
        await repo.toggle_life_vault_scope(self.db, uid, passport["id"])

        with patch.object(inbox_parser.default_llm_client, "is_configured", return_value=False):
            outcome = await inbox_service.capture_and_process_text(
                self.db,
                self.partner,
                chat_id=93002,
                message_id=50,
                text="где лежит загранпаспорта?",
                now_utc=datetime.datetime(2026, 12, 3, 12, 0, 0),
            )
        self.assertEqual(outcome.status, "answered")
        self.assertIn("Загранпаспорта", outcome.reply_text)
        self.assertIn("Верхний ящик комода", outcome.reply_text)
        self.assertEqual(outcome.media_file_ids, ["FID_PASSPORT_DRAWER"])

        # Врач-саммари и досуг пары
        await repo.create_life_vault_item(
            self.db, uid, kind="couple_wish", title="Фильм Дюна 2", subject="Дома вечером"
        )
        weekend = await life_vault_service.build_couple_weekend_ideas(self.db, self.owner)
        self.assertEqual(weekend["members_count"], 2)
        self.assertTrue(any("Дюна 2" in str(w.get("title") or "") for w in weekend["wishes"]))
        self.assertTrue(weekend["windows"])

        doc_prep = await life_vault_service.build_doctor_prep_summary(self.db, self.owner)
        self.assertTrue(any("ферритин 24" in str(d.get("title") or "").lower() for d in doc_prep["docs"]))

    async def test_vault_scheduler_alerts_and_dedup(self) -> None:
        uid = int(self.owner["id"])
        now = datetime.datetime(2026, 12, 3, 10, 0, 0, tzinfo=datetime.timezone.utc)
        await repo.create_life_vault_item(
            self.db,
            uid,
            kind="warranty_sub",
            title="Подписка Яндекс Плюс",
            subject="399 руб/мес",
            event_date="2026-12-05",
        )
        fake_bot = AsyncMock()
        sched = ReminderScheduler(fake_bot, self.db)
        sent1 = await sched._tick_life_vault_alerts(now_utc=now)
        self.assertEqual(sent1, 1)
        fake_bot.send_message.assert_awaited_once()

        # Повторный тик в том же горизонте (3d) не дублирует уведомление
        sent2 = await sched._tick_life_vault_alerts(now_utc=now + datetime.timedelta(hours=1))
        self.assertEqual(sent2, 0)

    async def test_antiparalysis_stale_tasks_and_calendar_load(self) -> None:
        uid = int(self.owner["id"])
        now = datetime.datetime(2026, 12, 10, 10, 0, 0)
        # Создаём висяк 7 дней назад через day_plans + day_plan_items
        stale_id = await repo.add_day_plan_item(self.db, uid, "2026-12-03", "Разобрать шкаф в прихожей")
        await self.db.execute(
            "UPDATE day_plan_items SET created_at = ? WHERE id = ?",
            ("2026-12-03 09:00:00", stale_id),
        )
        await self.db.commit()

        stale = await antiparalysis_service.find_stale_tasks(self.db, uid, min_age_days=5, now_utc=now)
        self.assertEqual(len(stale), 1)
        self.assertGreaterEqual(int(stale[0]["age_days"]), 6)

        steps = antiparalysis_service.suggest_unstick_steps(stale[0]["title"])
        self.assertGreaterEqual(len(steps), 3)

        photo_res = await antiparalysis_service.analyze_mess_or_repair_photo(
            caption="кран течёт на кухне, не могу начать починить"
        )
        self.assertTrue(photo_res["ok"])
        self.assertEqual(photo_res["mode"], "repair")
        self.assertGreaterEqual(len(photo_res["micro_steps"]), 3)

        # Проверяем интеграцию висяка и перегруза календаря на /today
        for idx, (st, en, ttl) in enumerate([
            ("10:00", "11:30", "Созвон 1"),
            ("12:00", "13:30", "Созвон 2"),
            ("14:00", "15:30", "Созвон 3"),
        ], 1):
            await repo.upsert_single_calendar_event(
                self.db,
                uid,
                "google",
                {
                    "external_uid": f"ev_load_{idx}",
                    "event_date": "2026-12-10",
                    "start_time": st,
                    "end_time": en,
                    "title": ttl,
                },
            )

        txt, kb = await today_util.render_today(self.db, self.owner, now_utc=now)
        self.assertIn("Висяк", txt)
        self.assertIn("Насыщенный день", txt)
        cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertTrue(any(str(c).startswith("dplan:unstick:") for c in cbs))


if __name__ == "__main__":
    unittest.main()
