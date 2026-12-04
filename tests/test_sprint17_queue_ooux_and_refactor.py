import datetime
import pathlib
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiosqlite

from db import repositories as repo
from db.database import init_db
from db.repos import (
    common as repo_common,
    day_plan_repo,
    household_repo,
    inbox_repo,
    mcp_auth_repo,
    pantry_repo,
    recipes_repo,
    weights_repo,
    wellness_repo,
)
from handlers import kitchen, life_vault, menu
from services import kitchen_ai, life_vault_service
from utils.time import utc_now
from utils.user import ensure_user


class _FakeState:
    def __init__(self) -> None:
        self.state = None
        self.data: dict = {}

    async def clear(self) -> None:
        self.state = None
        self.data.clear()

    async def set_state(self, state) -> None:
        self.state = state

    async def update_data(self, **kwargs) -> None:
        self.data.update(kwargs)

    async def get_data(self) -> dict:
        return dict(self.data)


class _FakeMessage:
    def __init__(self, tg_id: int, full_name: str, text: str = "") -> None:
        self.from_user = SimpleNamespace(id=tg_id, full_name=full_name)
        self.chat = SimpleNamespace(id=tg_id)
        self.text = text
        self.answers: list[tuple[str, dict]] = []
        self.edits: list[tuple[str, dict]] = []

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append((text, kwargs))

    async def edit_text(self, text: str, **kwargs) -> None:
        self.edits.append((text, kwargs))


class _FakeCallback:
    def __init__(self, tg_id: int, full_name: str, data: str) -> None:
        self.from_user = SimpleNamespace(id=tg_id, full_name=full_name)
        self.data = data
        self.message = _FakeMessage(tg_id, full_name)
        self.answered: list[tuple[str | None, bool]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False, **kwargs) -> None:
        self.answered.append((text, show_alert))

    def model_copy(self, update: dict | None = None):
        nxt_data = (update or {}).get("data", self.data)
        cloned = _FakeCallback(self.from_user.id, self.from_user.full_name, nxt_data)
        cloned.message = self.message
        cloned.answered = self.answered
        return cloned


class Sprint17QueueOouxAndRefactorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)

        self.owner = dict(await ensure_user(self.db, 97001, "Владелец"))
        self.partner = dict(await ensure_user(self.db, 97002, "Партнёр"))
        self.stranger = dict(await ensure_user(self.db, 97003, "Чужой"))
        self.student = dict(await ensure_user(self.db, 97004, "Ученик"))
        await self.db.execute(
            "UPDATE users SET profile_mode = 'student' WHERE id = ?",
            (int(self.student["id"]),),
        )
        await self.db.commit()
        self.student = dict(await ensure_user(self.db, 97004, "Ученик"))

        hid = await repo.get_or_create_household(self.db, int(self.owner["id"]))
        await repo.set_user_household(self.db, int(self.partner["id"]), hid)
        self.today_iso = kitchen_ai.local_date_str(utc_now(), self.owner.get("timezone") or "UTC")

    async def test_meal_plan_delete_and_swap_service_with_household_scoping(self) -> None:
        slot = await repo.upsert_meal_plan_slot(
            self.db,
            int(self.owner["id"]),
            self.today_iso,
            "lunch",
            title="Омлет классический",
            recipe_id="omlet_classic",
            time_minutes=12,
            ingredients=[{"name": "яйца", "amount": 2, "unit": "шт"}],
        )
        slot_id = int(slot["id"])

        # Stranger cannot swap or delete owner's slot
        bad_swap = await kitchen_ai.swap_meal_plan_slot(self.db, self.stranger, slot_id)
        self.assertFalse(bad_swap["ok"])
        self.assertEqual(bad_swap["error"], "not_found")
        self.assertFalse(await repo.delete_meal_plan_slot(self.db, int(self.stranger["id"]), slot_id))
        self.assertIsNotNone(await repo.get_meal_plan_by_id(self.db, int(self.owner["id"]), slot_id))

        # Owner can swap slot to another recipe title keeping plan_date + meal_slot
        sw = await kitchen_ai.swap_meal_plan_slot(self.db, self.owner, slot_id)
        self.assertTrue(sw["ok"], sw)
        self.assertEqual(sw["old_title"], "Омлет классический")
        self.assertNotEqual(sw["new_slot"]["title"], "Омлет классический")
        self.assertEqual(sw["new_slot"]["plan_date"], self.today_iso)
        self.assertEqual(sw["new_slot"]["meal_slot"], "lunch")

        # Household partner with share_meal_plan=True can delete the slot
        self.assertTrue(await repo.delete_meal_plan_slot(self.db, int(self.partner["id"]), slot_id))
        self.assertIsNone(await repo.get_meal_plan_by_id(self.db, int(self.owner["id"]), slot_id))

    async def test_mealplan_handlers_edit_swap_drop_and_student_guard(self) -> None:
        slot = await repo.upsert_meal_plan_slot(
            self.db,
            int(self.owner["id"]),
            self.today_iso,
            "dinner",
            title="Гречка с грибами",
            recipe_id="buckwheat_mushrooms",
            time_minutes=25,
            ingredients=[{"name": "гречка", "amount": 100, "unit": "г"}],
        )
        slot_id = int(slot["id"])

        # Student mode is blocked on edit/swap/drop
        for cmd in (
            "kitchen:meal_plan:edit:3",
            f"kitchen:meal_plan:swap:{slot_id}:3",
            f"kitchen:meal_plan:drop:{slot_id}:3",
        ):
            cb_st = _FakeCallback(97004, "Ученик", cmd)
            await kitchen.mealplan_callbacks(cb_st, self.db)
            self.assertTrue(any(alert and "Ученик" in (msg or "") for msg, alert in cb_st.answered))

        # Owner opens edit list and sees swap & drop buttons
        cb_edit = _FakeCallback(97001, "Владелец", "kitchen:meal_plan:edit:3")
        await kitchen.mealplan_callbacks(cb_edit, self.db)
        self.assertTrue(cb_edit.message.edits)
        edit_txt, edit_kw = cb_edit.message.edits[-1]
        self.assertIn("Сменить или убрать блюдо", edit_txt)
        cb_datas = [
            btn.callback_data
            for row in edit_kw["reply_markup"].inline_keyboard
            for btn in row
        ]
        self.assertIn(f"kitchen:meal_plan:swap:{slot_id}:3", cb_datas)
        self.assertIn(f"kitchen:meal_plan:drop:{slot_id}:3", cb_datas)

        # Owner swaps slot via callback
        cb_swap = _FakeCallback(97001, "Владелец", f"kitchen:meal_plan:swap:{slot_id}:3")
        await kitchen.mealplan_callbacks(cb_swap, self.db)
        updated = await repo.get_meal_plan_by_id(self.db, int(self.owner["id"]), slot_id)
        self.assertIsNotNone(updated)
        self.assertNotEqual(updated["title"], "Гречка с грибами")

        # Owner drops slot via callback and slot is NOT auto-regenerated
        cb_drop = _FakeCallback(97001, "Владелец", f"kitchen:meal_plan:drop:{slot_id}:3")
        await kitchen.mealplan_callbacks(cb_drop, self.db)
        self.assertIsNone(await repo.get_meal_plan_by_id(self.db, int(self.owner["id"]), slot_id))
        remaining = await repo.list_meal_plans_range(self.db, int(self.owner["id"]), self.today_iso, self.today_iso)
        self.assertEqual(remaining, [])

    async def test_pantry_inline_expiry_quick_custom_and_clear(self) -> None:
        uid = int(self.owner["id"])
        item_id = await repo.create_pantry_item(
            self.db, uid, "Творог фермерский", 200.0, "г", expires_at=None, category="молочка"
        )
        # Clear parameter sets expires_at = NULL
        await repo.update_pantry_item(self.db, uid, item_id, expires_at="2027-01-10")
        row = dict(await (await self.db.execute("SELECT expires_at FROM pantry_items WHERE id = ?", (item_id,))).fetchone())
        self.assertEqual(row["expires_at"], "2027-01-10")
        await repo.update_pantry_item(self.db, uid, item_id, clear_expires=True)
        row = dict(await (await self.db.execute("SELECT expires_at FROM pantry_items WHERE id = ?", (item_id,))).fetchone())
        self.assertIsNone(row["expires_at"])

        state = _FakeState()
        cb_menu = _FakeCallback(97001, "Владелец", "kitchen:fridge_expiry_view")
        await kitchen.fridge_expiry_menu(cb_menu, state, self.db)
        self.assertIn("Править срок годности", cb_menu.message.edits[-1][0])

        cb_card = _FakeCallback(97001, "Владелец", f"kitchen:fridge_exp_item:{item_id}")
        await kitchen.fridge_expiry_item_card(cb_card, self.db)
        self.assertIn("Творог фермерский", cb_card.message.edits[-1][0])

        # Quick set +7d and clear
        cb_set7 = _FakeCallback(97001, "Владелец", f"kitchen:fridge_exp_set:{item_id}:7")
        await kitchen.fridge_expiry_quick_set(cb_set7, self.db)
        expected_7 = (
            datetime.date.fromisoformat(self.today_iso) + datetime.timedelta(days=7)
        ).isoformat()
        row = dict(await (await self.db.execute("SELECT expires_at FROM pantry_items WHERE id = ?", (item_id,))).fetchone())
        self.assertEqual(row["expires_at"], expected_7)

        cb_clear = _FakeCallback(97001, "Владелец", f"kitchen:fridge_exp_set:{item_id}:clear")
        await kitchen.fridge_expiry_quick_set(cb_clear, self.db)
        row = dict(await (await self.db.execute("SELECT expires_at FROM pantry_items WHERE id = ?", (item_id,))).fetchone())
        self.assertIsNone(row["expires_at"])

        # Custom FSM start -> invalid -> DD.MM -> DD.MM.YYYY -> YYYY-MM-DD -> "нет" clears
        cb_custom = _FakeCallback(97001, "Владелец", f"kitchen:fridge_exp_custom:{item_id}")
        await kitchen.fridge_expiry_custom_start(cb_custom, state, self.db)
        self.assertEqual(state.state, kitchen.FridgeExpiryState.waiting_date)

        bad_msg = _FakeMessage(97001, "Владелец", text="не-дата")
        await kitchen.fridge_expiry_custom_input(bad_msg, state, self.db)
        self.assertIn("Не распознала дату", bad_msg.answers[-1][0])
        self.assertEqual(state.state, kitchen.FridgeExpiryState.waiting_date)

        for raw_date, check_suffix in (
            ("25.12", "-12-25"),
            ("15.01.2028", "2028-01-15"),
            ("2029-03-04", "2029-03-04"),
        ):
            await state.set_state(kitchen.FridgeExpiryState.waiting_date)
            await state.update_data(expiry_item_id=item_id)
            m = _FakeMessage(97001, "Владелец", text=raw_date)
            await kitchen.fridge_expiry_custom_input(m, state, self.db)
            self.assertIsNone(state.state)
            row = dict(await (await self.db.execute("SELECT expires_at FROM pantry_items WHERE id = ?", (item_id,))).fetchone())
            self.assertTrue(str(row["expires_at"] or "").endswith(check_suffix), (raw_date, row))

        await state.set_state(kitchen.FridgeExpiryState.waiting_date)
        await state.update_data(expiry_item_id=item_id)
        clr_msg = _FakeMessage(97001, "Владелец", text="нет")
        await kitchen.fridge_expiry_custom_input(clr_msg, state, self.db)
        row = dict(await (await self.db.execute("SELECT expires_at FROM pantry_items WHERE id = ?", (item_id,))).fetchone())
        self.assertIsNone(row["expires_at"])

    async def test_delete_first_food_and_move_focus_routing(self) -> None:
        state = _FakeState()

        cb_plan = _FakeCallback(97001, "Владелец", "food:meal_plan")
        with patch("handlers.kitchen.mealplan_callbacks", new=AsyncMock()) as m_plan:
            await menu.food_callbacks(cb_plan, self.db, state)
            m_plan.assert_awaited_once()
            self.assertEqual(m_plan.await_args.args[0].data, "kitchen:meal_plan:view:3")

        cb_shop = _FakeCallback(97001, "Владелец", "food:shoplist")
        with patch("handlers.kitchen._render_shoplist", new=AsyncMock()) as m_shop:
            await menu.food_callbacks(cb_shop, self.db, state)
            m_shop.assert_awaited_once()

        cb_rec = _FakeCallback(97001, "Владелец", "food:recipes")
        with patch("handlers.kitchen.show_recipes", new=AsyncMock()) as m_rec:
            await menu.food_callbacks(cb_rec, self.db, state)
            m_rec.assert_awaited_once()

        cb_exp = _FakeCallback(97001, "Владелец", "food:expiring_recipes")
        with patch("handlers.kitchen.fridge_expiring_view", new=AsyncMock()) as m_exp:
            await menu.food_callbacks(cb_exp, self.db, state)
            m_exp.assert_awaited_once()

        cb_pantry = _FakeCallback(97001, "Владелец", "food:pantry")
        await menu.food_callbacks(cb_pantry, self.db, state)
        self.assertTrue(cb_pantry.message.edits)
        self.assertIn("холодильник", cb_pantry.message.edits[-1][0].lower())

        cb_focus = _FakeCallback(97001, "Владелец", "move:focus")
        with patch("handlers.focus_cafe.cafe_start", new=AsyncMock()) as m_focus:
            await menu.move_callbacks(cb_focus, self.db, state)
            m_focus.assert_awaited_once()

    async def test_modular_repos_reexport_parity_and_static_checks(self) -> None:
        self.assertIs(repo.delete_meal_plan_slot, recipes_repo.delete_meal_plan_slot)
        self.assertIs(repo.get_day_plan, day_plan_repo.get_day_plan)
        self.assertIs(repo.update_pantry_item, pantry_repo.update_pantry_item)
        self.assertIs(repo.find_pantry_item_by_name, pantry_repo.find_pantry_item_by_name)
        self.assertIs(repo.add_weight, weights_repo.add_weight)
        self.assertIs(repo.get_wellness, wellness_repo.get_wellness)
        self.assertIs(repo.get_inbox_message, inbox_repo.get_inbox_message)
        self.assertIs(repo._ru_stem, repo_common._ru_stem)
        self.assertIs(repo._haystack_matches_query, repo_common._haystack_matches_query)
        self.assertIs(repo.create_dinner_poll, household_repo.create_dinner_poll)
        self.assertIs(repo.create_mcp_connect_code, mcp_auth_repo.create_mcp_connect_code)

        root = pathlib.Path(__file__).resolve().parents[1]
        repo_lines = len((root / "db" / "repositories.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(repo_lines, 4000)

        for folder in ("db", "handlers", "services", "scheduler", "utils", "keyboards", "mcp_server", "hidl"):
            for p in (root / folder).rglob("*.py"):
                self.assertNotIn("utcnow(", p.read_text(encoding="utf-8"), str(p))

    async def test_life_vault_text_add_dateless_and_verbal_date(self) -> None:
        state = _FakeState()
        await state.set_state(life_vault.VaultAddState.waiting_input)
        await state.update_data(vault_kind_hint="place")

        msg_plain = _FakeMessage(97001, "Владелец", text="QA Запасной ключ S17 на верхней полке")
        await life_vault.vault_add_text_msg(msg_plain, state, self.db)
        self.assertTrue(msg_plain.answers)
        self.assertIn("Сохранила в Память жизни", msg_plain.answers[-1][0])
        self.assertIsNone(state.state)

        found = await repo.search_life_vault_items(self.db, int(self.owner["id"]), "Запасной ключ S17")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["event_date"], "")

        verbal = life_vault_service.parse_vault_input_offline(
            "Папа хочет термос, ДР 15 декабря",
            kind_hint="person_gift",
            tz_str="Europe/Moscow",
        )
        self.assertTrue(str(verbal["event_date"]).endswith("-12-15"), verbal)
