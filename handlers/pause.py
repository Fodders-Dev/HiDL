import datetime

from aiogram import Router, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.filters import Command

from db import repositories as repo
from keyboards.common import main_menu_keyboard
from utils.time import local_date_str, format_date_display, local_date_plus_days, utc_now
from utils import texts
from utils.affirmations import random_affirmation_text
from utils.user import ensure_user

router = Router()


async def _safe_answer(callback: types.CallbackQuery, text: str | None = None) -> None:
    try:
        if text is None:
            await callback.answer()
        else:
            await callback.answer(text)
    except TelegramBadRequest:
        pass


@router.message(lambda m: (m.text or "").strip().casefold() in {"😴 сон и пауза", "сон и пауза"})
async def pause_menu(message: types.Message) -> None:
    await message.answer("Можно включить паузу на день или настроить сон.", reply_markup=_pause_menu_keyboard())


def _pause_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🧘 Пауза на сегодня", callback_data="pause:one_day")],
        [InlineKeyboardButton(text="🌙 Настроить сон", callback_data="sleep:menu:pause")],
        [InlineKeyboardButton(text="▶️ Снять паузу", callback_data="pause:resume")],
        [InlineKeyboardButton(text="⬅️ В меню", callback_data="main:menu")],
    ])


@router.callback_query(lambda c: c.data == "pause:menu")
async def pause_menu_callback(callback: types.CallbackQuery) -> None:
    await callback.message.answer("Можно включить паузу на день или настроить сон.", reply_markup=_pause_menu_keyboard())
    await _safe_answer(callback)


@router.callback_query(lambda c: bool(c.data and c.data.startswith("pause:quick:")))
async def pause_quick_action(callback: types.CallbackQuery, db) -> None:
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    raw = str(callback.data or "").rsplit(":", 1)[-1]
    try:
        days = int(raw)
    except ValueError:
        await _safe_answer(callback, "Некорректный срок паузы")
        return
    if days not in {1, 2, 3, 7}:
        await _safe_answer(callback, "Доступны паузы на 1, 2, 3 или 7 дней")
        return
    now_utc = utc_now()
    if days == 1:
        until = local_date_str(now_utc, user["timezone"])
    else:
        until = local_date_plus_days(now_utc, user["timezone"], days - 1)
    await repo.set_user_pause(db, user["id"], until)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="▶️ Снять паузу", callback_data="pause:resume")]
        ]
    )
    await callback.message.answer(
        f"🧘 Тихая пауза включена до <b>{format_date_display(until)}</b> включительно — не дёргаю и не штрафую.\n"
        "Хорошей дороги / отдыха. Вернуть раньше можно кнопкой ниже.",
        reply_markup=kb,
    )
    await _safe_answer(callback, "Пауза включена")


@router.callback_query(lambda c: c.data in {"pause:one_day", "pause:resume"})
async def pause_menu_action(callback: types.CallbackQuery, db) -> None:
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    if callback.data == "pause:resume":
        await repo.clear_user_pause(db, user["id"])
        text = "Пауза снята, напоминания снова активны."
    else:
        until = local_date_str(utc_now(), user["timezone"])
        await repo.set_user_pause(db, user["id"], until)
        text = f"Пауза включена до {format_date_display(until)}."
    await callback.message.answer(text, reply_markup=main_menu_keyboard(dict(user)))
    await _safe_answer(callback)


@router.message(Command("pause"))
async def pause(message: types.Message, db) -> None:
    user = await ensure_user(db, message.from_user.id, message.from_user.full_name)

    parts = message.text.strip().split()
    if len(parts) < 2:
        await message.answer(
            texts.error("указать, на сколько дней поставить на паузу, например «3»."),
        )
        return
    try:
        days = int(parts[1])
        if days < 1:
            raise ValueError
    except Exception:
        await message.answer(
            texts.error("нужно целое число дней, например «3»."),
        )
        return

    now_utc = utc_now()
    pause_until = local_date_plus_days(now_utc, user["timezone"], days)
    await repo.set_user_pause(db, user["id"], pause_until)
    await message.answer(
        f"{texts.GENTLE_ON}\nПауза до {pause_until}. Вернуть раньше — кнопка «Щадящий режим».",
        reply_markup=main_menu_keyboard(dict(user)),
    )
    # Мягкая поддержка при паузе
    aff = random_affirmation_text()
    if aff:
        await message.answer(
            f"И на паузу возьмём такую мысль:\n\n<i>{aff}</i>",
            reply_markup=main_menu_keyboard(dict(user)),
        )


@router.message(Command("resume"))
async def resume(message: types.Message, db) -> None:
    user = await ensure_user(db, message.from_user.id, message.from_user.full_name)
    await repo.clear_user_pause(db, user["id"])
    await message.answer(
        "Пауза снята, напоминания снова активны.", reply_markup=main_menu_keyboard(dict(user))
    )
