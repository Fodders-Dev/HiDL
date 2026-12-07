"""Хендлеры «Умный гардероб» (Wave 2): CRUD по фото/тексту, образ дня с фото, примерочная, чемодан."""

from __future__ import annotations

import asyncio
from html import escape as _h
import io
import re
from typing import Any, Dict, List, Optional, Tuple

from aiogram import F, Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto

from db import repositories as repo
from services import wardrobe_service
from utils.sender import safe_edit
from utils.user import ensure_user

router = Router()


class WardrobeAddState(StatesGroup):
    waiting_input = State()


class WardrobeEditState(StatesGroup):
    waiting_input = State()


class WardrobeFittingState(StatesGroup):
    waiting_input = State()


class WardrobePackState(StatesGroup):
    waiting_input = State()


_WARDROBE_ALBUM_BUFFERS: Dict[str, Dict[str, Any]] = {}


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


async def _download_photo_bytes(bot, message: types.Message) -> Optional[bytes]:
    if not bot or not getattr(message, "photo", None):
        return None
    buf = io.BytesIO()
    try:
        await bot.download(message.photo[-1], destination=buf)
        return buf.getvalue()
    except Exception:
        return None


def _outfit_cb_token(item_ids: List[int]) -> str:
    return "-".join(str(int(i)) for i in item_ids[:6])


async def render_wardrobe_hub(db, user: Dict[str, Any]) -> Tuple[str, InlineKeyboardMarkup]:
    uid = int(user["id"])
    summary = await repo.count_wardrobe_summary(db, uid)
    weather = wardrobe_service.get_seasonal_weather_context(user)
    lines = [
        "👗 <b>Умный гардероб</b>",
        f"• Сейчас: {weather['label']}",
        f"• В шкафу: <b>{summary['total']}</b> вещ. (✅ чистое: {summary['clean']} · 🧺 в стирке: {summary['laundry']})",
    ]
    if summary["total"] == 0:
        lines.append("\nСфоткай пару вещей (или пришли альбомом с подписью «в шкаф») — и я буду собирать тебе комплекты по погоде.")
    kb_rows: List[List[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="✨ Собрать образ на сегодня", callback_data="wardrobe:outfit")],
        [
            InlineKeyboardButton(text="➕ Добавить вещь (фото/текст)", callback_data="wardrobe:add"),
            InlineKeyboardButton(text=f"👔 Все вещи ({summary['total']})", callback_data="wardrobe:list:all:0"),
        ],
        [
            InlineKeyboardButton(text="🛍 Примерочная", callback_data="wardrobe:fitting"),
            InlineKeyboardButton(text="🧳 В поездку", callback_data="wardrobe:pack"),
        ],
    ]
    if summary["laundry"] > 0:
        kb_rows.append([
            InlineKeyboardButton(
                text=f"🧺 Всё постирано ({summary['laundry']})",
                callback_data="wardrobe:laundry_clean_all",
            )
        ])
    kb_rows.append([InlineKeyboardButton(text="⬅️ Ещё", callback_data="more:menu")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows)


async def render_wardrobe_list(
    db,
    user: Dict[str, Any],
    *,
    category: str = "all",
    page: int = 0,
    page_size: int = 6,
) -> Tuple[str, InlineKeyboardMarkup]:
    uid = int(user["id"])
    cat_filter = category if category in repo.WARDROBE_CATEGORIES else None
    items = await repo.list_wardrobe_items(db, uid, category=cat_filter, limit=150)

    filter_row1 = [
        InlineKeyboardButton(text=("• Все" if category == "all" else "Все"), callback_data="wardrobe:list:all:0"),
        InlineKeyboardButton(text=("• Верх" if category == "top" else "Верх"), callback_data="wardrobe:list:top:0"),
        InlineKeyboardButton(text=("• Низ" if category == "bottom" else "Низ"), callback_data="wardrobe:list:bottom:0"),
    ]
    filter_row2 = [
        InlineKeyboardButton(text=("• Верхн." if category == "outerwear" else "Верхн."), callback_data="wardrobe:list:outerwear:0"),
        InlineKeyboardButton(text=("• Обувь" if category == "shoes" else "Обувь"), callback_data="wardrobe:list:shoes:0"),
        InlineKeyboardButton(text=("• Акс." if category == "accessory" else "Акс."), callback_data="wardrobe:list:accessory:0"),
    ]

    if not items:
        cat_name = wardrobe_service.WARDROBE_CAT_LABELS.get(category, "Все вещи")
        text = (
            f"👗 <b>Гардероб · {_h(cat_name)}</b>\n\n"
            "Пока пусто — добавь 3–5 базовых вещей, чтобы я подбирала образы под погоду и встречи, "
            "помогала в примерочной и собирала чемодан.\n\n"
            "Нажми <b>«➕ Добавить вещь»</b> или пришли фото в чат с подписью <code>гардероб</code>."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            filter_row1,
            filter_row2,
            [InlineKeyboardButton(text="➕ Добавить вещь", callback_data="wardrobe:add")],
            [InlineKeyboardButton(text="⬅️ Гардероб", callback_data="wardrobe:hub")],
        ])
        return text, kb

    max_page = max(0, (len(items) - 1) // page_size)
    eff_page = max(0, min(int(page or 0), max_page))
    chunk = items[eff_page * page_size : (eff_page + 1) * page_size]

    lines = [f"👗 <b>Гардероб</b> ({len(items)}) · стр. {eff_page + 1}/{max_page + 1}\n"]
    rows: List[List[InlineKeyboardButton]] = [filter_row1, filter_row2]
    for idx, it in enumerate(chunk, eff_page * page_size + 1):
        st_icon = "🧺" if it["status"] == "laundry" else "✅"
        ph_icon = "📸 " if it.get("telegram_file_id") else ""
        color_s = f" · {_h(it['color'])}" if it.get("color") else ""
        lines.append(f"{idx}. {st_icon} {ph_icon}<b>{_h(it['title'])}</b>{color_s}")
        rows.append([
            InlineKeyboardButton(
                text=f"{st_icon} {it['title'][:28]}",
                callback_data=f"wardrobe:view:{it['id']}:{category}:{eff_page}",
            )
        ])

    if max_page > 0:
        nav: List[InlineKeyboardButton] = []
        if eff_page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"wardrobe:list:{category}:{eff_page - 1}"))
        nav.append(InlineKeyboardButton(text=f"📄 {eff_page + 1}/{max_page + 1}", callback_data=f"wardrobe:list:{category}:{eff_page}"))
        if eff_page < max_page:
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"wardrobe:list:{category}:{eff_page + 1}"))
        rows.append(nav)

    rows.append([
        InlineKeyboardButton(text="➕ Добавить", callback_data="wardrobe:add"),
        InlineKeyboardButton(text="⬅️ Гардероб", callback_data="wardrobe:hub"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def render_wardrobe_card(
    item: Dict[str, Any],
    *,
    category: str = "all",
    page: int = 0,
) -> Tuple[str, InlineKeyboardMarkup]:
    iid = int(item["id"])
    cat_lbl = wardrobe_service.WARDROBE_CAT_LABELS.get(item["category"], item["category"])
    st_lbl = wardrobe_service.WARDROBE_STATUS_LABELS.get(item["status"], item["status"])
    warm_lbl = wardrobe_service.WARMTH_LABELS.get(int(item.get("warmth") or 2), "Среднее")
    lines = [
        f"👗 <b>{_h(item['title'])}</b>",
        f"• Категория: {cat_lbl}",
        f"• Статус: {st_lbl}",
        f"• Теплота: {warm_lbl}",
    ]
    if item.get("color"):
        lines.append(f"• Цвет: {_h(item['color'])}")
    if item.get("wear_count"):
        lines.append(f"• Надето раз: {int(item['wear_count'])}")
    if item.get("notes"):
        lines.append(f"• Заметка: <i>{_h(item['notes'])}</i>")

    next_status = "clean" if item["status"] == "laundry" else "laundry"
    next_lbl = "✅ Вернуть в чистое" if next_status == "clean" else "🧺 В стирку"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=next_lbl, callback_data=f"wardrobe:status:{iid}:{next_status}:{category}:{page}"),
            InlineKeyboardButton(text="✏️ Править", callback_data=f"wardrobe:edit:{iid}:{category}:{page}"),
        ],
        [
            InlineKeyboardButton(text="📦 В архив", callback_data=f"wardrobe:status:{iid}:archived:{category}:{page}"),
            InlineKeyboardButton(text="🗑 Удалить", callback_data=f"wardrobe:del_ask:{iid}:{category}:{page}"),
        ],
        [InlineKeyboardButton(text="⬅️ К списку", callback_data=f"wardrobe:list:{category}:{page}")],
    ])
    return "\n".join(lines), kb


async def _send_outfit_response(
    target_msg: types.Message,
    db,
    user: Dict[str, Any],
    *,
    occasion: str = "",
    exclude_ids: Optional[List[int]] = None,
) -> None:
    res = await wardrobe_service.suggest_daily_outfit(db, user, occasion=occasion, exclude_ids=exclude_ids)
    if not res.get("ok"):
        err = res.get("error")
        msg = (
            "🧺 Все вещи сейчас в стирке! Отметь постиранные в Гардеробе."
            if err == "laundry_only"
            else "👗 В гардеробе пока нет вещей. Нажми «➕ Добавить вещь» и пришли фото одежды."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="➕ Добавить вещь", callback_data="wardrobe:add")],
            [InlineKeyboardButton(text="⬅️ Гардероб", callback_data="wardrobe:hub")],
        ])
        await target_msg.answer(msg, reply_markup=kb)
        return

    items: List[Dict[str, Any]] = list(res["items"])
    photo_ids = [str(it["telegram_file_id"]) for it in items if str(it.get("telegram_file_id") or "").strip()]
    bot = getattr(target_msg, "bot", None)
    if bot is not None and photo_ids:
        try:
            if len(photo_ids) >= 2 and getattr(bot, "send_media_group", None):
                media = [
                    InputMediaPhoto(media=fid, caption=("✨ Подобранный образ из твоего шкафа" if idx == 0 else None))
                    for idx, fid in enumerate(photo_ids[:6])
                ]
                await bot.send_media_group(target_msg.chat.id, media=media)
            elif getattr(bot, "send_photo", None):
                await bot.send_photo(target_msg.chat.id, photo=photo_ids[0], caption="✨ Вещь для твоего образа")
        except Exception:
            pass

    lines = [
        f"✨ <b>Образ дня</b> ({_h(res['weather']['label'])})",
        _h(res["reason"]),
        "",
    ]
    for it in items:
        c_emoji = wardrobe_service.WARDROBE_CAT_LABELS.get(it["category"], "👕").split(" ")[0]
        ph_tag = " 📸" if it.get("telegram_file_id") else ""
        lines.append(f"• {c_emoji} <b>{_h(it['title'])}</b>{ph_tag}")

    tok = _outfit_cb_token([int(it["id"]) for it in items])
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="👕 Надеваю это", callback_data=f"wardrobe:wear:{tok}"),
            InlineKeyboardButton(text="🔄 Другой вариант", callback_data=f"wardrobe:outfit_alt:{tok}"),
        ],
        [InlineKeyboardButton(text="⬅️ Гардероб", callback_data="wardrobe:hub")],
    ])
    await target_msg.answer("\n".join(lines), reply_markup=kb, parse_mode="HTML")


async def handle_wardrobe_photo_from_chat(
    message: types.Message,
    state: FSMContext,
    db,
    *,
    fitting_mode: bool = False,
) -> None:
    """Точка входа из общего чата для фото одежды (добавление или примерочная)."""
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    caption = str(getattr(message, "caption", None) or "").strip()
    img_bytes = await _download_photo_bytes(getattr(message, "bot", None), message)
    if fitting_mode or re.search(r"(?iu)(?:примероч|подойд[её]т|сочетает|брать\s+ли|купить\s+ли)", caption):
        await state.clear()
        res = await wardrobe_service.evaluate_fitting_room_item(
            db, user, image_bytes=img_bytes, caption=caption
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="👗 Открыть гардероб", callback_data="wardrobe:hub")],
        ])
        await message.answer(res["text"], reply_markup=kb, parse_mode="HTML")
        return

    file_id = message.photo[-1].file_id if getattr(message, "photo", None) else ""
    parsed = await wardrobe_service.analyze_clothing_photo(
        image_bytes=img_bytes, caption=caption
    )
    info = parsed["item"]
    saved = await repo.create_wardrobe_item(
        db,
        int(user["id"]),
        title=info["title"],
        category=info["category"],
        color=info.get("color") or "",
        seasons=info.get("seasons"),
        styles=info.get("styles"),
        warmth=int(info.get("warmth") or 2),
        telegram_file_id=file_id,
        notes=info.get("notes") or "",
    )
    await state.clear()
    card_text, card_kb = render_wardrobe_card(saved, category="all", page=0)
    await message.answer(f"✅ Добавила в гардероб!\n\n{card_text}", reply_markup=card_kb, parse_mode="HTML")


async def handle_wardrobe_album_from_chat(
    batch: List[types.Message],
    state: FSMContext,
    db,
) -> None:
    """Добавить альбом из нескольких фотографий одежды за раз."""
    if not batch:
        return
    first = batch[0]
    user = dict(await ensure_user(db, first.from_user.id, first.from_user.full_name))
    added_titles: List[str] = []
    for msg in batch[:10]:
        cap = str(getattr(msg, "caption", None) or "").strip()
        file_id = msg.photo[-1].file_id if getattr(msg, "photo", None) else ""
        img_bytes = await _download_photo_bytes(getattr(msg, "bot", None), msg)
        parsed = await wardrobe_service.analyze_clothing_photo(image_bytes=img_bytes, caption=cap)
        info = parsed["item"]
        saved = await repo.create_wardrobe_item(
            db,
            int(user["id"]),
            title=info["title"],
            category=info["category"],
            color=info.get("color") or "",
            seasons=info.get("seasons"),
            styles=info.get("styles"),
            warmth=int(info.get("warmth") or 2),
            telegram_file_id=file_id,
            notes=info.get("notes") or "",
        )
        added_titles.append(saved["title"])
    await state.clear()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✨ Собрать образ", callback_data="wardrobe:outfit")],
        [InlineKeyboardButton(text="👔 Все вещи", callback_data="wardrobe:list:all:0")],
    ])
    items_txt = "\n".join(f"• {_h(t)}" for t in added_titles)
    await first.answer(
        f"✅ Добавила в гардероб ({len(added_titles)} вещ.):\n{items_txt}",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.message(Command("wardrobe"))
async def cmd_wardrobe(message: types.Message, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    text, kb = await render_wardrobe_hub(db, user)
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data == "wardrobe:hub")
async def wardrobe_hub_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    text, kb = await render_wardrobe_hub(db, user)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("wardrobe:list:"))
async def wardrobe_list_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    parts = (callback.data or "").split(":")
    category = parts[2] if len(parts) > 2 else "all"
    page = _safe_int(parts[3], 0) if len(parts) > 3 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    text, kb = await render_wardrobe_list(db, user, category=category, page=page)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("wardrobe:view:"))
async def wardrobe_view_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    parts = (callback.data or "").split(":")
    iid = _safe_int(parts[2], 0) if len(parts) > 2 else 0
    category = parts[3] if len(parts) > 3 else "all"
    page = _safe_int(parts[4], 0) if len(parts) > 4 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    item = await repo.get_wardrobe_item(db, int(user["id"]), iid)
    if not item:
        await callback.answer("Вещь не найдена.", show_alert=True)
        return
    text, kb = render_wardrobe_card(item, category=category, page=page)
    file_id = str(item.get("telegram_file_id") or "").strip()
    bot = getattr(callback.message, "bot", None)
    if file_id and bot is not None and getattr(bot, "send_photo", None):
        try:
            await bot.send_photo(
                callback.message.chat.id,
                photo=file_id,
                caption=text,
                reply_markup=kb,
                parse_mode="HTML",
            )
            await callback.answer()
            return
        except Exception:
            pass
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data == "wardrobe:add")
async def wardrobe_add_start_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    await state.set_state(WardrobeAddState.waiting_input)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отмена", callback_data="wardrobe:hub")]
    ])
    await callback.message.answer(
        "➕ <b>Добавить вещь в гардероб</b>\n\n"
        "Пришли <b>фото вещи</b> (или альбом из нескольких фото) либо напиши <b>текстом</b>, например:\n"
        "• <code>Чёрный пуховик зимний</code>\n"
        "• <code>Светлые прямые джинсы</code>",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(WardrobeAddState.waiting_input, F.photo)
async def wardrobe_add_photo_msg(message: types.Message, state: FSMContext, db) -> None:
    mgid = getattr(message, "media_group_id", None)
    if mgid:
        key = f"w:{int(message.chat.id)}:{mgid}"
        buf = _WARDROBE_ALBUM_BUFFERS.get(key)
        if buf is None:
            buf = {"messages": [message]}
            _WARDROBE_ALBUM_BUFFERS[key] = buf

            async def _flush() -> None:
                try:
                    await asyncio.sleep(1.5)
                finally:
                    entry = _WARDROBE_ALBUM_BUFFERS.pop(key, None)
                if entry and entry.get("messages"):
                    await handle_wardrobe_album_from_chat(list(entry["messages"]), state, db)

            buf["task"] = asyncio.create_task(_flush())
        else:
            buf["messages"].append(message)
        return
    await handle_wardrobe_photo_from_chat(message, state, db, fitting_mode=False)


@router.message(WardrobeAddState.waiting_input, lambda m: bool(m.text and not m.text.startswith("/")))
async def wardrobe_add_text_msg(message: types.Message, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    raw = (message.text or "").strip()
    if raw.lower() in {"отмена", "назад"}:
        await state.clear()
        text, kb = await render_wardrobe_hub(db, user)
        await message.answer(text, reply_markup=kb, parse_mode="HTML")
        return
    info = wardrobe_service.parse_clothing_text_offline(raw)
    saved = await repo.create_wardrobe_item(
        db,
        int(user["id"]),
        title=info["title"],
        category=info["category"],
        color=info.get("color") or "",
        seasons=info.get("seasons"),
        styles=info.get("styles"),
        warmth=int(info.get("warmth") or 2),
    )
    await state.clear()
    card_text, card_kb = render_wardrobe_card(saved, category="all", page=0)
    await message.answer(f"✅ Добавила в гардероб!\n\n{card_text}", reply_markup=card_kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data and c.data.startswith("wardrobe:status:"))
async def wardrobe_status_cb(callback: types.CallbackQuery, db) -> None:
    parts = (callback.data or "").split(":")
    iid = _safe_int(parts[2], 0) if len(parts) > 2 else 0
    new_status = parts[3] if len(parts) > 3 else "clean"
    category = parts[4] if len(parts) > 4 else "all"
    page = _safe_int(parts[5], 0) if len(parts) > 5 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    updated = await repo.set_wardrobe_status(db, int(user["id"]), iid, new_status)
    if not updated:
        await callback.answer("Вещь не найдена.", show_alert=True)
        return
    if new_status == "archived":
        text, kb = await render_wardrobe_list(db, user, category=category, page=page)
        await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
        await callback.answer("Убрано в архив 📦")
        return
    card_text, card_kb = render_wardrobe_card(updated, category=category, page=page)
    if getattr(callback.message, "photo", None):
        await callback.message.answer(card_text, reply_markup=card_kb, parse_mode="HTML")
    else:
        await safe_edit(callback.message, card_text, reply_markup=card_kb, parse_mode="HTML")
    await callback.answer("Статус обновлён ✅")


@router.callback_query(lambda c: c.data == "wardrobe:laundry_clean_all")
async def wardrobe_laundry_clean_all_cb(callback: types.CallbackQuery, db) -> None:
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    cnt = await repo.mark_all_laundry_clean(db, int(user["id"]))
    text, kb = await render_wardrobe_hub(db, user)
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
    await callback.answer(f"Вернула в чистое: {cnt} ✅" if cnt else "Стирка пуста")


@router.callback_query(lambda c: c.data and c.data.startswith("wardrobe:edit:"))
async def wardrobe_edit_menu_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    parts = (callback.data or "").split(":")
    iid = _safe_int(parts[2], 0) if len(parts) > 2 else 0
    category = parts[3] if len(parts) > 3 else "all"
    page = _safe_int(parts[4], 0) if len(parts) > 4 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    item = await repo.get_wardrobe_item(db, int(user["id"]), iid)
    if not item:
        await callback.answer("Вещь не найдена.", show_alert=True)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📝 Название", callback_data=f"wardrobe:ef:title:{iid}:{category}:{page}"),
            InlineKeyboardButton(text="🎨 Цвет", callback_data=f"wardrobe:ef:color:{iid}:{category}:{page}"),
        ],
        [
            InlineKeyboardButton(text="🏷 Категория", callback_data=f"wardrobe:ef:category:{iid}:{category}:{page}"),
            InlineKeyboardButton(text="🌡 Теплота (1–4)", callback_data=f"wardrobe:ef:warmth:{iid}:{category}:{page}"),
        ],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"wardrobe:view:{iid}:{category}:{page}")],
    ])
    msg_txt = f"✏️ <b>Редактирование:</b> {_h(item['title'])}\nЧто изменить?"
    if getattr(callback.message, "photo", None):
        await callback.message.answer(msg_txt, reply_markup=kb, parse_mode="HTML")
    else:
        await safe_edit(callback.message, msg_txt, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("wardrobe:ef:"))
async def wardrobe_edit_field_start_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    parts = (callback.data or "").split(":")
    field = parts[2] if len(parts) > 2 else ""
    iid = _safe_int(parts[3], 0) if len(parts) > 3 else 0
    category = parts[4] if len(parts) > 4 else "all"
    page = _safe_int(parts[5], 0) if len(parts) > 5 else 0
    if field not in {"title", "color", "category", "warmth"}:
        await callback.answer("Неизвестное поле.", show_alert=True)
        return
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    item = await repo.get_wardrobe_item(db, int(user["id"]), iid)
    if not item:
        await callback.answer("Вещь не найдена.", show_alert=True)
        return
    await state.set_state(WardrobeEditState.waiting_input)
    await state.update_data(w_edit_id=iid, w_edit_field=field, w_edit_cat=category, w_edit_page=page)
    prompts = {
        "title": "📝 Введи новое название вещи:",
        "color": "🎨 Введи цвет (например: <code>чёрный</code>, <code>бежевый</code>):",
        "category": "🏷 Напиши категорию: <code>верх</code>, <code>низ</code>, <code>верхняя</code>, <code>обувь</code>, <code>платье</code> или <code>аксессуар</code>:",
        "warmth": "🌡 Введи уровень теплоты от 1 (лёгкое) до 4 (зимнее):",
    }
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отмена", callback_data=f"wardrobe:view:{iid}:{category}:{page}")]
    ])
    await callback.message.answer(prompts[field], reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.message(WardrobeEditState.waiting_input, lambda m: bool(m.text and not m.text.startswith("/")))
async def wardrobe_edit_input_msg(message: types.Message, state: FSMContext, db) -> None:
    data = await state.get_data()
    iid = int(data.get("w_edit_id") or 0)
    field = str(data.get("w_edit_field") or "")
    cat = str(data.get("w_edit_cat") or "all")
    page = int(data.get("w_edit_page") or 0)
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    raw = (message.text or "").strip()
    cancel_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отмена", callback_data=f"wardrobe:view:{iid}:{cat}:{page}")]
    ])
    if raw.lower() in {"отмена", "назад"}:
        await state.clear()
        it = await repo.get_wardrobe_item(db, int(user["id"]), iid)
        if it:
            txt, kb = render_wardrobe_card(it, category=cat, page=page)
            await message.answer(txt, reply_markup=kb, parse_mode="HTML")
        return

    kwargs: Dict[str, Any] = {}
    if field == "title":
        if len(raw) < 2:
            await message.answer("Название слишком короткое.", reply_markup=cancel_kb)
            return
        kwargs["title"] = raw[:80]
    elif field == "color":
        kwargs["color"] = raw[:40]
    elif field == "category":
        low = raw.lower()
        cat_map = {
            "top": "top", "верх": "top",
            "bottom": "bottom", "низ": "bottom",
            "outerwear": "outerwear", "верхняя": "outerwear", "верхняя одежда": "outerwear", "куртка": "outerwear",
            "shoes": "shoes", "обувь": "shoes",
            "dress": "dress", "платье": "dress",
            "accessory": "accessory", "аксессуар": "accessory",
        }
        mapped = cat_map.get(low)
        if not mapped:
            mapped = wardrobe_service.parse_clothing_text_offline(raw)["category"]
        kwargs["category"] = mapped
    elif field == "warmth":
        m = re.search(r"([1-4])", raw)
        if not m:
            await message.answer("Укажи цифру от 1 до 4.", reply_markup=cancel_kb)
            return
        kwargs["warmth"] = int(m.group(1))
    else:
        await state.clear()
        return

    updated = await repo.update_wardrobe_item(db, int(user["id"]), iid, **kwargs)
    await state.clear()
    if not updated:
        await message.answer("Вещь не найдена.")
        return
    txt, kb = render_wardrobe_card(updated, category=cat, page=page)
    await message.answer(f"✅ Обновлено!\n\n{txt}", reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data and c.data.startswith("wardrobe:del_ask:"))
async def wardrobe_del_ask_cb(callback: types.CallbackQuery, db) -> None:
    parts = (callback.data or "").split(":")
    iid = _safe_int(parts[2], 0) if len(parts) > 2 else 0
    cat = parts[3] if len(parts) > 3 else "all"
    page = _safe_int(parts[4], 0) if len(parts) > 4 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    item = await repo.get_wardrobe_item(db, int(user["id"]), iid)
    if not item:
        await callback.answer("Вещь уже удалена.", show_alert=True)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Да, удалить", callback_data=f"wardrobe:del_do:{iid}:{cat}:{page}"),
            InlineKeyboardButton(text="❌ Отмена", callback_data=f"wardrobe:view:{iid}:{cat}:{page}"),
        ]
    ])
    ask_txt = f"🗑 <b>Удалить вещь «{_h(item['title'])}» из гардероба?</b>"
    if getattr(callback.message, "photo", None):
        await callback.message.answer(ask_txt, reply_markup=kb, parse_mode="HTML")
    else:
        await safe_edit(callback.message, ask_txt, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("wardrobe:del_do:"))
async def wardrobe_del_do_cb(callback: types.CallbackQuery, db) -> None:
    parts = (callback.data or "").split(":")
    iid = _safe_int(parts[2], 0) if len(parts) > 2 else 0
    cat = parts[3] if len(parts) > 3 else "all"
    page = _safe_int(parts[4], 0) if len(parts) > 4 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    deleted = await repo.delete_wardrobe_item(db, int(user["id"]), iid)
    txt, kb = await render_wardrobe_list(db, user, category=cat, page=page)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")
    await callback.answer("Удалено 🗑" if deleted else "Уже удалено")


@router.callback_query(lambda c: c.data == "wardrobe:outfit")
async def wardrobe_outfit_cb(callback: types.CallbackQuery, db) -> None:
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    await callback.answer("Подбираю образ…")
    await _send_outfit_response(callback.message, db, user)


@router.callback_query(lambda c: c.data and c.data.startswith("wardrobe:outfit_alt:"))
async def wardrobe_outfit_alt_cb(callback: types.CallbackQuery, db) -> None:
    tok = (callback.data or "").split(":", 2)[2]
    excl = [int(x) for x in tok.split("-") if x.isdigit()]
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    await callback.answer("Ищу другой комплект…")
    await _send_outfit_response(callback.message, db, user, exclude_ids=excl)


@router.callback_query(lambda c: c.data and c.data.startswith("wardrobe:wear:"))
async def wardrobe_wear_cb(callback: types.CallbackQuery, db) -> None:
    tok = (callback.data or "").split(":", 2)[2]
    ids = [int(x) for x in tok.split("-") if x.isdigit()]
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    cnt = await repo.mark_wardrobe_worn(db, int(user["id"]), ids)
    await callback.answer(f"Отметила в носку ({cnt}) ✅", show_alert=False)


@router.callback_query(lambda c: c.data == "wardrobe:fitting")
async def wardrobe_fitting_start_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    await state.set_state(WardrobeFittingState.waiting_input)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отмена", callback_data="wardrobe:hub")]
    ])
    await callback.message.answer(
        "🛍 <b>Примерочная</b>\n\nПришли <b>фото вещи</b> из магазина/скрин с маркетплейса или опиши текстом — покажу, с чем из твоего шкафа она сочетается.",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(WardrobeFittingState.waiting_input, F.photo)
async def wardrobe_fitting_photo_msg(message: types.Message, state: FSMContext, db) -> None:
    await handle_wardrobe_photo_from_chat(message, state, db, fitting_mode=True)


@router.message(WardrobeFittingState.waiting_input, lambda m: bool(m.text and not m.text.startswith("/")))
async def wardrobe_fitting_text_msg(message: types.Message, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    raw = (message.text or "").strip()
    if raw.lower() in {"отмена", "назад"}:
        await state.clear()
        txt, kb = await render_wardrobe_hub(db, user)
        await message.answer(txt, reply_markup=kb, parse_mode="HTML")
        return
    await state.clear()
    res = await wardrobe_service.evaluate_fitting_room_item(db, user, caption=raw)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👗 Гардероб", callback_data="wardrobe:hub")]
    ])
    await message.answer(res["text"], reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data == "wardrobe:pack")
async def wardrobe_pack_start_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    await state.set_state(WardrobePackState.waiting_input)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отмена", callback_data="wardrobe:hub")]
    ])
    await callback.message.answer(
        "🧳 <b>Сбор в поездку</b>\n\nНапиши, куда и на сколько дней (например: <code>Питер на 4 дня, прохладно</code>).",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(WardrobePackState.waiting_input, lambda m: bool(m.text and not m.text.startswith("/")))
async def wardrobe_pack_text_msg(message: types.Message, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    raw = (message.text or "").strip()
    if raw.lower() in {"отмена", "назад"}:
        await state.clear()
        txt, kb = await render_wardrobe_hub(db, user)
        await message.answer(txt, reply_markup=kb, parse_mode="HTML")
        return
    await state.clear()
    res = await wardrobe_service.build_packing_list(db, user, raw)
    if res["empty_wardrobe"]:
        txt = "🧳 Гардероб пока пустой — добавь вещи, чтобы я собрала чемодан прямо из твоего шкафа."
    else:
        lines = [f"🧳 <b>Чемодан на {res['days']} дн. (из твоего шкафа):</b>\n"]
        for it in res["items"]:
            lines.append(f"• ✅ {_h(it['title'])}")
        lines.append("\nДокинь базовое бельё, зарядки и документы 👍")
        txt = "\n".join(lines)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👗 Гардероб", callback_data="wardrobe:hub")]
    ])
    await message.answer(txt, reply_markup=kb, parse_mode="HTML")
