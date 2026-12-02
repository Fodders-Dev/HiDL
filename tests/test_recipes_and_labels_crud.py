"""Regression tests for full user_recipes Edit/Delete and user_food_products CRUD UI (Section 8)."""

from __future__ import annotations

import datetime as dt
import os
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from db import repositories as repo
from db.database import connect, init_db
from handlers import kitchen, nutrition
from middlewares.ensure_user import _student_blocked
from services import fitness_nutrition
from utils.rows import rows_to_dicts


class _MemFSM:
    def __init__(self, initial_state: str | None = None, initial_data: dict | None = None) -> None:
        self._state = initial_state
        self._data: dict = dict(initial_data or {})

    async def set_state(self, st) -> None:
        self._state = st.state if hasattr(st, "state") else st

    async def get_state(self):
        return self._state

    async def update_data(self, **kw) -> None:
        self._data.update(kw)

    async def get_data(self) -> dict:
        return dict(self._data)

    async def clear(self) -> None:
        self._state = None
        self._data.clear()


def _fake_cb(data: str, *, tg_id: int, full_name: str = "Федор"):
    msg = SimpleNamespace(
        text="",
        chat=SimpleNamespace(id=tg_id),
        from_user=SimpleNamespace(id=tg_id, full_name=full_name, first_name=full_name),
        reply_markup=None,
        answer=AsyncMock(),
        edit_text=AsyncMock(),
        edit_reply_markup=AsyncMock(),
    )
    return SimpleNamespace(
        data=data,
        bot=SimpleNamespace(send_message=AsyncMock()),
        from_user=SimpleNamespace(id=tg_id, full_name=full_name, first_name=full_name),
        message=msg,
        answer=AsyncMock(),
    )


def _fake_msg(text: str, *, tg_id: int, full_name: str = "Федор"):
    return SimpleNamespace(
        text=text,
        chat=SimpleNamespace(id=tg_id),
        from_user=SimpleNamespace(id=tg_id, full_name=full_name, first_name=full_name),
        answer=AsyncMock(),
    )


def _flat_buttons(markup) -> list[tuple[str, str]]:
    if not markup or not getattr(markup, "inline_keyboard", None):
        return []
    return [(b.text, b.callback_data or "") for row in markup.inline_keyboard for b in row]


class RecipesAndLabelsCrudTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db_path = f"test_crud_r8_{id(self)}.db"
        if os.path.exists(self.db_path):
            os.remove(self.db_path)
        self.db = await connect(self.db_path)
        await init_db(self.db)

        self.tg_id = 77001
        self.uid = await repo.create_user(self.db, self.tg_id, "Федор", "Europe/Moscow", "08:00", "23:30")
        await repo.upsert_wellness(self.db, self.uid, meal_profile="vegan")

        self.partner_tg_id = 77002
        self.partner_uid = await repo.create_user(self.db, self.partner_tg_id, "Таня", "Europe/Moscow", "08:00", "23:30")
        await repo.upsert_wellness(self.db, self.partner_uid, meal_profile="vegan")
        self.hid = await repo.get_or_create_household(self.db, self.uid)
        await repo.set_user_household(self.db, self.partner_uid, self.hid)

        self.student_tg_id = 77003
        self.student_uid = await repo.create_user(self.db, self.student_tg_id, "Ученик", "Europe/Moscow", "08:00", "23:30")
        await self.db.execute("UPDATE users SET profile_mode = 'student' WHERE id = ?", (self.student_uid,))
        await self.db.commit()

    async def asyncTearDown(self) -> None:
        await self.db.close()
        if os.path.exists(self.db_path):
            os.remove(self.db_path)

    async def test_1_user_recipe_owner_controls_partner_readonly_and_builtin_readonly(self) -> None:
        saved = await repo.upsert_user_recipe(
            self.db,
            self.uid,
            title="Мой карри с тофу",
            base_servings=2,
            time_minutes=25,
            ingredients=[{"name": "Тофу", "qty": 200, "unit": "g"}],
            steps=["Обжарь тофу с карри"],
            source="chat_capture",
        )
        rid = saved["id"]

        # Владелец видит кнопки Править и Удалить
        cb_owner = _fake_cb(f"kitchen:cook_view:{rid}:2:mine:0", tg_id=self.tg_id)
        await kitchen.view_recipe(cb_owner, self.db)
        owner_cbs = [c for _, c in _flat_buttons(cb_owner.message.edit_text.call_args.kwargs["reply_markup"])]
        self.assertTrue(any(c.startswith(f"kitchen:ur_edit:{rid}:") for c in owner_cbs))
        self.assertTrue(any(c.startswith(f"kitchen:ur_del_ask:{rid}:") for c in owner_cbs))

        # Партнёр видит общий рецепт (share_recipes=True), но БЕЗ кнопок Править и Удалить
        cb_partner = _fake_cb(f"kitchen:cook_view:{rid}:2:mine:0", tg_id=self.partner_tg_id, full_name="Таня")
        await kitchen.view_recipe(cb_partner, self.db)
        partner_cbs = [c for _, c in _flat_buttons(cb_partner.message.edit_text.call_args.kwargs["reply_markup"])]
        self.assertFalse(any(c.startswith("kitchen:ur_edit:") or c.startswith("kitchen:ur_del_ask:") for c in partner_cbs))

        # Поддельный callback от партнёра отклоняется на бэкенде
        fsm_p = _MemFSM()
        cb_forged_edit = _fake_cb(f"kitchen:ur_edit:{rid}:2:mine:0", tg_id=self.partner_tg_id, full_name="Таня")
        await kitchen.user_recipe_edit_menu_cb(cb_forged_edit, fsm_p, self.db)
        self.assertIn("только автор", cb_forged_edit.answer.call_args.args[0])

        cb_forged_del = _fake_cb(f"kitchen:ur_del_do:{rid}:mine:0", tg_id=self.partner_tg_id, full_name="Таня")
        await kitchen.user_recipe_delete_do_cb(cb_forged_del, self.db)
        self.assertIn("только автор", cb_forged_del.answer.call_args.args[0])
        self.assertIsNotNone(await repo.get_user_recipe_by_key(self.db, self.uid, rid))

        # Встроенный рецепт не имеет кнопок редактирования/удаления
        cb_builtin = _fake_cb("kitchen:cook_view:bean_corn_tacos:2:all:0", tg_id=self.tg_id)
        await kitchen.view_recipe(cb_builtin, self.db)
        builtin_cbs = [c for _, c in _flat_buttons(cb_builtin.message.edit_text.call_args.kwargs["reply_markup"])]
        self.assertFalse(any(c.startswith("kitchen:ur_") for c in builtin_cbs))

    async def test_2_user_recipe_fsm_edit_fields_nutrition_reset_and_meal_plan_sync(self) -> None:
        saved = await repo.upsert_user_recipe(
            self.db,
            self.uid,
            title="Старый суп",
            base_servings=2,
            time_minutes=20,
            ingredients=[{"name": "Морковь", "qty": 200, "unit": "g"}],
            steps=["Варить 20 минут"],
            nutrition={"kcal": 999, "protein_g": 1, "fat_g": 1, "carbs_g": 10},
        )
        rid = saved["id"]
        now_iso = dt.datetime.utcnow().isoformat()
        await self.db.execute(
            """
            INSERT INTO meal_plans (
                user_id, household_id, plan_date, meal_slot, title, recipe_id,
                time_minutes, ingredients_json, status, created_at, updated_at
            ) VALUES (?, ?, '2026-12-03', 'lunch', 'Старый суп', ?, 20, '[]', 'planned', ?, ?)
            """,
            (self.uid, self.hid, rid, now_iso, now_iso),
        )
        await self.db.commit()

        fsm = _MemFSM()
        # Название
        await kitchen.user_recipe_edit_field_start_cb(
            _fake_cb(f"kitchen:ur_ef:title:{rid}:2:mine:0", tg_id=self.tg_id), fsm, self.db
        )
        await kitchen.user_recipe_edit_input_msg(_fake_msg("Новый чечевичный суп", tg_id=self.tg_id), fsm, self.db)

        # Время и порции (с проверкой валидации)
        await kitchen.user_recipe_edit_field_start_cb(
            _fake_cb(f"kitchen:ur_ef:time:{rid}:2:mine:0", tg_id=self.tg_id), fsm, self.db
        )
        await kitchen.user_recipe_edit_input_msg(_fake_msg("999", tg_id=self.tg_id), fsm, self.db)
        self.assertEqual(await fsm.get_state(), kitchen.RecipeEditState.waiting_input.state)
        await kitchen.user_recipe_edit_input_msg(_fake_msg("35 мин", tg_id=self.tg_id), fsm, self.db)
        self.assertIsNone(await fsm.get_state())

        await kitchen.user_recipe_edit_field_start_cb(
            _fake_cb(f"kitchen:ur_ef:serv:{rid}:2:mine:0", tg_id=self.tg_id), fsm, self.db
        )
        await kitchen.user_recipe_edit_input_msg(_fake_msg("4", tg_id=self.tg_id), fsm, self.db)

        # Ингредиенты и шаги
        await kitchen.user_recipe_edit_field_start_cb(
            _fake_cb(f"kitchen:ur_ef:ing:{rid}:4:mine:0", tg_id=self.tg_id), fsm, self.db
        )
        await kitchen.user_recipe_edit_input_msg(
            _fake_msg("Чечевица 250 г\nОливковое масло 1 ст. л.", tg_id=self.tg_id), fsm, self.db
        )

        await kitchen.user_recipe_edit_field_start_cb(
            _fake_cb(f"kitchen:ur_ef:steps:{rid}:4:mine:0", tg_id=self.tg_id), fsm, self.db
        )
        await kitchen.user_recipe_edit_input_msg(
            _fake_msg("1. Промыть чечевицу\n2. Варить 35 минут", tg_id=self.tg_id), fsm, self.db
        )

        updated = await repo.get_user_recipe_by_key(self.db, self.uid, rid)
        self.assertIsNotNone(updated)
        self.assertEqual(updated["title"], "Новый чечевичный суп")
        self.assertEqual(updated["time_minutes"], 35)
        self.assertEqual(updated["base_servings"], 4)
        self.assertEqual(len(updated["ingredients"]), 2)
        self.assertEqual(updated["steps"], ["Промыть чечевицу", "Варить 35 минут"])
        # Кеш nutrition_json сброшен после правки ингредиентов
        self.assertNotIn("nutrition", updated)

        # План питания синхронизирован
        cur = await self.db.execute("SELECT title, time_minutes FROM meal_plans WHERE recipe_id = ?", (rid,))
        mp = await cur.fetchone()
        self.assertEqual(mp["title"], "Новый чечевичный суп")
        self.assertEqual(int(mp["time_minutes"]), 35)

    async def test_3_user_recipe_delete_cleans_planned_slots_keeps_cooked_and_idempotent(self) -> None:
        saved = await repo.upsert_user_recipe(
            self.db,
            self.uid,
            title="Рецепт на удаление",
            ingredients=[{"name": "Тофу", "qty": 150, "unit": "g"}],
            steps=["Шаг 1"],
        )
        rid = saved["id"]
        now_iso = dt.datetime.utcnow().isoformat()
        await self.db.execute(
            """
            INSERT INTO meal_plans (
                user_id, household_id, plan_date, meal_slot, title, recipe_id,
                time_minutes, ingredients_json, status, created_at, updated_at
            ) VALUES
                (?, ?, '2026-12-03', 'dinner', 'Рецепт на удаление', ?, 20, '[]', 'planned', ?, ?),
                (?, ?, '2026-12-01', 'lunch', 'Рецепт на удаление', ?, 20, '[]', 'cooked', ?, ?)
            """,
            (self.uid, self.hid, rid, now_iso, now_iso, self.uid, self.hid, rid, now_iso, now_iso),
        )
        await self.db.commit()

        cb_ask = _fake_cb(f"kitchen:ur_del_ask:{rid}:2:mine:0", tg_id=self.tg_id)
        await kitchen.user_recipe_delete_ask_cb(cb_ask, self.db)
        self.assertIn("Удалить рецепт", cb_ask.message.edit_text.call_args.args[0])

        cb_do = _fake_cb(f"kitchen:ur_del_do:{rid}:mine:0", tg_id=self.tg_id)
        await kitchen.user_recipe_delete_do_cb(cb_do, self.db)
        self.assertIsNone(await repo.get_user_recipe_by_key(self.db, self.uid, rid))

        # Повторный клик безопасен
        cb_do2 = _fake_cb(f"kitchen:ur_del_do:{rid}:mine:0", tg_id=self.tg_id)
        await kitchen.user_recipe_delete_do_cb(cb_do2, self.db)
        self.assertIn("уже удалён", cb_do2.message.edit_text.call_args.args[0])

        # planned удалён, cooked история сохранена
        cur = await self.db.execute("SELECT status FROM meal_plans WHERE recipe_id = ?", (rid,))
        statuses = [r["status"] for r in await cur.fetchall()]
        self.assertEqual(statuses, ["cooked"])

    async def test_4_personal_labels_full_crud_duplicate_guard_and_privacy(self) -> None:
        user = dict(await repo.get_user(self.db, self.uid))
        _, kb0 = await nutrition.render_kbju_card(self.db, user)
        self.assertTrue(any(c == "kbju:labels:0" for _, c in _flat_buttons(kb0)))

        # Пустое состояние
        fsm = _MemFSM()
        await nutrition.kbju_labels_list_cb(_fake_cb("kbju:labels:0", tg_id=self.tg_id), fsm, self.db)

        # Ручное создание этикетки (с порцией и макросами)
        await nutrition.kbju_label_add_start_cb(_fake_cb("kbju:label_add", tg_id=self.tg_id), fsm, self.db)
        self.assertEqual(await fsm.get_state(), nutrition.LabelEditState.add_input.state)
        msg_add = _fake_msg("Батончик Bombbar, на 100 г 320 ккал б33 ж12 у8, порция 60 г", tg_id=self.tg_id)
        await nutrition.kbju_label_add_text(msg_add, fsm, self.db)
        self.assertIsNone(await fsm.get_state())

        products = await repo.list_user_food_products(self.db, self.uid)
        self.assertEqual(len(products), 1)
        pid = products[0]["id"]
        self.assertAlmostEqual(products[0]["per_100g"]["kcal"], 320.0)
        self.assertAlmostEqual(products[0]["default_serving_g"], 60.0)

        # Вторая этикетка (для проверки защиты от duplicate_name при переименовании)
        parsed2 = fitness_nutrition.parse_manual_food_label("Тофу ВкусВилл | 125 13 7 2 | 150 г")
        self.assertIsNotNone(parsed2)
        await repo.upsert_user_food_product(
            self.db,
            self.uid,
            parsed2["name_key"],
            parsed2["title"],
            per_100g=parsed2["per_100g"],
            default_serving_g=parsed2["default_serving_g"],
        )

        # Кнопка в Мой КБЖУ показывает актуальный счётчик
        _, kb_after_add = await nutrition.render_kbju_card(self.db, user)
        self.assertTrue(any("Мои этикетки (2)" in lbl and c == "kbju:labels:0" for lbl, c in _flat_buttons(kb_after_add)))

        # Редактирование (макросы 4 числами, порция, название + проверка дубля)
        await nutrition.kbju_label_edit_field_start_cb(
            _fake_cb(f"kbju:label_ef:macros:{pid}:0", tg_id=self.tg_id), fsm, self.db
        )
        await nutrition.kbju_label_edit_text(_fake_msg("300 30 10 12", tg_id=self.tg_id), fsm, self.db)

        await nutrition.kbju_label_edit_field_start_cb(
            _fake_cb(f"kbju:label_ef:serving:{pid}:0", tg_id=self.tg_id), fsm, self.db
        )
        await nutrition.kbju_label_edit_text(_fake_msg("50", tg_id=self.tg_id), fsm, self.db)

        # Попытка переименовать в уже существующую "Тофу ВкусВилл" -> мягкая ошибка без краша
        await nutrition.kbju_label_edit_field_start_cb(
            _fake_cb(f"kbju:label_ef:title:{pid}:0", tg_id=self.tg_id), fsm, self.db
        )
        msg_dup = _fake_msg("Тофу ВкусВилл", tg_id=self.tg_id)
        await nutrition.kbju_label_edit_text(msg_dup, fsm, self.db)
        self.assertEqual(await fsm.get_state(), nutrition.LabelEditState.edit_field.state)
        self.assertIn("уже есть этикетка", msg_dup.answer.call_args.args[0])

        await nutrition.kbju_label_edit_text(_fake_msg("Батончик Протеин (Bombbar)", tg_id=self.tg_id), fsm, self.db)
        self.assertIsNone(await fsm.get_state())

        updated = await repo.get_user_food_product_by_id(self.db, self.uid, pid)
        self.assertEqual(updated["title"], "Батончик Протеин")
        self.assertEqual(updated["brand"], "Bombbar")
        self.assertAlmostEqual(updated["per_100g"]["kcal"], 300.0)
        self.assertAlmostEqual(updated["default_serving_g"], 50.0)

        # 1-тап запись порции с карточки этикетки (50 г * 300 ккал/100г = 150 ккал)
        cb_log = _fake_cb(f"kbju:label_log:{pid}:0", tg_id=self.tg_id)
        await nutrition.kbju_label_log_cb(cb_log, self.db)
        today_str = dt.datetime.utcnow().strftime("%Y-%m-%d")
        logs = rows_to_dicts(await repo.list_meal_logs(self.db, self.uid, today_str))
        if not logs:
            # На границе полуночи UTC vs Europe/Moscow берём все записи за любую из дат
            cur = await self.db.execute("SELECT * FROM meal_logs WHERE user_id = ?", (self.uid,))
            logs = rows_to_dicts(await cur.fetchall())
        self.assertEqual(len(logs), 1)
        self.assertEqual(round(float(logs[0]["kcal"])), 150)

        # Строгая приватность: партнёр не может открыть или удалить чужую этикетку
        cb_p_view = _fake_cb(f"kbju:label_view:{pid}:0", tg_id=self.partner_tg_id, full_name="Таня")
        await nutrition.kbju_label_view_cb(cb_p_view, fsm, self.db)
        self.assertIn("не найдена", cb_p_view.answer.call_args.args[0])
        self.assertFalse(await repo.delete_user_food_product(self.db, self.partner_uid, pid))
        self.assertIsNotNone(await repo.get_user_food_product_by_id(self.db, self.uid, pid))

        # Удаление владельцем + идемпотентность
        await nutrition.kbju_label_del_ask_cb(_fake_cb(f"kbju:label_del_ask:{pid}:0", tg_id=self.tg_id), self.db)
        cb_del = _fake_cb(f"kbju:label_del_do:{pid}:0", tg_id=self.tg_id)
        await nutrition.kbju_label_del_do_cb(cb_del, self.db)
        self.assertIsNone(await repo.get_user_food_product_by_id(self.db, self.uid, pid))
        cb_del2 = _fake_cb(f"kbju:label_del_do:{pid}:0", tg_id=self.tg_id)
        await nutrition.kbju_label_del_do_cb(cb_del2, self.db)
        self.assertIn("Уже", cb_del2.answer.call_args.args[0])

    async def test_5_student_mode_blocks_kbju_labels_and_recipe_crud(self) -> None:
        self.assertTrue(_student_blocked(SimpleNamespace(data="kbju:labels:0", text=None), None))
        self.assertTrue(_student_blocked(SimpleNamespace(data=None, text="/kbju"), None))
        self.assertTrue(_student_blocked(SimpleNamespace(data=None, text="/addrecipe"), None))

        fsm = _MemFSM()
        cb_labels = _fake_cb("kbju:labels:0", tg_id=self.student_tg_id, full_name="Ученик")
        await nutrition.kbju_labels_list_cb(cb_labels, fsm, self.db)
        self.assertIn("Ученик", cb_labels.message.answer.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
