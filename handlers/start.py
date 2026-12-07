from aiogram import Router, types
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
import datetime
import html

from db import repositories as repo
from keyboards.common import main_menu_keyboard
from services import desk_service, household_service
from utils import texts
from utils.time import is_valid_timezone, parse_hhmm, tzinfo_from_string, utc_now
from utils.profile import ALL_MODULES, MODULE_META, format_modules_list, is_karma_enabled, is_module_enabled, is_student_mode
from utils.sender import safe_edit

router = Router()


class Registration(StatesGroup):
    name = State()
    gender = State()
    start_mode = State()
    timezone = State()
    wake_up = State()
    sleep = State()


def _gender_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="👩 Она", callback_data="reggender:female"),
                InlineKeyboardButton(text="👨 Он", callback_data="reggender:male"),
            ],
            [InlineKeyboardButton(text="🙂 Не важно", callback_data="reggender:neutral")],
        ]
    )


def _start_mode_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🌿 Спокойный (без пингов сна и кармы)", callback_data="regmode:calm")],
            [InlineKeyboardButton(text="🔥 Полный (режим дня, сон и карма)", callback_data="regmode:full")],
        ]
    )


def _tz_preset_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Москва +3", callback_data="regtz:Europe/Moscow"),
                InlineKeyboardButton(text="Калининград +2", callback_data="regtz:Europe/Kaliningrad"),
            ],
            [
                InlineKeyboardButton(text="Самара +4", callback_data="regtz:Europe/Samara"),
                InlineKeyboardButton(text="Екб +5", callback_data="regtz:Asia/Yekaterinburg"),
            ],
            [
                InlineKeyboardButton(text="Омск +6", callback_data="regtz:Asia/Omsk"),
                InlineKeyboardButton(text="Новосиб +7", callback_data="regtz:Asia/Novosibirsk"),
            ],
            [InlineKeyboardButton(text="✍️ Введу свой / время HH:MM", callback_data="regtz:manual")],
            [InlineKeyboardButton(text="⚡ Завершить по умолчанию", callback_data="regfast:start")],
        ]
    )


def _wake_preset_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="06:30", callback_data="regwake:06:30"),
                InlineKeyboardButton(text="07:00", callback_data="regwake:07:00"),
                InlineKeyboardButton(text="07:30", callback_data="regwake:07:30"),
            ],
            [
                InlineKeyboardButton(text="08:00", callback_data="regwake:08:00"),
                InlineKeyboardButton(text="09:00", callback_data="regwake:09:00"),
                InlineKeyboardButton(text="10:00", callback_data="regwake:10:00"),
            ],
            [InlineKeyboardButton(text="⚡ Завершить по умолчанию", callback_data="regfast:start")],
        ]
    )


def _sleep_preset_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="22:30", callback_data="regsleep:22:30"),
                InlineKeyboardButton(text="23:00", callback_data="regsleep:23:00"),
                InlineKeyboardButton(text="23:30", callback_data="regsleep:23:30"),
            ],
            [
                InlineKeyboardButton(text="00:00", callback_data="regsleep:00:00"),
                InlineKeyboardButton(text="00:30", callback_data="regsleep:00:30"),
                InlineKeyboardButton(text="01:00", callback_data="regsleep:01:00"),
            ],
            [InlineKeyboardButton(text="⚡ Завершить по умолчанию", callback_data="regfast:start")],
        ]
    )


async def _handle_reg_cancel(message: types.Message, state: FSMContext) -> bool:
    if (message.text or "").strip().lower() in {"отмена", "назад"}:
        await state.clear()
        await message.answer(
            "Отменила настройку. Если захочешь продолжить — набери /start.",
            reply_markup=main_menu_keyboard(),
        )
        return True
    return False


def _extract_house_invite_code(text: str | None) -> str:
    parts = (text or "").strip().split(maxsplit=1)
    if len(parts) > 1 and parts[1].startswith("house_"):
        return parts[1][len("house_") :].strip()
    return ""


@router.message(CommandStart())
async def cmd_start(message: types.Message, state: FSMContext, db) -> None:
    invite_code = _extract_house_invite_code(message.text)
    user = await repo.get_user_by_telegram_id(db, message.from_user.id)
    if user:
        user_d = dict(user)
        safe_name = html.escape(str(user_d.get("name") or ""))
        if invite_code:
            house = await repo.get_household_by_code(db, invite_code)
            if house:
                await repo.set_user_household(db, user_d["id"], int(house["id"]))
                user_d["household_id"] = int(house["id"])
                await household_service.notify_household_partners(
                    getattr(message, "bot", None),
                    db,
                    user_d,
                    f"🏠 <b>{safe_name}</b> присоединился(-ась) к общему дому по приглашению.",
                )
                await message.answer(
                    f"🏠 Подключила тебя к общему дому!\n"
                    "Теперь холодильник, список покупок, общие рецепты, меню и общие счета синхронизированы.",
                    reply_markup=main_menu_keyboard(user_d),
                )
            else:
                await message.answer(
                    "Код приглашения в дом не найден или устарел. Можно ввести свежий в ⚙ Настройки → Общий дом.",
                    reply_markup=main_menu_keyboard(user_d),
                )
            return
        if is_student_mode(user):
            greeting = f"С возвращением, {safe_name}! Продолжим с планом, занятиями или напоминаниями?"
        else:
            greeting = f"С возвращением, {safe_name}! Чем помочь сегодня?"
        await message.answer(
            greeting,
            reply_markup=main_menu_keyboard(user_d),
        )
        return

    await state.clear()
    if invite_code:
        await state.update_data(pending_house_code=invite_code)
    first_name = message.from_user.first_name or "друг"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⚡ Быстрый старт (Дела + Еда, Москва)", callback_data="regfast:start")],
            [InlineKeyboardButton(text="🧩 Выбрать свои модули", callback_data="regmod:open")],
            [
                InlineKeyboardButton(text=f"Да, {first_name}", callback_data=f"regname:{first_name}"),
                InlineKeyboardButton(text="Другое имя", callback_data="regname:other"),
            ],
        ]
    )
    await message.answer(
        "Привет 👋\n"
        "Я <b>HiDL</b> — личный и домашний помощник прямо в Telegram: голосовые/фото в дела и покупки, "
        "якоря дня, холодильник и общий дом для пары — без лишнего шума и чувства вины.\n\n"
        "Настройка займёт <b>~30 секунд</b> — или жми <b>«⚡ Быстрый старт»</b> (Дела + Еда в спокойном режиме), "
        "либо выбери нужные разделы кнопкой ниже.\n\n"
        f"<i>Шаг 1/5</i> · Можно буду звать тебя <b>{html.escape(first_name)}</b>?",
        reply_markup=kb,
        parse_mode="HTML",
    )


def _render_regmod_payload(selected: list[str], has_invite: bool = False) -> tuple[str, InlineKeyboardMarkup]:
    active = format_modules_list(selected)
    lines = [
        "🧩 <b>Выбери, с чего начнём</b>",
        "<i>Остальное не будет мешаться в меню, а подключить любой раздел можно в любой момент в Настройках.</i>\n",
    ]
    rows: list[list[InlineKeyboardButton]] = []
    for mod_key in ALL_MODULES:
        icon, title, desc = MODULE_META[mod_key]
        is_on = mod_key in active
        if mod_key == "day":
            lines.append(f"✅ {icon} <b>{title}</b> — {desc} <i>(основа)</i>")
            continue
        lines.append(f"{'✅' if is_on else '⭕️'} {icon} <b>{title}</b> — {desc}")
        rows.append([
            InlineKeyboardButton(
                text=f"{'✅' if is_on else '➕'} {icon} {title}",
                callback_data=f"regmod:toggle:{mod_key}",
            )
        ])
    if has_invite and "family" not in active:
        lines.append("\n<i>💡 У тебя есть приглашение в «Наш дом» — при желании включи модуль Семья выше.</i>")
    rows.append([
        InlineKeyboardButton(text="🚀 Готово, погнали", callback_data="regmod:apply"),
        InlineKeyboardButton(text="⚡ Быстрый старт", callback_data="regfast:start"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(lambda c: c.data and c.data.startswith("regmod:"))
async def regmod_callbacks(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    parts = callback.data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    data = await state.get_data()
    pending_code = str(data.get("pending_house_code") or "").strip()
    default_mods = ["day", "kitchen"] + (["family"] if pending_code else [])
    selected = list(data.get("selected_modules") or default_mods)

    if action == "open":
        await state.update_data(selected_modules=format_modules_list(selected))
        txt, kb = _render_regmod_payload(selected, bool(pending_code))
        await callback.message.answer(txt, reply_markup=kb, parse_mode="HTML")
        await callback.answer()
        return

    if action == "toggle" and len(parts) > 2:
        mod_key = parts[2]
        if mod_key in ALL_MODULES and mod_key != "day":
            norm = format_modules_list(selected)
            if mod_key in norm:
                norm.remove(mod_key)
            else:
                norm.append(mod_key)
            norm = format_modules_list(norm)
            await state.update_data(selected_modules=norm)
            txt, kb = _render_regmod_payload(norm, bool(pending_code))
            await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")
        await callback.answer()
        return

    if action == "apply":
        existing = await repo.get_user_by_telegram_id(db, callback.from_user.id)
        if existing:
            await state.clear()
            await callback.message.answer("Ты уже с нами — открываю меню.", reply_markup=main_menu_keyboard(dict(existing)))
            await callback.answer()
            return
        first_name = getattr(callback.from_user, "first_name", None) or getattr(callback.from_user, "full_name", None) or "друг"
        await state.update_data(
            name=str(data.get("name") or first_name),
            gender=str(data.get("gender") or "neutral"),
            start_mode="calm",
            timezone=str(data.get("timezone") or "Europe/Moscow"),
            wake_up=str(data.get("wake_up") or "08:00"),
            selected_modules=format_modules_list(selected),
        )
        await _finish_registration(
            callback.message,
            state,
            db,
            callback.from_user,
            "23:30",
            bot=getattr(callback, "bot", None),
        )
        await callback.answer("Готово!")
        return

    await callback.answer()


@router.callback_query(lambda c: c.data == "regfast:start")
async def regfast_start(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    existing = await repo.get_user_by_telegram_id(db, callback.from_user.id)
    if existing:
        await state.clear()
        await callback.message.answer(
            "Ты уже с нами — открываю меню.",
            reply_markup=main_menu_keyboard(dict(existing)),
        )
        await callback.answer()
        return

    data = await state.get_data()
    first_name = getattr(callback.from_user, "first_name", None) or getattr(callback.from_user, "full_name", None) or "друг"
    await state.update_data(
        name=str(data.get("name") or first_name),
        gender=str(data.get("gender") or "neutral"),
        start_mode=str(data.get("start_mode") or "calm"),
        timezone=str(data.get("timezone") or "Europe/Moscow"),
        wake_up=str(data.get("wake_up") or "08:00"),
    )
    await _finish_registration(
        callback.message,
        state,
        db,
        callback.from_user,
        "23:30",
        bot=getattr(callback, "bot", None),
    )
    await callback.answer("Готово!")


@router.callback_query(lambda c: c.data and c.data.startswith("regname:"))
async def regname_choice(callback: types.CallbackQuery, state: FSMContext) -> None:
    choice = callback.data.split(":")[1]
    if choice != "other":
        await state.update_data(name=choice)
        await state.set_state(Registration.gender)
        await callback.message.answer(
            "<i>Шаг 2/5</i> · Как мне к тебе обращаться? Это нужно, чтобы писать окончания правильно (сделал/сделала).",
            reply_markup=_gender_keyboard(),
            parse_mode="HTML",
        )
    else:
        await state.set_state(Registration.name)
        await callback.message.answer("Как к тебе обращаться?")
    await callback.answer()


@router.message(Registration.name, lambda m: bool(m.text and not m.text.startswith("/")))
async def reg_name(message: types.Message, state: FSMContext) -> None:
    if await _handle_reg_cancel(message, state):
        return
    await state.update_data(name=(message.text or "").strip() or message.from_user.first_name or "друг")
    await state.set_state(Registration.gender)
    await message.answer(
        "<i>Шаг 2/5</i> · Как мне к тебе обращаться? Это нужно, чтобы писать окончания правильно (сделал/сделала).",
        reply_markup=_gender_keyboard(),
        parse_mode="HTML",
    )


@router.callback_query(lambda c: c.data and c.data.startswith("reggender:"))
async def reggender_choice(callback: types.CallbackQuery, state: FSMContext) -> None:
    gender = callback.data.split(":")[1]
    if gender not in {"male", "female", "neutral"}:
        await callback.answer()
        return
    await state.update_data(gender=gender)
    await state.set_state(Registration.start_mode)
    await callback.message.answer(
        "<i>Шаг 3/5</i> · Как начнём знакомство? Потом легко переключить в Настройках:\n"
        "• <b>Спокойный</b> — без утренних/вечерних пингов сна и кармы, только то, о чём сам попросишь.\n"
        "• <b>Полный</b> — мягкий режим дня, чек-ины сна и карма.",
        reply_markup=_start_mode_keyboard(),
        parse_mode="HTML",
    )
    await callback.answer("Сохранено")


@router.callback_query(lambda c: c.data and c.data.startswith("regmode:"))
async def regmode_choice(callback: types.CallbackQuery, state: FSMContext) -> None:
    mode = callback.data.split(":", 1)[1]
    if mode not in {"calm", "full"}:
        await callback.answer()
        return
    await state.update_data(start_mode=mode)
    await state.set_state(Registration.timezone)
    await callback.message.answer(
        "<i>Шаг 4/5</i> · Выбери часовой пояс (или напиши текущее время <code>HH:MM</code> / <code>UTC+3</code>):",
        reply_markup=_tz_preset_keyboard(),
        parse_mode="HTML",
    )
    await callback.answer("Сохранено")


@router.callback_query(lambda c: c.data and c.data.startswith("regtz:"))
async def regtz_choice(callback: types.CallbackQuery, state: FSMContext) -> None:
    tz_val = callback.data.split(":", 1)[1]
    if tz_val == "manual":
        await state.set_state(Registration.timezone)
        await callback.message.answer(
            "Пришли текущее локальное время (например <code>14:30</code>) или пояс вроде <code>Europe/Moscow</code> / <code>UTC+3</code>.",
            parse_mode="HTML",
        )
        await callback.answer()
        return
    if not is_valid_timezone(tz_val):
        await callback.answer("Не удалось распознать пояс.", show_alert=True)
        return
    await state.update_data(timezone=tz_val)
    await state.set_state(Registration.wake_up)
    await callback.message.answer(
        f"<i>Шаг 5/5</i> · Часовой пояс: <b>{html.escape(tz_val)}</b>. Во сколько обычно просыпаешься? Выбери ниже или напиши <code>HH:MM</code>.",
        reply_markup=_wake_preset_keyboard(),
        parse_mode="HTML",
    )
    await callback.answer("Сохранено")


@router.message(Registration.timezone, lambda m: bool(m.text and not m.text.startswith("/")))
async def reg_timezone(message: types.Message, state: FSMContext) -> None:
    if await _handle_reg_cancel(message, state):
        return
    tz_raw = message.text.strip()
    local_t = parse_hhmm(tz_raw)
    if local_t is not None:
        now_utc = utc_now()
        utc_min = now_utc.hour * 60 + now_utc.minute
        loc_min = local_t.hour * 60 + local_t.minute
        diff_min = loc_min - utc_min
        if diff_min <= -12 * 60:
            diff_min += 24 * 60
        elif diff_min > 14 * 60:
            diff_min -= 24 * 60
        offset_h = int(round(diff_min / 60.0))
        tz_raw = "UTC" if offset_h == 0 else (f"UTC+{offset_h}" if offset_h > 0 else f"UTC{offset_h}")
    if not is_valid_timezone(tz_raw):
        await message.answer(
            texts.error("не распознала часовой пояс. Пример: Europe/Moscow, UTC+3 или текущее время HH:MM."),
        )
        return

    await state.update_data(timezone=tz_raw)
    await state.set_state(Registration.wake_up)
    await message.answer(
        f"<i>Шаг 5/5</i> · Часовой пояс: <b>{html.escape(tz_raw)}</b>. Во сколько обычно просыпаешься? Выбери ниже или напиши <code>HH:MM</code>.",
        reply_markup=_wake_preset_keyboard(),
        parse_mode="HTML",
    )


@router.callback_query(lambda c: c.data and c.data.startswith("regwake:"))
async def regwake_choice(callback: types.CallbackQuery, state: FSMContext) -> None:
    hhmm = callback.data.split(":", 1)[1].strip()
    if not parse_hhmm(hhmm):
        await callback.answer()
        return
    await state.update_data(wake_up=hhmm)
    await state.set_state(Registration.sleep)
    await callback.message.answer(
        "Во сколько обычно ложишься спать? Выбери ниже или напиши <code>HH:MM</code>.",
        reply_markup=_sleep_preset_keyboard(),
        parse_mode="HTML",
    )
    await callback.answer("Сохранено")


@router.message(Registration.wake_up, lambda m: bool(m.text and not m.text.startswith("/")))
async def reg_wake_up(message: types.Message, state: FSMContext) -> None:
    if await _handle_reg_cancel(message, state):
        return
    time_value = parse_hhmm(message.text.strip())
    if not time_value:
        await message.answer(
            texts.error("не распознала время. Формат HH:MM, например 07:30."),
        )
        return
    await state.update_data(wake_up=message.text.strip())
    await state.set_state(Registration.sleep)
    await message.answer(
        "Во сколько обычно ложишься спать? Выбери ниже или напиши <code>HH:MM</code>.",
        reply_markup=_sleep_preset_keyboard(),
        parse_mode="HTML",
    )


async def _finish_registration(
    target_message: types.Message,
    state: FSMContext,
    db,
    tg_user,
    sleep_hhmm: str,
    bot=None,
) -> None:
    data = await state.get_data()
    name = str(data.get("name") or getattr(tg_user, "first_name", None) or getattr(tg_user, "full_name", None) or "друг")
    timezone = str(data.get("timezone") or "Europe/Moscow")
    wake_up = str(data.get("wake_up") or "08:00")
    gender = str(data.get("gender") or "neutral")
    start_mode = str(data.get("start_mode") or "full")
    pending_code = str(data.get("pending_house_code") or "").strip()
    raw_mods = data.get("selected_modules")
    if raw_mods:
        chosen_modules = format_modules_list(list(raw_mods))
    elif start_mode == "calm":
        chosen_modules = format_modules_list(["day", "kitchen"] + (["family"] if pending_code else []))
    else:
        chosen_modules = list(ALL_MODULES)

    user_id = await repo.create_user(
        conn=db,
        telegram_id=tg_user.id,
        name=name,
        timezone=timezone,
        wake_up_time=wake_up,
        sleep_time=sleep_hhmm,
        gender=gender,
    )
    await repo.ensure_user_routines(db, user_id)
    await repo.update_user_modules(db, user_id, chosen_modules)
    if start_mode == "calm":
        await repo.update_user_pulse_flags(db, user_id, pulse_enabled=False)
        await repo.update_user_karma_enabled(db, user_id, False)
        await repo.update_agent_profile(db, user_id, schedule_style="anchors")
    else:
        await repo.update_user_karma_enabled(db, user_id, True)
        await repo.update_agent_profile(db, user_id, schedule_style="timeline")

    new_user = dict(await repo.get_user(db, user_id))
    joined_house_note = ""
    if pending_code:
        house = await repo.get_household_by_code(db, pending_code)
        if house:
            await repo.set_user_household(db, user_id, int(house["id"]))
            if "family" not in chosen_modules:
                chosen_modules = await repo.update_user_modules(db, user_id, [*chosen_modules, "family"])
            new_user = dict(await repo.get_user(db, user_id))
            await household_service.notify_household_partners(
                bot or getattr(target_message, "bot", None),
                db,
                new_user,
                f"🏠 <b>{html.escape(name)}</b> присоединился(-ась) к общему дому по приглашению.",
            )
            joined_house_note = "\n\n🏠 Кстати, подключила тебя к общему дому по приглашению!"
    await state.clear()

    active_names = ", ".join(MODULE_META[m][1] for m in chosen_modules if m in MODULE_META)
    mode_note = (
        "🌿 Включён спокойный режим (без пингов сна/кармы, Агент дня в режиме «Якоря дня»)."
        if start_mode == "calm"
        else "🔥 Включён полный режим (режим дня, сон и карма)."
    )
    await target_message.answer(
        f"Принято, {html.escape(name)}! {mode_note}\n"
        f"🧩 Активные модули: <b>{html.escape(active_names)}</b>."
        f"{joined_house_note}\n\n"
        "Кнопки меню внизу подстроены под выбранное. Поменять режим, время или модули можно в любой момент: <b>⚙ Ещё → ⚙ Настройки</b> (и <b>🧩 Модули</b>).",
        reply_markup=main_menu_keyboard(new_user),
        parse_mode="HTML",
    )

    row_top = [
        InlineKeyboardButton(text="🎬 Собрать мой день", callback_data="agent:hub"),
        InlineKeyboardButton(text="📅 План на сегодня", callback_data="today:menu"),
    ]
    row_extra: list[InlineKeyboardButton] = []
    if "kitchen" in chosen_modules:
        row_extra.append(InlineKeyboardButton(text="🍳 Что приготовить?", callback_data="kitchen:quick_pick"))
    if "family" in chosen_modules or pending_code:
        row_extra.append(InlineKeyboardButton(text="🏠 Наш дом (пара)", callback_data="hh:hub"))
    wow_rows = [row_top]
    if row_extra:
        wow_rows.append(row_extra)
    wow_rows.append([InlineKeyboardButton(text="🧩 Настроить модули", callback_data="settings:modules")])
    wow_kb = InlineKeyboardMarkup(inline_keyboard=wow_rows)
    await target_message.answer(
        "✨ <b>Что можно попробовать прямо сейчас:</b>\n"
        "1) Надиктуй голосом или напиши одной фразой:\n"
        "<i>«купить молоко, завтра в 15 позвонить маме, потратил 650 на кофе»</i>\n"
        "2) Скинь <b>фото тарелки или скрин корзины</b> — посчитаю КБЖУ или разберу продукты в холодильник.\n"
        "3) Нажми <b>«🎬 Собрать мой день»</b> — выстрою график с утренним буфером, шагами и отдыхом.",
        reply_markup=wow_kb,
        parse_mode="HTML",
    )


@router.callback_query(lambda c: c.data and c.data.startswith("regsleep:"))
async def regsleep_choice(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    hhmm = callback.data.split(":", 1)[1].strip()
    if not parse_hhmm(hhmm):
        await callback.answer()
        return
    await _finish_registration(
        callback.message,
        state,
        db,
        callback.from_user,
        hhmm,
        bot=getattr(callback, "bot", None),
    )
    await callback.answer("Готово!")


@router.message(Registration.sleep, lambda m: bool(m.text and not m.text.startswith("/")))
async def reg_sleep(message: types.Message, state: FSMContext, db) -> None:
    if await _handle_reg_cancel(message, state):
        return
    time_value = parse_hhmm(message.text.strip())
    if not time_value:
        await message.answer(
            texts.error("не распознала время. Формат HH:MM, например 23:30."),
        )
        return
    await _finish_registration(
        message,
        state,
        db,
        message.from_user,
        message.text.strip(),
        bot=getattr(message, "bot", None),
    )


@router.message(Command("help"))
async def cmd_help(message: types.Message, db) -> None:
    user_row = await repo.get_user_by_telegram_id(db, message.from_user.id)
    user = dict(user_row) if user_row else None
    if is_student_mode(user):
        await message.answer(
            "📅 Сегодня — план дня и напоминания.\n🎬 /agent — личный агент дня и шаги по задачам.\n"
            "🌙 /evening · 📊 /week — вечернее закрытие дня и итоги недели.\n"
            "📚 Учёба / Desk — занятия и задания.\n"
            "☕ Кафе фокуса — короткий старт работы.\n😴 Сон и пауза — бережный режим.\n"
            "Любой текст или голос можно отправить сюда — я помогу разложить его по плану.",
            reply_markup=main_menu_keyboard(user),
        )
        return
    has_desk = bool(user and await desk_service.get_link_for_user(db, int(user["id"])))
    mod_k = is_module_enabled(user, "kitchen")
    mod_h = is_module_enabled(user, "home")
    mod_w = is_module_enabled(user, "wellness")
    mod_f = is_module_enabled(user, "family")
    karma_on = is_karma_enabled(user)

    bullets = ["• 📅 Сегодня — план дня, главное сейчас и прогресс"]
    if mod_k:
        bullets.append("• 🍽 Еда и покупки — рецепты, холодильник и список покупок")
    if karma_on:
        bullets.append("• 🌙 Сон и карма — мягкий режим дня и чек-ины")
    elif mod_w:
        bullets.append("• 🌙 Сон и ритм — график сна и мягкие чек-ины")
    bullets.append("• 🗓 Расписание и 📓 Дневник — события, мысли и дела")
    extra_names = ["🎬 Агент дня", "☕ Фокус"]
    if mod_f:
        extra_names.append("🏠 Наш дом (пара)")
    if mod_h:
        extra_names.extend(["👗 Гардероб", "🧠 Память дома", "🧹 Уборка", "💰 Деньги"])
    if mod_w:
        extra_names.extend(["💊 Витамины", "🏋️ Спорт", "🔥 КБЖУ"])
    extra_names.append("🧩 Модули и ⚙ Настройки")
    bullets.append("• ⚙ Ещё — " + ", ".join(extra_names))
    if has_desk:
        bullets.append("• 📚 /desk — занятия и задания из Fodder's Desk")

    cmds = ["/agent", "/evening", "/week", "/today", "/diary"]
    if mod_k:
        cmds.append("/pantry")
    if mod_h:
        cmds.extend(["/wardrobe", "/vault"])
    if mod_f:
        cmds.append("/house")
    cmds.extend(["/reminders", "/sleep", "/settings", "/feedback"])

    examples = ["• «купить молоко, завтра в 15 позвонить маме»"]
    if mod_h:
        examples.append("• «что надеть сегодня?», «где лежит загранпаспорт?», «потратил 650 на кофе»")
    if mod_k or mod_w:
        examples.append("• «что на завтрак?» или скинуть фото еды / скрин корзины")
    examples.append("• задать вопрос по сну, делам или плану")

    await message.answer(
        "В обычной жизни достаточно кнопок меню внизу — команды учить не нужно.\n\n"
        + "\n".join(bullets)
        + "\n\n✨ <b>Попробуй просто написать или надиктовать голосом в чат:</b>\n"
        + "\n".join(examples)
        + "\n\nПолезные команды:\n"
        + " • ".join(cmds)
        + "\n/help_now — срочная поддержка, когда мало сил",
        reply_markup=main_menu_keyboard(user),
        parse_mode="HTML",
    )


@router.message(Command("talk"))
async def talk_placeholder(message: types.Message) -> None:
    await message.answer(
        "Просто напиши или надиктуй голосовое обычными словами.\n"
        "Я сохраню текст, разложу дела, покупки, напоминания, мысли и идеи — и дам кнопки, чтобы поправить или отменить.\n"
        "Записи дневника и экспорт: /diary.",
        reply_markup=main_menu_keyboard(),
    )
