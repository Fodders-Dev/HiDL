import datetime
import unittest
from unittest.mock import patch

import aiosqlite

from db.database import init_db
from db import repositories as repo
from services import inbox_parser, inbox_service, wardrobe_service
from utils.user import ensure_user


class WardrobeCrudAndOutfitsTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)
        self.owner = dict(await ensure_user(self.db, 82001, "Owner"))
        self.other = dict(await ensure_user(self.db, 82002, "Other"))

    async def test_full_crud_and_owner_isolation(self) -> None:
        uid = int(self.owner["id"])
        oid = int(self.other["id"])

        item = await repo.create_wardrobe_item(
            self.db,
            uid,
            title="Чёрная водолазка",
            category="top",
            color="чёрный",
            seasons=["autumn", "winter"],
            styles=["casual", "office"],
            warmth=3,
            telegram_file_id="FILE_TOP_1",
            notes="Тёплый трикотаж",
        )
        self.assertEqual(item["title"], "Чёрная водолазка")
        self.assertEqual(item["status"], "clean")

        # Чужой пользователь НЕ может читать, менять или удалять вещь
        self.assertIsNone(await repo.get_wardrobe_item(self.db, oid, item["id"]))
        self.assertIsNone(await repo.update_wardrobe_item(self.db, oid, item["id"], title="Взлом"))
        self.assertIsNone(await repo.set_wardrobe_status(self.db, oid, item["id"], "laundry"))
        self.assertFalse(await repo.delete_wardrobe_item(self.db, oid, item["id"]))

        updated = await repo.update_wardrobe_item(self.db, uid, item["id"], title="Водолазка меринос", warmth=4)
        self.assertIsNotNone(updated)
        self.assertEqual(updated["title"], "Водолазка меринос")
        self.assertEqual(updated["warmth"], 4)

        laundry = await repo.set_wardrobe_status(self.db, uid, item["id"], "laundry")
        self.assertEqual(laundry["status"], "laundry")
        cnt = await repo.mark_all_laundry_clean(self.db, uid)
        self.assertEqual(cnt, 1)

        summary = await repo.count_wardrobe_summary(self.db, uid)
        self.assertEqual(summary["clean"], 1)
        self.assertEqual(summary["laundry"], 0)

        self.assertTrue(await repo.delete_wardrobe_item(self.db, uid, item["id"]))
        self.assertIsNone(await repo.get_wardrobe_item(self.db, uid, item["id"]))

    async def test_outfit_builder_returns_real_file_ids_and_respects_laundry(self) -> None:
        uid = int(self.owner["id"])
        now = datetime.datetime(2026, 12, 3, 9, 0, 0)
        top1 = await repo.create_wardrobe_item(
            self.db, uid, title="Белая рубашка", category="top", color="белый", warmth=2, telegram_file_id="FID_SHIRT"
        )
        top2 = await repo.create_wardrobe_item(
            self.db, uid, title="Худи в стирке", category="top", color="серый", warmth=3, telegram_file_id="FID_DIRTY", status="laundry"
        )
        bot = await repo.create_wardrobe_item(
            self.db, uid, title="Тёмные джинсы", category="bottom", color="синий", warmth=2, telegram_file_id="FID_JEANS"
        )
        coat = await repo.create_wardrobe_item(
            self.db, uid, title="Чёрный пуховик", category="outerwear", color="чёрный", warmth=4, telegram_file_id="FID_COAT"
        )
        shoes = await repo.create_wardrobe_item(
            self.db, uid, title="Ботинки челси", category="shoes", color="чёрный", warmth=3, telegram_file_id="FID_BOOTS"
        )
        await repo.upsert_single_calendar_event(
            self.db,
            uid,
            "google",
            {
                "external_uid": "ev_office_1",
                "event_date": "2026-12-03",
                "start_time": "12:00",
                "end_time": "13:00",
                "title": "Очная встреча в офисе",
            },
        )

        res = await wardrobe_service.suggest_daily_outfit(
            self.db, self.owner, now_utc=now, llm_client_instance=None
        )
        self.assertTrue(res["ok"])
        chosen_ids = {int(it["id"]) for it in res["items"]}
        self.assertIn(int(top1["id"]), chosen_ids)
        self.assertNotIn(int(top2["id"]), chosen_ids)
        self.assertIn(int(bot["id"]), chosen_ids)
        self.assertIn(int(coat["id"]), chosen_ids)
        self.assertIn(int(shoes["id"]), chosen_ids)

        # Inbox natural query «что надеть?» возвращает media_file_ids
        with patch.object(inbox_parser.default_llm_client, "is_configured", return_value=False):
            outcome = await inbox_service.capture_and_process_text(
                self.db,
                self.owner,
                chat_id=82001,
                message_id=10,
                text="что надеть сегодня?",
                now_utc=now,
            )
        self.assertEqual(outcome.status, "answered")
        self.assertIn("Белая рубашка", outcome.reply_text)
        self.assertTrue(outcome.media_file_ids)
        self.assertIn("FID_SHIRT", outcome.media_file_ids)
        self.assertNotIn("FID_DIRTY", outcome.media_file_ids)

        # Проверка отметки «Надеваю это»
        worn = await repo.mark_wardrobe_worn(self.db, uid, [int(top1["id"])], now_iso="2026-12-03T10:00:00")
        self.assertEqual(worn, 1)
        refreshed = await repo.get_wardrobe_item(self.db, uid, int(top1["id"]))
        self.assertEqual(int(refreshed["wear_count"]), 1)
        self.assertEqual(refreshed["last_worn_at"], "2026-12-03T10:00:00")

    async def test_fitting_room_and_packing_list(self) -> None:
        uid = int(self.owner["id"])
        await repo.create_wardrobe_item(
            self.db, uid, title="Синие джинсы", category="bottom", color="синий", warmth=2
        )
        await repo.create_wardrobe_item(
            self.db, uid, title="Бежевые брюки", category="bottom", color="бежевый", warmth=2
        )
        fit = await wardrobe_service.evaluate_fitting_room_item(
            self.db, self.owner, caption="оливковый свитер"
        )
        self.assertTrue(fit["ok"])
        self.assertIn("встанет с твоими вещами", fit["text"])
        self.assertIn("Синие джинсы", fit["text"])

        await repo.create_wardrobe_item(
            self.db, uid, title="Чёрная футболка", category="top", color="чёрный", warmth=1
        )
        pack = await wardrobe_service.build_packing_list(self.db, self.owner, "3 дня на море")
        self.assertTrue(pack["ok"])
        self.assertEqual(pack["days"], 3)
        self.assertTrue(any(it["title"] == "Чёрная футболка" for it in pack["items"]))


if __name__ == "__main__":
    unittest.main()
