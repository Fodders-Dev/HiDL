"""Tests for Impeccable onboarding pass: 1-tap fast-start, step progress, and contextual empty states."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiosqlite

from db import repositories as repo
from db.database import init_db
from handlers import inbox, kitchen, life_vault, start, wardrobe
from utils.user import ensure_user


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


def _fake_cb(data: str, *, tg_id: int, first_name: str, full_name: str = ""):
    msg = SimpleNamespace(answer=AsyncMock(), edit_text=AsyncMock())
    return SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=tg_id, first_name=first_name, full_name=full_name or first_name),
        message=msg,
        bot=None,
        answer=AsyncMock(),
    )


class ImpeccableOnboardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.db = await aiosqlite.connect(":memory:")
        self.addAsyncCleanup(self.db.close)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA foreign_keys = ON")
        await init_db(self.db)

    async def test_1_fast_start_one_tap_with_pending_house_invite(self) -> None:
        """1-tap regfast:start creates user with smart defaults, links pending household invite, and renders Aha card."""
        owner_id = await repo.create_user(self.db, 995100, "Дима", "Europe/Moscow", "08:00", "23:30")
        hid = await repo.get_or_create_household(self.db, owner_id)
        house = dict(await repo.get_household(self.db, hid))
        invite_code = str(house["invite_code"])

        st = _MemFSM()
        tg = SimpleNamespace(id=995101, first_name="Аня", full_name="Аня")
        msg_start = SimpleNamespace(text=f"/start house_{invite_code}", from_user=tg, answer=AsyncMock())
        await start.cmd_start(msg_start, st, self.db)

        welcome_kb = msg_start.answer.await_args.kwargs["reply_markup"]
        cb_datas = [b.callback_data for row in welcome_kb.inline_keyboard for b in row]
        self.assertIn("regfast:start", cb_datas)

        cb_fast = _fake_cb("regfast:start", tg_id=995101, first_name="Аня")
        await start.regfast_start(cb_fast, st, self.db)

        user = dict(await repo.get_user_by_telegram_id(self.db, 995101))
        self.assertEqual(user["name"], "Аня")
        self.assertEqual(user["timezone"], "Europe/Moscow")
        self.assertEqual(user["wake_up_time"], "08:00")
        self.assertEqual(user["sleep_time"], "23:30")
        self.assertEqual(int(user["pulse_enabled"]), 0)
        self.assertEqual(int(user["household_id"]), int(hid))

        self.assertEqual(cb_fast.message.answer.await_count, 2)
        aha_kb = cb_fast.message.answer.await_args_list[1].kwargs["reply_markup"]
        aha_cbs = [b.callback_data for row in aha_kb.inline_keyboard for b in row]
        self.assertIn("agent:hub", aha_cbs)
        self.assertIn("hh:hub", aha_cbs)

    async def test_2_mid_flow_fast_finish_preserves_picked_choices_and_shows_steps(self) -> None:
        """Picking name/gender/mode shows Шаг 2/5..4/5 and regfast:start preserves those choices."""
        st = _MemFSM()
        cb_name = _fake_cb("regname:Илья", tg_id=995102, first_name="Илья")
        await start.regname_choice(cb_name, st)
        self.assertIn("Шаг 2/5", cb_name.message.answer.await_args.args[0])

        cb_gender = _fake_cb("reggender:male", tg_id=995102, first_name="Илья")
        await start.reggender_choice(cb_gender, st)
        self.assertIn("Шаг 3/5", cb_gender.message.answer.await_args.args[0])

        cb_mode = _fake_cb("regmode:full", tg_id=995102, first_name="Илья")
        await start.regmode_choice(cb_mode, st)
        self.assertIn("Шаг 4/5", cb_mode.message.answer.await_args.args[0])
        tz_kb = cb_mode.message.answer.await_args.kwargs["reply_markup"]
        self.assertIn("regfast:start", [b.callback_data for r in tz_kb.inline_keyboard for b in r])

        cb_fast = _fake_cb("regfast:start", tg_id=995102, first_name="Илья")
        await start.regfast_start(cb_fast, st, self.db)

        user = dict(await repo.get_user_by_telegram_id(self.db, 995102))
        self.assertEqual(user["name"], "Илья")
        self.assertEqual(user["gender"], "male")
        self.assertEqual(int(user["pulse_enabled"]), 1)

    async def test_3_empty_states_surface_examples_and_next_actions(self) -> None:
        """Empty states across diary, wardrobe, vault, and pantry explain value and give concrete examples."""
        user = dict(await ensure_user(self.db, 995103, "Лена"))

        for tab, expected in (
            ("raw", "историей разбора"),
            ("diary", "самочувствие"),
            ("idea", "хочу когда-нибудь"),
            ("done", "выполненные дела"),
        ):
            d_txt, _ = await inbox._render_diary_view(self.db, user, tab=tab)  # noqa: SLF001
            self.assertIn(expected, d_txt)

        w_txt, _ = await wardrobe.render_wardrobe_list(self.db, user)
        self.assertIn("подбирала образы под погоду", w_txt)
        self.assertIn("гардероб", w_txt)

        v_health, _ = await life_vault.render_vault_list(self.db, user, kind="health_doc")
        self.assertIn("строго лично", v_health)
        self.assertIn("гемоглобин", v_health)

        p_txt, _ = await kitchen._build_fridge_payload(self.db, 995103, "Лена")  # noqa: SLF001
        self.assertIn("скриншота корзины", p_txt)


if __name__ == "__main__":
    unittest.main()
