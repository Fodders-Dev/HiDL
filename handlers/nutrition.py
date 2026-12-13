"""Дневник КБЖУ на день: цели, учёт еды по фото/тексту/рецептам и подсказки."""

from __future__ import annotations

import datetime
from html import escape as _h
import io
import re
import secrets
import time
from typing import Any, Dict, List, Optional, Tuple

from aiogram import F, Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from db import repositories as repo
from keyboards.common import main_menu_keyboard
from services import fitness_nutrition, inbox_service, kitchen_ai, nutrition_web, pulse_service, stt
from utils.menu_match import match_menu_label
from utils.pantry import format_quantity
from utils.profile import is_student_mode
from utils.rows import rows_to_dicts
from utils.sender import safe_edit
from utils.time import local_date_str, utc_now
from utils.user import ensure_user

router = Router()


async def _pantry_deduct_rows_for_meal(
    db, user: dict, meal_text: str
) -> List[List[InlineKeyboardButton]]:
    """Построить строки inline-кнопок 1-тап списания из холодильника для записанной еды."""
    if is_student_mode(user):
        return []
    txt = (meal_text or "").strip()
    if not txt:
        return []
    local_today = local_date_str(utc_now(), user.get("timezone") or "UTC")
    pantry = rows_to_dicts(await repo.list_active_fresh_pantry_items(db, int(user["id"]), local_today))
    matches = kitchen_ai.find_pantry_matches_for_meal_text(pantry, txt, limit=3)
    return [
        [
            InlineKeyboardButton(
                text=str(m["btn_label"]),
                callback_data=f"kbju:pantry_deduct:{int(m['pantry_id'])}:{float(m['deduct_qty']):g}",
            )
        ]
        for m in matches
    ]


class MealAddState(StatesGroup):
    waiting_input = State()
    confirm = State()


class MealRefineState(StatesGroup):
    waiting_input = State()


class LabelEditState(StatesGroup):
    add_input = State()
    edit_field = State()


_MEAL_PREVIEW_CACHE: Dict[Tuple[int, str], Tuple[float, Dict[str, Any]]] = {}
_MEAL_PREVIEW_TTL_SEC = 3600.0
_MEAL_PREVIEW_MAX_ITEMS = 300


def _prune_meal_preview_cache(now_ts: float) -> None:
    expired = [k for k, (ts, _) in _MEAL_PREVIEW_CACHE.items() if (now_ts - ts) > _MEAL_PREVIEW_TTL_SEC]
    for k in expired:
        _MEAL_PREVIEW_CACHE.pop(k, None)
    if len(_MEAL_PREVIEW_CACHE) > _MEAL_PREVIEW_MAX_ITEMS:
        oldest = sorted(_MEAL_PREVIEW_CACHE.items(), key=lambda item: item[1][0])
        for k, _ in oldest[: len(_MEAL_PREVIEW_CACHE) - _MEAL_PREVIEW_MAX_ITEMS]:
            _MEAL_PREVIEW_CACHE.pop(k, None)


def _store_meal_preview(tg_id: int, pid: str, parsed: Dict[str, Any]) -> None:
    now_ts = time.monotonic()
    _prune_meal_preview_cache(now_ts)
    _MEAL_PREVIEW_CACHE[(int(tg_id), str(pid))] = (now_ts, dict(parsed))


def _get_meal_preview(tg_id: int, pid: str) -> Optional[Dict[str, Any]]:
    now_ts = time.monotonic()
    _prune_meal_preview_cache(now_ts)
    entry = _MEAL_PREVIEW_CACHE.get((int(tg_id), str(pid)))
    return dict(entry[1]) if entry else None


def _pop_meal_preview(tg_id: int, pid: str) -> Optional[Dict[str, Any]]:
    entry = _MEAL_PREVIEW_CACHE.pop((int(tg_id), str(pid)), None)
    return dict(entry[1]) if entry else None


def _progress_bar(current: float, target: float, width: int = 10) -> str:
    if target <= 0:
        return "░" * width
    ratio = max(0.0, min(1.0, float(current) / float(target)))
    filled = max(0, min(width, round(ratio * width)))
    return "█" * filled + "░" * (width - filled)


def _format_macro_row(label: str, eaten: float, target: float) -> str:
    rem = max(0, int(round(target - eaten)))
    over = max(0, int(round(eaten - target)))
    tail = f"+{over} сверх" if over > 0 else f"ост. {rem} г"
    return f"• {label}: <b>{round(eaten):.0f}</b> / {int(round(target))} г ({tail})"


async def render_kbju_card(
    db,
    user: Dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> Tuple[str, InlineKeyboardMarkup]:
    """Сформировать карточку личного КБЖУ на сегодня (текст + клавиатура)."""
    now = now_utc or utc_now()
    advice = await fitness_nutrition.get_daily_nutrition_advice(db, user, now_utc=now)
    targets = advice["targets"]
    eaten = advice["eaten"]
    remaining = advice["remaining"]
    over = advice["over"]
    meals: List[Dict[str, Any]] = advice["meals"]

    bar = _progress_bar(eaten["kcal"], targets["kcal"])
    mindful = bool(targets.get("mindful_mode"))
    coach_code = str(user.get("coach_mode") or "balanced").strip().lower()
    c_emoji, c_label, _ = fitness_nutrition.COACH_MODES.get(
        coach_code, fitness_nutrition.COACH_MODES["balanced"]
    )
    kcal_status = (
        f"перебор на {over['kcal']} ккал"
        if over["kcal"] > 0
        else f"осталось {remaining['kcal']} ккал"
    )
    lines = [
        f"🔥 <b>Твой КБЖУ на сегодня</b> ({_h(advice['local_date'])})",
        f"Цель: {_h(targets['goal_label'])} · Коуч: {c_emoji} {_h(c_label)}",
    ]
    if mindful:
        lines.append(
            f"🧘 Осознанный режим без жёстких цифр: сегодня записано блюд — <b>{int(eaten.get('meals_count') or 0)}</b> "
            f"(~{eaten['kcal']} ккал, белок ~{round(eaten['protein_g']):.0f} г)."
        )
    else:
        lines.append(f"<code>[{bar}]</code> <b>{eaten['kcal']}</b> / {targets['kcal']} ккал ({kcal_status})")
        if targets.get("workout_bonus_kcal"):
            lines.append(f"🏃 Бонус за тренировку сегодня: +{targets['workout_bonus_kcal']} ккал и +10 г белка")
        if targets.get("is_estimated"):
            lines.append("<i>Параметры тела пока примерные — уточни рост/возраст/вес в «⚖ Умные весы».</i>")

        lines.append("")
        lines.append(_format_macro_row("🥩 Белок", eaten["protein_g"], targets["protein_g"]))
        lines.append(_format_macro_row("🥑 Жиры", eaten["fat_g"], targets["fat_g"]))
        lines.append(_format_macro_row("🌾 Углеводы", eaten["carbs_g"], targets["carbs_g"]))

        if advice["eat_more"]:
            lines.append("\n💡 <b>Что хорошо бы съесть:</b>\n• " + "\n• ".join(_h(x) for x in advice["eat_more"]))
        if advice["go_easy_on"]:
            lines.append("\n⚠️ <b>От чего лучше воздержаться:</b>\n• " + "\n• ".join(_h(x) for x in advice["go_easy_on"]))

    rows: List[List[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="➕ Записать еду (фото / текст)", callback_data="kbju:add")],
        [
            InlineKeyboardButton(text="🍳 Что приготовить?", callback_data="kitchen:quick_pick"),
            InlineKeyboardButton(text="✨ ИИ-шеф", callback_data="kitchen:ai_chef"),
        ],
    ]

    if meals:
        lines.append("\n🍽 <b>Записано сегодня:</b>")
        del_btns = []
        for idx, meal in enumerate(meals[-6:], 1):
            lines.append(
                f"{idx}. {_h(meal['title'])} — {int(round(float(meal.get('kcal') or 0)))} ккал "
                f"(Б{float(meal.get('protein_g') or 0):g}/Ж{float(meal.get('fat_g') or 0):g}/У{float(meal.get('carbs_g') or 0):g})"
            )
            del_btns.append(
                InlineKeyboardButton(text=f"🗑 #{idx}", callback_data=f"kbju:del:{meal['id']}")
            )
        for i in range(0, len(del_btns), 3):
            rows.append(del_btns[i : i + 3])

    labels_count = await repo.count_user_food_products(db, int(user["id"]))
    labels_btn_text = f"🏷 Мои этикетки ({labels_count})" if labels_count > 0 else "🏷 Мои этикетки"
    rows.append(
        [
            InlineKeyboardButton(text="🎯 Цель и коуч", callback_data="fit:coach_menu"),
            InlineKeyboardButton(text="⚖ Тело и весы", callback_data="fit:body"),
        ]
    )
    rows.append([InlineKeyboardButton(text=labels_btn_text, callback_data="kbju:labels:0")])
    rows.append([InlineKeyboardButton(text="⬅️ Кухня", callback_data="kitchen:main")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("kbju"))
@router.message(lambda m: match_menu_label(m.text, {"кбжу", "мой кбжу", "калории"}))
async def cmd_kbju(message: types.Message, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    text, kb = await render_kbju_card(db, user)
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data == "kbju:today")
async def kbju_today_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    text, kb = await render_kbju_card(db, user)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


async def _prompt_meal_input(target_message: types.Message, state: FSMContext) -> None:
    await state.set_state(MealAddState.waiting_input)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="kbju:cancel")]]
    )
    await target_message.answer(
        "🍽 <b>Запись еды в КБЖУ</b>\n\n"
        "Пришли <b>фото тарелки</b> или напиши <b>текстом</b>, что съел(а), например:\n"
        "• <code>Овсянка на овсяном молоке 250 г и банан</code>\n"
        "• <code>Тофу 150 г и гречка 150 г</code>\n"
        "• <code>Протеиновый коктейль 320 ккал б28 ж4 у38</code>",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.message(Command("eat"))
async def cmd_eat(message: types.Message, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    raw = (message.text or "").strip()
    parts = raw.split(maxsplit=1)
    meal_text = parts[1].strip() if len(parts) > 1 else ""
    if not meal_text:
        await _prompt_meal_input(message, state)
        return
    await state.set_state(MealAddState.waiting_input)
    parsed = await fitness_nutrition.parse_meal_input(
        raw_text=meal_text,
        db=db,
        user_id=int(user["id"]),
        allow_clarification=False,
    )
    if isinstance(parsed, dict) and not parsed.get("raw_input"):
        parsed["raw_input"] = meal_text
    await _show_meal_preview(message, state, parsed)


@router.callback_query(lambda c: c.data == "kbju:add")
async def kbju_add_start(callback: types.CallbackQuery, state: FSMContext) -> None:
    await _prompt_meal_input(callback.message, state)
    await callback.answer()


@router.callback_query(lambda c: c.data == "kbju:cancel" or (bool(c.data) and c.data.startswith("kbju:cancel:")))
async def kbju_add_cancel(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    raw_cb = str(callback.data or "")
    pid = raw_cb.split(":", 2)[2] if raw_cb.startswith("kbju:cancel:") else ""
    tg_id = int(getattr(getattr(callback, "from_user", None), "id", 0) or 0)
    data = await state.get_data()
    previews = dict(data.get("meal_previews") or {})
    if pid:
        previews.pop(pid, None)
        _pop_meal_preview(tg_id, pid)
        if previews:
            latest = list(previews.values())[-1]
            await state.update_data(meal_previews=previews, meal_preview=latest)
        else:
            await state.clear()
    else:
        for k in list(previews.keys()):
            _pop_meal_preview(tg_id, k)
        await state.clear()

    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if pid and previews:
        await safe_edit(callback.message, "Ок, это фото убрала 👌", reply_markup=None)
    else:
        text, kb = await render_kbju_card(db, user)
        await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await callback.answer("Отменено")


async def _show_meal_preview(message: types.Message, state: FSMContext, parsed: Dict[str, Any]) -> None:
    cancel_kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="kbju:cancel")]]
    )
    if not parsed.get("ok"):
        err = parsed.get("error") or ""
        msg = (
            "ИИ-распознавание фото сейчас недоступно — напиши блюдо текстом."
            if err in {"llm_not_configured", "vision_parse_failed"}
            else "Не смогла разобрать блюдо. Напиши чуть конкретнее (например: <code>Гречка 150 г и тофу 100 г</code>)."
        )
        await message.answer(msg, reply_markup=cancel_kb, parse_mode="HTML")
        return

    pid = secrets.token_hex(4)
    tg_id = int(
        getattr(getattr(message, "from_user", None), "id", None)
        or getattr(getattr(message, "chat", None), "id", 0)
        or 0
    )
    data = await state.get_data()
    previews = dict(data.get("meal_previews") or {})
    previews[pid] = dict(parsed)
    while len(previews) > 10:
        oldest_key = next(iter(previews))
        previews.pop(oldest_key, None)
        _pop_meal_preview(tg_id, oldest_key)
    if tg_id:
        _store_meal_preview(tg_id, pid, parsed)

    await state.set_state(MealAddState.confirm)
    await state.update_data(meal_previews=previews, meal_preview=parsed, last_preview_id=pid)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Записать в КБЖУ", callback_data=f"kbju:confirm:{pid}")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data=f"kbju:cancel:{pid}")],
        ]
    )
    label_note = "\n🏷 <i>Этикетку запомнила на будущее.</i>" if parsed.get("is_nutrition_label") else ""
    src_note = ""
    if parsed.get("lookup_source") == "openfoodfacts":
        src_note = " · Open Food Facts"
    elif parsed.get("lookup_source") == "web_search":
        src_note = " · из меню в сети"
    elif parsed.get("lookup_source") == "my_label":
        src_note = " · твоя этикетка"
    await message.answer(
        f"🍽 <b>Похоже на:</b> {_h(parsed['title'])}{src_note}\n"
        f"🔥 <b>{int(round(parsed['kcal']))} ккал</b> · "
        f"Б <b>{parsed['protein_g']:g} г</b> / Ж <b>{parsed['fat_g']:g} г</b> / У <b>{parsed['carbs_g']:g} г</b>"
        f"{label_note}\n\nЗаписываем?",
        reply_markup=kb,
        parse_mode="HTML",
    )


async def _download_photo_bytes(bot, message: types.Message) -> bytes:
    photo = message.photo[-1]
    buf = io.BytesIO()
    dl = await bot.download(photo, destination=buf)
    img_bytes = buf.getvalue()
    if not img_bytes and dl is not None:
        if hasattr(dl, "getvalue"):
            img_bytes = dl.getvalue()
        elif isinstance(dl, (bytes, bytearray)):
            img_bytes = bytes(dl)
    return img_bytes


@router.message(MealAddState.waiting_input, F.photo)
async def kbju_add_photo(message: types.Message, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    img_bytes = await _download_photo_bytes(message.bot, message)
    parsed = await fitness_nutrition.parse_meal_input(
        raw_text=message.caption or "",
        image_bytes=img_bytes,
        image_mime="image/jpeg",
        db=db,
        user_id=int(user["id"]),
        allow_clarification=False,
    )
    if isinstance(parsed, dict) and (message.caption or "") and not parsed.get("raw_input"):
        parsed["raw_input"] = message.caption or ""
    await _show_meal_preview(message, state, parsed)


@router.message(MealAddState.waiting_input, lambda m: bool(m.text and not m.text.startswith("/")))
async def kbju_add_text(message: types.Message, state: FSMContext, db) -> None:
    raw = (message.text or "").strip()
    if raw.lower() in {"отмена", "назад"}:
        await state.clear()
        await message.answer("Отменила.", reply_markup=main_menu_keyboard())
        return
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    parsed = await fitness_nutrition.parse_meal_input(
        raw_text=raw,
        db=db,
        user_id=int(user["id"]),
        allow_clarification=False,
    )
    if isinstance(parsed, dict) and not parsed.get("raw_input"):
        parsed["raw_input"] = raw
    await _show_meal_preview(message, state, parsed)


@router.callback_query(lambda c: c.data == "kbju:confirm" or (bool(c.data) and c.data.startswith("kbju:confirm:")))
async def kbju_confirm_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    raw_cb = str(callback.data or "")
    pid = raw_cb.split(":", 2)[2] if raw_cb.startswith("kbju:confirm:") else ""
    tg_id = int(getattr(getattr(callback, "from_user", None), "id", 0) or 0)
    data = await state.get_data()
    previews = dict(data.get("meal_previews") or {})
    if pid:
        preview = previews.get(pid) or _get_meal_preview(tg_id, pid) or {}
    else:
        preview = data.get("meal_preview") or {}
    if not preview or not preview.get("ok"):
        if not previews:
            await state.clear()
        await callback.answer("Запись устарела, введи заново.", show_alert=True)
        return

    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    now_utc = utc_now()
    local_date = local_date_str(now_utc, user.get("timezone") or "UTC")
    await repo.add_meal_log(
        db,
        int(user["id"]),
        local_date,
        str(preview.get("title") or "Приём пищи"),
        meal_slot=str(preview.get("meal_slot") or "snack"),
        kcal=float(preview.get("kcal") or 0),
        protein_g=float(preview.get("protein_g") or 0),
        fat_g=float(preview.get("fat_g") or 0),
        carbs_g=float(preview.get("carbs_g") or 0),
        source="vision" if preview.get("used_llm") else "manual",
    )
    active_pending = await repo.get_active_pending_meal(db, int(user["id"]), now_utc=now_utc)
    if active_pending:
        await repo.resolve_pending_meal(db, int(active_pending["id"]), status="cancelled")
    await pulse_service.close_open_food_pulse_slot(
        db, user, str(preview.get("meal_slot") or ""), now_utc=now_utc
    )
    if pid:
        previews.pop(pid, None)
        _pop_meal_preview(tg_id, pid)
    else:
        last_pid = str(data.get("last_preview_id") or "")
        if last_pid:
            previews.pop(last_pid, None)
            _pop_meal_preview(tg_id, last_pid)
    if previews:
        await state.update_data(meal_previews=previews, meal_preview=list(previews.values())[-1])
    else:
        await state.clear()
    text, kb = await render_kbju_card(db, user, now_utc=now_utc)
    meal_desc = f"{preview.get('raw_input') or ''} {preview.get('title') or ''}".strip()
    deduct_rows = await _pantry_deduct_rows_for_meal(db, user, meal_desc)
    if deduct_rows and kb is not None:
        kb = InlineKeyboardMarkup(inline_keyboard=deduct_rows + list(kb.inline_keyboard))
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await callback.answer("Записала в КБЖУ ✅")


@router.message(MealAddState.confirm, lambda m: bool(m.text and not m.text.startswith("/")))
async def kbju_confirm_text(message: types.Message, state: FSMContext, db) -> None:
    raw = (message.text or "").strip()
    low = re.sub(r"[?!.,;:\"'«»()]+", " ", raw.lower()).strip()
    if low in {"нет", "отмена", "отменить", "не надо", "не записывай"}:
        await state.clear()
        await message.answer("Ок, не записываю.")
        return

    if low in {"да", "ок", "ok", "записывай", "запиши", "подтвердить", "сохранить", "+"} or (
        not re.search(r"\d", raw)
        and (fitness_nutrition.is_habitual_meal_reply(raw) or fitness_nutrition.is_lazy_accept_reply(raw))
    ):
        data = await state.get_data()
        preview = data.get("meal_preview") or {}
        if not preview or not preview.get("ok"):
            await state.clear()
            await message.answer("Запись устарела, введи заново.")
            return
        user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
        now_utc = utc_now()
        local_date = local_date_str(now_utc, user.get("timezone") or "UTC")
        await repo.add_meal_log(
            db,
            int(user["id"]),
            local_date,
            str(preview.get("title") or "Приём пищи"),
            meal_slot=str(preview.get("meal_slot") or "snack"),
            kcal=float(preview.get("kcal") or 0),
            protein_g=float(preview.get("protein_g") or 0),
            fat_g=float(preview.get("fat_g") or 0),
            carbs_g=float(preview.get("carbs_g") or 0),
            source="vision" if preview.get("used_llm") else "manual",
        )
        active_pending = await repo.get_active_pending_meal(db, int(user["id"]), now_utc=now_utc)
        if active_pending:
            await repo.resolve_pending_meal(db, int(active_pending["id"]), status="cancelled")
        await pulse_service.close_open_food_pulse_slot(
            db, user, str(preview.get("meal_slot") or ""), now_utc=now_utc
        )
        await state.clear()
        meal_desc = f"{preview.get('raw_input') or ''} {preview.get('title') or ''}".strip()
        deduct_rows = await _pantry_deduct_rows_for_meal(db, user, meal_desc)
        kb = InlineKeyboardMarkup(
            inline_keyboard=deduct_rows + [[InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today")]]
        )
        await message.answer(
            f"✅ Записала в КБЖУ: <b>{_h(preview.get('title') or 'Приём пищи')}</b> "
            f"(🔥 {int(round(float(preview.get('kcal') or 0)))} ккал)",
            reply_markup=kb,
            parse_mode="HTML",
        )
        return

    await state.clear()
    from handlers.inbox import handle_free_text_inbox

    await handle_free_text_inbox(message, db)


@router.message(MealAddState.confirm, F.photo)
async def kbju_confirm_photo(message: types.Message, state: FSMContext, db) -> None:
    from handlers.inbox import handle_unsolicited_photo

    await handle_unsolicited_photo(message, state, db)


@router.callback_query(lambda c: c.data and c.data.startswith("kbju:log_recipe:"))
async def kbju_log_recipe_cb(callback: types.CallbackQuery, db) -> None:
    parts = (callback.data or "").split(":")
    rid = parts[2] if len(parts) > 2 else ""
    try:
        servings = max(0.5, min(6.0, float(parts[3]))) if len(parts) > 3 else 1.0
    except ValueError:
        servings = 1.0

    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    recipe = await kitchen_ai.get_recipe_for_user(db, int(user["id"]), rid)
    if not recipe:
        await callback.answer("Рецепт не найден.", show_alert=True)
        return

    per_serving = fitness_nutrition.estimate_recipe_nutrition(recipe)
    now_utc = utc_now()
    local_date = local_date_str(now_utc, user.get("timezone") or "UTC")
    kcal = round(float(per_serving["kcal"]) * servings)
    protein_g = round(float(per_serving["protein_g"]) * servings, 1)
    fat_g = round(float(per_serving["fat_g"]) * servings, 1)
    carbs_g = round(float(per_serving["carbs_g"]) * servings, 1)

    # Защита от двойного нажатия в течение 15 секунд
    recent_logs = await repo.list_meal_logs(db, int(user["id"]), local_date)
    rid_str = str(recipe.get("id") or "")
    for prev in recent_logs[:3]:
        if (
            str(prev.get("recipe_id") or "") == rid_str
            and abs(float(prev.get("servings") or 0) - float(servings)) < 1e-6
            and str(prev.get("created_at") or "")
        ):
            try:
                created_dt = datetime.datetime.fromisoformat(str(prev["created_at"]).replace("Z", ""))
                if abs((now_utc - created_dt).total_seconds()) <= 15:
                    await callback.answer("Уже записала это блюдо 👌")
                    return
            except Exception:
                pass

    await repo.add_meal_log(
        db,
        int(user["id"]),
        local_date,
        str(recipe.get("title") or "Блюдо"),
        recipe_id=rid_str,
        servings=servings,
        kcal=kcal,
        protein_g=protein_g,
        fat_g=fat_g,
        carbs_g=carbs_g,
        source="recipe",
    )
    pulse_res = await pulse_service.close_open_food_pulse_slot(db, user, "", now_utc=now_utc)
    pulse_line = ""
    if pulse_res and pulse_res.get("slot"):
        slot_ru = {"breakfast": "Завтрак", "lunch": "Обед", "dinner": "Ужин"}.get(str(pulse_res["slot"]), "Еда")
        pulse_line = f"\n💓 Чек-ин Пульса «{slot_ru}» закрыт автоматически."

    advice = await fitness_nutrition.get_daily_nutrition_advice(db, user, now_utc=now_utc)
    rem = advice["remaining"]
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔥 Мой КБЖУ сегодня", callback_data="kbju:today"),
                InlineKeyboardButton(text="⬅️ Кухня", callback_data="kitchen:main"),
            ]
        ]
    )
    await callback.message.answer(
        f"✅ Записала <b>{_h(recipe.get('title'))}</b> ({servings:g} порц.): "
        f"<b>{kcal} ккал</b> (Б {protein_g:g}г / Ж {fat_g:g}г / У {carbs_g:g}г)."
        f"{pulse_line}\n"
        f"Остаток на сегодня: <b>{rem['kcal']} ккал</b> · Белок +{rem['protein_g']} г.",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer("Съедено и учтено! 🍽")


@router.callback_query(lambda c: c.data and c.data.startswith("kbju:del:"))
async def kbju_delete_cb(callback: types.CallbackQuery, db) -> None:
    parts = (callback.data or "").split(":")
    try:
        log_id = int(parts[2])
    except (IndexError, ValueError):
        await callback.answer()
        return
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    deleted = await repo.delete_meal_log(db, int(user["id"]), log_id)
    text, kb = await render_kbju_card(db, user)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await callback.answer("Удалила запись" if deleted else "Запись не найдена")


@router.callback_query(lambda c: c.data and c.data.startswith("kbju:pcommit:"))
async def kbju_pending_commit_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    parts = (callback.data or "").split(":")
    try:
        pid = int(parts[2])
        mult = max(0.25, min(4.0, float(parts[3]))) if len(parts) > 3 else 1.0
    except (IndexError, ValueError):
        await callback.answer("Запись не найдена.", show_alert=True)
        return
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    uid = int(user["id"])
    pending = await repo.get_pending_meal_by_id(db, uid, pid)
    if not pending or pending.get("status") not in {"pending", "check"}:
        await callback.answer("Этот приём пищи уже обработан.", show_alert=True)
        return

    res = await inbox_service.commit_pending_meal(db, user, pending, mult=mult, status="committed")
    rem_line = ""
    if not res["advice"]["targets"].get("mindful_mode"):
        rem = res["advice"]["remaining"]
        rem_line = f"\nОстаток на сегодня: <b>{rem['kcal']} ккал</b> · белок +{rem['protein_g']} г"
    meal_desc = f"{pending.get('raw_text') or ''} {res.get('title') or ''}".strip()
    deduct_rows = await _pantry_deduct_rows_for_meal(db, user, meal_desc)
    kb = InlineKeyboardMarkup(
        inline_keyboard=deduct_rows
        + [
            [
                InlineKeyboardButton(text="✏️ Уточнить", callback_data=f"kbju:refine:{res['meal_id']}"),
                InlineKeyboardButton(text="🗑 Удалить", callback_data=f"kbju:del:{res['meal_id']}"),
            ],
            [
                InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today"),
            ],
        ]
    )
    await safe_edit(
        callback.message,
        f"✅ Записала в КБЖУ: <b>{_h(res['title'])}</b>\n"
        f"🔥 <b>{res['kcal']} ккал</b> (Б {res['protein_g']:g}/Ж {res['fat_g']:g}/У {res['carbs_g']:g}){rem_line}",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer("Записала ✅")


@router.callback_query(lambda c: c.data and c.data.startswith("kbju:pantry_deduct:"))
async def kbju_pantry_deduct_cb(callback: types.CallbackQuery, db) -> None:
    parts = (callback.data or "").split(":")
    try:
        pantry_id = int(parts[2])
        qty = float(parts[3]) if len(parts) > 3 else None
    except (IndexError, ValueError):
        await callback.answer("Некорректные данные.", show_alert=True)
        return
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    res = await kitchen_ai.deduct_pantry_entry(db, int(user["id"]), pantry_id, qty)

    # Remove the clicked deduct row so it cannot be double-tapped
    markup = getattr(callback.message, "reply_markup", None)
    rows = getattr(markup, "inline_keyboard", None) or []
    prefix = f"kbju:pantry_deduct:{pantry_id}:"
    filtered = [
        row
        for row in rows
        if not any(str(getattr(btn, "callback_data", "") or "").startswith(prefix) for btn in row)
    ]
    if len(filtered) != len(rows):
        try:
            await callback.message.edit_reply_markup(
                reply_markup=InlineKeyboardMarkup(inline_keyboard=filtered) if filtered else None
            )
        except Exception:
            pass

    if not res.get("ok"):
        await callback.answer("Уже списано или нет в холодильнике.")
        return
    name = str(res["name"])
    unit = str(res["unit"])
    if res.get("deleted"):
        await callback.answer(f"❄️ Списала: {name} (закончилось в холодильнике)")
    else:
        ded_txt = format_quantity(res["deducted"], unit)
        rem_txt = format_quantity(res["remaining"], unit)
        await callback.answer(f"❄️ Списала: {name} (−{ded_txt}, осталось {rem_txt})")


@router.callback_query(lambda c: c.data and c.data.startswith("kbju:pdrop:"))
async def kbju_pending_drop_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    parts = (callback.data or "").split(":")
    try:
        pid = int(parts[2])
    except (IndexError, ValueError):
        await callback.answer()
        return
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    pending = await repo.get_pending_meal_by_id(db, int(user["id"]), pid)
    if pending and pending.get("status") in {"pending", "check"}:
        await repo.resolve_pending_meal(db, pid, status="cancelled")
    await safe_edit(callback.message, "Окей, не записываю 👌", reply_markup=None)
    await callback.answer("Убрала")


@router.callback_query(lambda c: c.data and c.data.startswith("kbju:refine:"))
async def kbju_refine_start(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    parts = (callback.data or "").split(":")
    try:
        meal_id = int(parts[2])
    except (IndexError, ValueError):
        await callback.answer("Запись не найдена.", show_alert=True)
        return
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    meal = await repo.get_meal_log(db, int(user["id"]), meal_id)
    if not meal:
        await callback.answer("Эта запись уже удалена.", show_alert=True)
        return
    await state.set_state(MealRefineState.waiting_input)
    await state.update_data(refine_meal_id=meal_id, refine_orig_title=str(meal.get("title") or ""))
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="kbju:today")]]
    )
    await callback.message.answer(
        f"✏️ Уточняем <b>{_h(meal['title'])}</b> ({int(round(float(meal.get('kcal') or 0)))} ккал).\n\n"
        "Отправь <b>фото этикетки</b>, <b>голосовое</b> или <b>текст</b> — например:\n"
        "• <code>150 г</code>\n"
        "• <code>на 100 г 240 ккал б12 ж8 у30, съел 120 г</code>",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


async def _apply_meal_refinement(
    message: types.Message,
    state: FSMContext,
    db,
    user: Dict[str, Any],
    *,
    raw_text: str = "",
    image_bytes: Optional[bytes] = None,
) -> None:
    data = await state.get_data()
    meal_id = int(data.get("refine_meal_id") or 0)
    orig_title = str(data.get("refine_orig_title") or "").strip()
    if not meal_id:
        await state.clear()
        await message.answer("Запись не найдена, открой /kbju.")
        return
    if (
        not image_bytes
        and raw_text
        and not re.search(r"\d", raw_text)
        and (fitness_nutrition.is_habitual_meal_reply(raw_text) or fitness_nutrition.is_lazy_accept_reply(raw_text))
    ):
        await state.clear()
        text, kb = await render_kbju_card(db, user)
        await message.answer(
            f"👌 Оставила привычную порцию <b>{_h(orig_title or 'Приём пищи')}</b> без изменений.\n\n{text}",
            reply_markup=kb,
            parse_mode="HTML",
        )
        return
    combined = f"{orig_title} {raw_text}".strip() if (orig_title and raw_text) else (raw_text or orig_title)
    if len(raw_text.split()) >= 4 and not re.search(r"(?iu)^(?:на\s*100|\d)", raw_text.strip()):
        combined = raw_text.strip()
    parsed = await fitness_nutrition.parse_meal_input(
        raw_text=combined,
        image_bytes=image_bytes,
        image_mime="image/jpeg",
        db=db,
        user_id=int(user["id"]),
        allow_clarification=False,
    )
    if not parsed.get("ok"):
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="kbju:today")]]
        )
        await message.answer("Не удалось пересчитать — напиши точнее вес или ккал.", reply_markup=kb)
        return
    await repo.update_meal_log(
        db,
        int(user["id"]),
        meal_id,
        title=str(parsed.get("title") or orig_title),
        kcal=float(parsed.get("kcal") or 0),
        protein_g=float(parsed.get("protein_g") or 0),
        fat_g=float(parsed.get("fat_g") or 0),
        carbs_g=float(parsed.get("carbs_g") or 0),
        source="label" if parsed.get("is_nutrition_label") else "refined",
    )
    await state.clear()
    text, kb = await render_kbju_card(db, user)
    await message.answer(
        f"✅ Пересчитала <b>{_h(parsed['title'])}</b> → <b>{int(round(parsed['kcal']))} ккал</b>.\n\n{text}",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.message(MealRefineState.waiting_input, F.photo)
async def kbju_refine_photo(message: types.Message, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    img_bytes = await _download_photo_bytes(message.bot, message)
    await _apply_meal_refinement(
        message, state, db, user, raw_text=(message.caption or "").strip(), image_bytes=img_bytes
    )


@router.message(MealRefineState.waiting_input, F.voice)
async def kbju_refine_voice(message: types.Message, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    audio_bytes, _ = await stt.download_telegram_voice(message.bot, message.voice)
    if not audio_bytes:
        await message.answer("Не удалось скачать голосовое — напиши уточнение текстом.")
        return
    mime = getattr(message.voice, "mime_type", None) or "audio/ogg"
    fname = "voice.mp4" if "mp4" in mime else "voice.ogg"
    stt_res = await stt.transcribe_voice(audio_bytes, filename=fname, mime_type=mime)
    if not stt_res.ok or not stt_res.text.strip():
        await message.answer("Не смогла расшифровать голос — напиши уточнение текстом.")
        return
    await _apply_meal_refinement(message, state, db, user, raw_text=stt_res.text.strip())


@router.message(MealRefineState.waiting_input, lambda m: bool(m.text and not m.text.startswith("/")))
async def kbju_refine_text(message: types.Message, state: FSMContext, db) -> None:
    raw = (message.text or "").strip()
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    if raw.lower() in {"отмена", "назад"}:
        await state.clear()
        text, kb = await render_kbju_card(db, user)
        await message.answer(text, reply_markup=kb, parse_mode="HTML")
        return
    await _apply_meal_refinement(message, state, db, user, raw_text=raw)


# --- ЛИЧНЫЕ ЭТИКЕТКИ (user_food_products) ---


def _labels_student_blocked_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⚙ Настройки", callback_data="settings:main")]]
    )


async def render_labels_list(
    db,
    user: Dict[str, Any],
    *,
    page: int = 0,
    page_size: int = 6,
) -> Tuple[str, InlineKeyboardMarkup]:
    items = await repo.list_user_food_products(db, int(user["id"]), limit=100, offset=0)
    if not items:
        text = (
            "🏷 <b>Мои сохранённые этикетки</b>\n\n"
            "Пока пусто. Сюда автоматически попадают продукты с фото упаковок и из записей формата "
            "<code>на 100 г 240 ккал б12 ж8 у30</code>, чтобы потом считать их без повторного поиска.\n\n"
            "Можно добавить продукт вручную прямо сейчас:"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="➕ Добавить этикетку", callback_data="kbju:label_add")],
            [InlineKeyboardButton(text="⬅️ Мой КБЖУ", callback_data="kbju:today")],
        ])
        return text, kb

    max_page = max(0, (len(items) - 1) // page_size)
    eff_page = max(0, min(int(page or 0), max_page))
    start = eff_page * page_size
    chunk = items[start : start + page_size]

    lines = [
        f"🏷 <b>Мои сохранённые этикетки</b> ({len(items)})",
        f"Страница {eff_page + 1}/{max_page + 1}\n",
    ]
    rows: List[List[InlineKeyboardButton]] = []
    for idx, p in enumerate(chunk, start + 1):
        p100 = p.get("per_100g") or {}
        kcal = int(round(float(p100.get("kcal") or 0)))
        brand_sfx = f" ({_h(p['brand'])})" if p.get("brand") else ""
        serv_g = float(p.get("default_serving_g") or 100.0)
        lines.append(
            f"{idx}. <b>{_h(p['title'])}</b>{brand_sfx} — {kcal} ккал/100 г "
            f"(Б{float(p100.get('protein_g') or 0):g}/Ж{float(p100.get('fat_g') or 0):g}/У{float(p100.get('carbs_g') or 0):g}, порция {serv_g:g} г)"
        )
        btn_title = str(p["title"])[:26]
        rows.append([
            InlineKeyboardButton(
                text=f"🏷 {btn_title} · {kcal} ккал",
                callback_data=f"kbju:label_view:{p['id']}:{eff_page}",
            )
        ])

    if max_page > 0:
        nav: List[InlineKeyboardButton] = []
        if eff_page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"kbju:labels:{eff_page - 1}"))
        nav.append(InlineKeyboardButton(text=f"📄 {eff_page + 1}/{max_page + 1}", callback_data=f"kbju:labels:{eff_page}"))
        if eff_page < max_page:
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"kbju:labels:{eff_page + 1}"))
        rows.append(nav)

    rows.append([InlineKeyboardButton(text="➕ Добавить этикетку", callback_data="kbju:label_add")])
    rows.append([InlineKeyboardButton(text="⬅️ Мой КБЖУ", callback_data="kbju:today")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def render_label_card(product: Dict[str, Any], *, page: int = 0) -> Tuple[str, InlineKeyboardMarkup]:
    pid = int(product["id"])
    p100 = product.get("per_100g") or {}
    k100 = float(p100.get("kcal") or 0.0)
    p_g = float(p100.get("protein_g") or 0.0)
    f_g = float(p100.get("fat_g") or 0.0)
    c_g = float(p100.get("carbs_g") or 0.0)
    serv_g = float(product.get("default_serving_g") or 100.0)
    factor = serv_g / 100.0
    serv_k = int(round(k100 * factor))
    serv_p = round(p_g * factor, 1)
    serv_f = round(f_g * factor, 1)
    serv_c = round(c_g * factor, 1)

    brand_line = f"Бренд: {_h(product['brand'])}\n" if product.get("brand") else ""
    text = (
        f"🏷 <b>{_h(product['title'])}</b>\n"
        f"{brand_line}"
        f"• На 100 г: <b>{k100:g} ккал</b> (Б {p_g:g}г / Ж {f_g:g}г / У {c_g:g}г)\n"
        f"• Порция по умолчанию: <b>{serv_g:g} г</b> → ~<b>{serv_k} ккал</b> "
        f"(Б {serv_p:g}г / Ж {serv_f:g}г / У {serv_c:g}г)"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🍽 Записать порцию ({serv_g:g} г)", callback_data=f"kbju:label_log:{pid}:{page}")],
        [
            InlineKeyboardButton(text="✏️ Изменить", callback_data=f"kbju:label_edit:{pid}:{page}"),
            InlineKeyboardButton(text="🗑 Удалить", callback_data=f"kbju:label_del_ask:{pid}:{page}"),
        ],
        [InlineKeyboardButton(text="⬅️ К этикеткам", callback_data=f"kbju:labels:{page}")],
    ])
    return text, kb


@router.callback_query(lambda c: c.data and c.data.startswith("kbju:labels:"))
async def kbju_labels_list_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    parts = (callback.data or "").split(":")
    try:
        page = int(parts[2]) if len(parts) > 2 else 0
    except ValueError:
        page = 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.message.answer(
            "Этот раздел скрыт в режиме «Ученик».",
            reply_markup=_labels_student_blocked_markup(),
        )
        await callback.answer()
        return
    text, kb = await render_labels_list(db, user, page=page)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("kbju:label_view:"))
async def kbju_label_view_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    parts = (callback.data or "").split(":")
    try:
        pid = int(parts[2])
        page = int(parts[3]) if len(parts) > 3 else 0
    except (IndexError, ValueError):
        await callback.answer("Этикетка не найдена.", show_alert=True)
        return
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.answer("Этот раздел скрыт в режиме «Ученик».", show_alert=True)
        return
    product = await repo.get_user_food_product_by_id(db, int(user["id"]), pid)
    if not product:
        await callback.answer("Этикетка не найдена.", show_alert=True)
        text, kb = await render_labels_list(db, user, page=page)
        await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
        return
    text, kb = render_label_card(product, page=page)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("kbju:label_log:"))
async def kbju_label_log_cb(callback: types.CallbackQuery, db) -> None:
    parts = (callback.data or "").split(":")
    try:
        pid = int(parts[2])
        page = int(parts[3]) if len(parts) > 3 else 0
    except (IndexError, ValueError):
        await callback.answer("Этикетка не найдена.", show_alert=True)
        return
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.answer("Этот раздел скрыт в режиме «Ученик».", show_alert=True)
        return
    product = await repo.get_user_food_product_by_id(db, int(user["id"]), pid)
    if not product:
        await callback.answer("Этикетка не найдена.", show_alert=True)
        return

    now_utc = utc_now()
    local_date = local_date_str(now_utc, user.get("timezone") or "UTC")
    p100 = product.get("per_100g") or {}
    serv_g = float(product.get("default_serving_g") or 100.0)
    factor = serv_g / 100.0
    kcal = int(round(float(p100.get("kcal") or 0.0) * factor))
    p_g = round(float(p100.get("protein_g") or 0.0) * factor, 1)
    f_g = round(float(p100.get("fat_g") or 0.0) * factor, 1)
    c_g = round(float(p100.get("carbs_g") or 0.0) * factor, 1)

    title_logged = f"{product['title']} ({serv_g:g} г)"
    await repo.add_meal_log(
        db,
        int(user["id"]),
        local_date,
        title_logged,
        meal_slot="snack",
        kcal=float(kcal),
        protein_g=p_g,
        fat_g=f_g,
        carbs_g=c_g,
        source="my_label",
    )
    await pulse_service.close_open_food_pulse_slot(db, user, "snack", now_utc=now_utc)
    deduct_rows = await _pantry_deduct_rows_for_meal(db, user, f"{product['title']} {serv_g:g} г")
    nav_rows = [
        [
            InlineKeyboardButton(text="🏷 К этикеткам", callback_data=f"kbju:labels:{page}"),
            InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today"),
        ]
    ]
    await safe_edit(
        callback.message,
        f"✅ Записала в КБЖУ: <b>{_h(title_logged)}</b> — <b>{kcal} ккал</b> "
        f"(Б {p_g:g}г / Ж {f_g:g}г / У {c_g:g}г).",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=deduct_rows + nav_rows),
        parse_mode="HTML",
    )
    await callback.answer("Записано в КБЖУ ✅")


@router.callback_query(lambda c: c.data == "kbju:label_add")
async def kbju_label_add_start_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.answer("Этот раздел скрыт в режиме «Ученик».", show_alert=True)
        return
    await state.set_state(LabelEditState.add_input)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отмена", callback_data="kbju:labels:0")]
    ])
    await callback.message.answer(
        "➕ <b>Новая личная этикетка</b>\n\n"
        "Пришли <b>фото таблицы КБЖУ</b> с упаковки или напиши <b>одной строкой</b>, например:\n"
        "• <code>Батончик Bombbar, на 100 г 320 ккал б33 ж12 у8, порция 60 г</code>\n"
        "• <code>Тофу ВкусВилл | 125 ккал б13 ж7 у2 | 150 г</code>",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


async def _save_and_reply_user_label(
    message: types.Message,
    state: FSMContext,
    db,
    user: dict,
    *,
    name_key: str,
    title: str,
    brand: str,
    per_100g: dict,
    default_serving_g: float,
    source: str,
) -> None:
    """Сохранить или обновить пользовательскую этикетку и показать карточку."""
    existing_items = await repo.list_user_food_products(db, int(user["id"]), limit=100)
    was_existing = any(it.get("name_key") == name_key for it in existing_items)
    await repo.upsert_user_food_product(
        db,
        int(user["id"]),
        name_key,
        title,
        brand=brand,
        per_100g=per_100g,
        default_serving_g=default_serving_g,
        source=source,
    )
    items = await repo.list_user_food_products(db, int(user["id"]), limit=100)
    saved = next((it for it in items if it.get("name_key") == name_key), items[0] if items else None)
    await state.clear()
    prefix = "🔄 Обновила существующую этикетку" if was_existing else "✅ Этикетка сохранена"
    if not saved:
        text, kb = await render_labels_list(db, user, page=0)
        await message.answer(f"{prefix}.\n\n{text}", reply_markup=kb, parse_mode="HTML")
        return
    card_text, card_kb = render_label_card(saved, page=0)
    await message.answer(f"{prefix}!\n\n{card_text}", reply_markup=card_kb, parse_mode="HTML")


@router.message(LabelEditState.add_input, F.photo)
async def kbju_label_add_photo(message: types.Message, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    if is_student_mode(user):
        await state.clear()
        await message.answer("Этот раздел скрыт в режиме «Ученик».", reply_markup=_labels_student_blocked_markup())
        return
    img_bytes = await _download_photo_bytes(message.bot, message)
    parsed = await fitness_nutrition.parse_meal_input(
        raw_text=(message.caption or "").strip(),
        image_bytes=img_bytes,
        image_mime="image/jpeg",
        db=db,
        user_id=int(user["id"]),
        allow_clarification=False,
    )
    per_100g = parsed.get("per_100g") if isinstance(parsed, dict) else None
    cancel_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отмена", callback_data="kbju:labels:0")]
    ])
    if not parsed.get("ok") or not isinstance(per_100g, dict) or float(per_100g.get("kcal") or 0) <= 0:
        await message.answer(
            "Не смогла достать таблицу КБЖУ на 100 г с этого фото — пришли более чёткое фото "
            "или напиши строкой: <code>Название, на 100 г 240 ккал б12 ж8 у30</code>.",
            reply_markup=cancel_kb,
            parse_mode="HTML",
        )
        return
    title = str(parsed.get("title") or "").strip()
    if not title or title.lower().startswith("продукт ("):
        title = (message.caption or "Продукт с этикетки").strip()[:65]
    nkey = nutrition_web.normalize_food_query(title) or title.casefold()
    await _save_and_reply_user_label(
        message,
        state,
        db,
        user,
        name_key=nkey,
        title=title,
        brand=str(parsed.get("brand") or ""),
        per_100g=per_100g,
        default_serving_g=float(parsed.get("serving_g") or 100.0),
        source="label",
    )


@router.message(LabelEditState.add_input, lambda m: bool(m.text and not m.text.startswith("/")))
async def kbju_label_add_text(message: types.Message, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    if is_student_mode(user):
        await state.clear()
        await message.answer("Этот раздел скрыт в режиме «Ученик».", reply_markup=_labels_student_blocked_markup())
        return
    raw = (message.text or "").strip()
    if raw.lower() in {"отмена", "назад"}:
        await state.clear()
        text, kb = await render_labels_list(db, user, page=0)
        await message.answer(text, reply_markup=kb, parse_mode="HTML")
        return
    parsed = fitness_nutrition.parse_manual_food_label(raw)
    if not parsed:
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="kbju:labels:0")]
        ])
        await message.answer(
            "Не смогла разобрать этикетку. Укажи название и КБЖУ на 100 г, например:\n"
            "<code>Батончик Bombbar, на 100 г 320 ккал б33 ж12 у8, порция 60 г</code>",
            reply_markup=kb,
            parse_mode="HTML",
        )
        return
    await _save_and_reply_user_label(
        message,
        state,
        db,
        user,
        name_key=parsed["name_key"],
        title=parsed["title"],
        brand=parsed.get("brand") or "",
        per_100g=parsed["per_100g"],
        default_serving_g=parsed["default_serving_g"],
        source="manual_label",
    )


@router.callback_query(lambda c: c.data and c.data.startswith("kbju:label_edit:"))
async def kbju_label_edit_menu_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    parts = (callback.data or "").split(":")
    try:
        pid = int(parts[2])
        page = int(parts[3]) if len(parts) > 3 else 0
    except (IndexError, ValueError):
        await callback.answer("Этикетка не найдена.", show_alert=True)
        return
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.answer("Этот раздел скрыт в режиме «Ученик».", show_alert=True)
        return
    product = await repo.get_user_food_product_by_id(db, int(user["id"]), pid)
    if not product:
        await callback.answer("Этикетка не найдена.", show_alert=True)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📝 Название", callback_data=f"kbju:label_ef:title:{pid}:{page}"),
            InlineKeyboardButton(text="🔢 КБЖУ на 100 г", callback_data=f"kbju:label_ef:macros:{pid}:{page}"),
        ],
        [
            InlineKeyboardButton(text="⚖️ Порция (г)", callback_data=f"kbju:label_ef:serving:{pid}:{page}"),
            InlineKeyboardButton(text="⬅️ Назад", callback_data=f"kbju:label_view:{pid}:{page}"),
        ],
    ])
    p100 = product.get("per_100g") or {}
    await safe_edit(
        callback.message,
        f"✏️ <b>Редактирование этикетки</b>\n<b>{_h(product['title'])}</b>\n"
        f"На 100 г: {float(p100.get('kcal') or 0):g} ккал · порция {float(product.get('default_serving_g') or 100):g} г\n\n"
        "Что изменить?",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


_LABEL_EDIT_PROMPTS = {
    "title": (
        "📝 Пришли <b>новое название продукта</b> (можно указать бренд в скобках), например:\n"
        "<code>Батончик Protein (Bombbar)</code>"
    ),
    "macros": (
        "🔢 Пришли <b>новые КБЖУ на 100 г</b>, например:\n"
        "<code>320 ккал б33 ж12 у8</code> или <code>320 33 12 8</code>"
    ),
    "serving": (
        "⚖️ Пришли <b>размер порции по умолчанию в граммах</b> (5–2000), например:\n"
        "<code>60</code>"
    ),
}


@router.callback_query(lambda c: c.data and c.data.startswith("kbju:label_ef:"))
async def kbju_label_edit_field_start_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    parts = (callback.data or "").split(":")
    field = parts[2] if len(parts) > 2 else ""
    try:
        pid = int(parts[3])
        page = int(parts[4]) if len(parts) > 4 else 0
    except (IndexError, ValueError):
        await callback.answer("Этикетка не найдена.", show_alert=True)
        return
    if field not in _LABEL_EDIT_PROMPTS:
        await callback.answer("Неизвестное поле.", show_alert=True)
        return
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.answer("Этот раздел скрыт в режиме «Ученик».", show_alert=True)
        return
    product = await repo.get_user_food_product_by_id(db, int(user["id"]), pid)
    if not product:
        await callback.answer("Этикетка не найдена.", show_alert=True)
        return
    await state.set_state(LabelEditState.edit_field)
    await state.update_data(label_edit_id=pid, label_edit_field=field, label_edit_page=page)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отмена", callback_data=f"kbju:label_view:{pid}:{page}")]
    ])
    await callback.message.answer(
        f"✏️ <b>{_h(product['title'])}</b>\n\n{_LABEL_EDIT_PROMPTS[field]}",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(LabelEditState.edit_field, lambda m: bool(m.text and not m.text.startswith("/")))
async def kbju_label_edit_text(message: types.Message, state: FSMContext, db) -> None:
    data = await state.get_data()
    pid = int(data.get("label_edit_id") or 0)
    field = str(data.get("label_edit_field") or "")
    page = int(data.get("label_edit_page") or 0)
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    if is_student_mode(user):
        await state.clear()
        await message.answer("Этот раздел скрыт в режиме «Ученик».", reply_markup=_labels_student_blocked_markup())
        return

    raw = (message.text or "").strip()
    cancel_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отмена", callback_data=f"kbju:label_view:{pid}:{page}")]
    ])
    if raw.lower() in {"отмена", "назад"}:
        await state.clear()
        product = await repo.get_user_food_product_by_id(db, int(user["id"]), pid)
        if product:
            text, kb = render_label_card(product, page=page)
            await message.answer(text, reply_markup=kb, parse_mode="HTML")
        else:
            text, kb = await render_labels_list(db, user, page=page)
            await message.answer(text, reply_markup=kb, parse_mode="HTML")
        return

    product = await repo.get_user_food_product_by_id(db, int(user["id"]), pid)
    if not product:
        await state.clear()
        await message.answer("Этикетка не найдена.")
        return

    kwargs: Dict[str, Any] = {}
    if field == "title":
        title_work = re.sub(r"\s+", " ", raw).strip()
        m_brand = re.search(r"\(([^()]{2,40})\)", title_work)
        if m_brand:
            kwargs["brand"] = m_brand.group(1).strip()[:60]
            title_work = (title_work[: m_brand.start()] + " " + title_work[m_brand.end() :]).strip()
        title_work = re.sub(r"\s+", " ", title_work).strip(" ,;|—–-")
        if len(title_work) < 2 or len(title_work) > 80:
            await message.answer("Название должно быть от 2 до 80 символов.", reply_markup=cancel_kb)
            return
        kwargs["title"] = title_work
    elif field == "macros":
        macros = fitness_nutrition.parse_label_macros_text(raw)
        if not macros:
            await message.answer(
                "Не удалось распознать КБЖУ. Напиши в формате: <code>320 ккал б33 ж12 у8</code> или <code>320 33 12 8</code>",
                reply_markup=cancel_kb,
                parse_mode="HTML",
            )
            return
        kwargs["per_100g"] = macros
    elif field == "serving":
        m_num = re.search(r"(\d+(?:[.,]\d+)?)", raw)
        serv = float(m_num.group(1).replace(",", ".")) if m_num else 0.0
        if not (5.0 <= serv <= 2000.0):
            await message.answer("Укажи граммовку порции от 5 до 2000 г (например: 60).", reply_markup=cancel_kb)
            return
        kwargs["default_serving_g"] = serv
    else:
        await state.clear()
        await message.answer("Неизвестное поле редактирования.")
        return

    res = await repo.update_user_food_product(db, int(user["id"]), pid, **kwargs)
    if not res.get("ok"):
        err = res.get("error")
        if err == "duplicate_name":
            await message.answer(
                "У тебя уже есть этикетка с таким названием. Укажи другое имя или удали дубль.",
                reply_markup=cancel_kb,
            )
            return
        await state.clear()
        await message.answer("Не удалось обновить этикетку.")
        return

    await state.clear()
    card_text, card_kb = render_label_card(res["product"], page=page)
    await message.answer(f"✅ Этикетка обновлена!\n\n{card_text}", reply_markup=card_kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data and c.data.startswith("kbju:label_del_ask:"))
async def kbju_label_del_ask_cb(callback: types.CallbackQuery, db) -> None:
    parts = (callback.data or "").split(":")
    try:
        pid = int(parts[2])
        page = int(parts[3]) if len(parts) > 3 else 0
    except (IndexError, ValueError):
        await callback.answer("Этикетка не найдена.", show_alert=True)
        return
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.answer("Этот раздел скрыт в режиме «Ученик».", show_alert=True)
        return
    product = await repo.get_user_food_product_by_id(db, int(user["id"]), pid)
    if not product:
        await callback.answer("Этикетка уже удалена.", show_alert=True)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Да, удалить", callback_data=f"kbju:label_del_do:{pid}:{page}"),
            InlineKeyboardButton(text="❌ Отмена", callback_data=f"kbju:label_view:{pid}:{page}"),
        ]
    ])
    await safe_edit(
        callback.message,
        f"🗑 <b>Удалить этикетку «{_h(product['title'])}»?</b>\n"
        "Старые записи в дневнике КБЖУ останутся на месте, но этот шаблон больше не будет подставляться автоматически.",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("kbju:label_del_do:"))
async def kbju_label_del_do_cb(callback: types.CallbackQuery, db) -> None:
    parts = (callback.data or "").split(":")
    try:
        pid = int(parts[2])
        page = int(parts[3]) if len(parts) > 3 else 0
    except (IndexError, ValueError):
        await callback.answer("Этикетка не найдена.", show_alert=True)
        return
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.answer("Этот раздел скрыт в режиме «Ученик».", show_alert=True)
        return
    deleted = await repo.delete_user_food_product(db, int(user["id"]), pid)
    text, kb = await render_labels_list(db, user, page=page)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await callback.answer("Этикетка удалена 🗑" if deleted else "Уже удалена")
