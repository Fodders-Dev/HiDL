"""Хендлеры «Память жизни» (Wave 3): Где лежит, Аптечка, Медкарта, Подарки, Гарантии/Подписки, Досуг пары."""

from __future__ import annotations

from html import escape as _h
import io
import re
from typing import Any, Dict, List, Optional, Tuple

from aiogram import F, Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from db import repositories as repo
from services import life_vault_service
from utils.sender import safe_edit
from utils.time import format_date_display
from utils.user import ensure_user

router = Router()


class VaultAddState(StatesGroup):
    waiting_input = State()


class VaultEditState(StatesGroup):
    waiting_input = State()


class VaultSearchState(StatesGroup):
    waiting_input = State()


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


async def render_vault_hub(db, user: Dict[str, Any]) -> Tuple[str, InlineKeyboardMarkup]:
    uid = int(user["id"])
    all_items = await repo.list_life_vault_items(db, uid, status="active", include_household=True, limit=250)
    counts: Dict[str, int] = {k: 0 for k in repo.LIFE_VAULT_KINDS}
    for it in all_items:
        k = str(it.get("kind") or "")
        if k in counts:
            counts[k] += 1

    lines = [
        "🧠 <b>Память жизни и дома</b>",
        f"Сохранено записей: <b>{len(all_items)}</b>\n",
        "Храни здесь полки/вещи с фото, аптечку, анализы, идеи подарков близким, гарантии/подписки и планы пары.",
    ]
    rows: List[List[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text=f"🏠 Где лежит ({counts['place']})", callback_data="vault:list:place:0"),
            InlineKeyboardButton(text=f"💊 Аптечка ({counts['medkit']})", callback_data="vault:list:medkit:0"),
        ],
        [
            InlineKeyboardButton(text=f"🩺 Анализы ({counts['health_doc']})", callback_data="vault:list:health_doc:0"),
            InlineKeyboardButton(text=f"🎁 Подарки ({counts['person_gift']})", callback_data="vault:list:person_gift:0"),
        ],
        [
            InlineKeyboardButton(text=f"🧾 Гарантии ({counts['warranty_sub']})", callback_data="vault:list:warranty_sub:0"),
            InlineKeyboardButton(text=f"💑 Досуг пары ({counts['couple_wish']})", callback_data="vault:list:couple_wish:0"),
        ],
        [
            InlineKeyboardButton(text="➕ Быстро добавить", callback_data="vault:add:auto"),
            InlineKeyboardButton(text="🔍 Найти в памяти", callback_data="vault:search"),
        ],
        [
            InlineKeyboardButton(text="💑 Окна пары", callback_data="vault:weekend"),
            InlineKeyboardButton(text="🩺 Сводка к врачу", callback_data="vault:doctor"),
        ],
        [InlineKeyboardButton(text="⬅️ Ещё", callback_data="more:menu")],
    ]
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def render_vault_list(
    db,
    user: Dict[str, Any],
    *,
    kind: str = "place",
    page: int = 0,
    page_size: int = 6,
) -> Tuple[str, InlineKeyboardMarkup]:
    uid = int(user["id"])
    eff_kind = kind if kind in repo.LIFE_VAULT_KINDS else "place"
    emoji, title, _ = life_vault_service.VAULT_KIND_META[eff_kind]
    items = await repo.list_life_vault_items(db, uid, kind=eff_kind, status="active", include_household=True, limit=150)

    if not items:
        kind_examples = {
            "place": "«загранпаспорт в верхнем ящике стола»",
            "medkit": "«ибупрофен и пластырь в зелёной коробке»",
            "health_doc": "«ОАК от 05.12 — гемоглобин 142» (🔒 строго лично, семье не видно)",
            "person_gift": "«маме нравится керамика и зелёный чай»",
            "warranty": "«чек и гарантия на блендер до 12.2027»",
            "couple_wish": "«сходить на каток или в камерный джаз»",
        }
        ex = kind_examples.get(eff_kind, "«важная заметка»")
        text = (
            f"{emoji} <b>{_h(title)}</b>\n\n"
            f"Пока пусто.\nПример: <i>{ex}</i>\n"
            "Нажми <b>«➕ Добавить»</b> или пришли фото (полки/лекарства/анализа/чека) прямо в чат."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="➕ Добавить запись", callback_data=f"vault:add:{eff_kind}")],
            [InlineKeyboardButton(text="⬅️ Память жизни", callback_data="vault:hub")],
        ])
        return text, kb

    max_page = max(0, (len(items) - 1) // page_size)
    eff_page = max(0, min(int(page or 0), max_page))
    chunk = items[eff_page * page_size : (eff_page + 1) * page_size]

    lines = [f"{emoji} <b>{_h(title)}</b> ({len(items)}) · стр. {eff_page + 1}/{max_page + 1}\n"]
    rows: List[List[InlineKeyboardButton]] = []
    for idx, it in enumerate(chunk, eff_page * page_size + 1):
        ph = "📸 " if it.get("telegram_file_id") else ""
        sc = "👥" if it.get("scope") == "household" else "🔒"
        dt_s = f" · {format_date_display(it['event_date'])}" if it.get("event_date") else ""
        lines.append(f"{idx}. {sc} {ph}<b>{_h(it['title'])}</b>{dt_s}")
        rows.append([
            InlineKeyboardButton(
                text=f"{sc} {it['title'][:28]}",
                callback_data=f"vault:view:{it['id']}:{eff_kind}:{eff_page}",
            )
        ])

    if max_page > 0:
        nav: List[InlineKeyboardButton] = []
        if eff_page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"vault:list:{eff_kind}:{eff_page - 1}"))
        nav.append(InlineKeyboardButton(text=f"📄 {eff_page + 1}/{max_page + 1}", callback_data=f"vault:list:{eff_kind}:{eff_page}"))
        if eff_page < max_page:
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"vault:list:{eff_kind}:{eff_page + 1}"))
        rows.append(nav)

    rows.append([
        InlineKeyboardButton(text="➕ Добавить", callback_data=f"vault:add:{eff_kind}"),
        InlineKeyboardButton(text="⬅️ Память жизни", callback_data="vault:hub"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def render_vault_card(
    item: Dict[str, Any],
    *,
    viewer_user_id: int,
    kind: str,
    page: int = 0,
) -> Tuple[str, InlineKeyboardMarkup]:
    iid = int(item["id"])
    emoji, k_lbl, _ = life_vault_service.VAULT_KIND_META.get(item["kind"], ("📌", "Запись", "personal"))
    is_owner = int(item.get("owner_id") or 0) == int(viewer_user_id)
    scope_lbl = "👥 Общее с парой" if item["scope"] == "household" else "🔒 Только моё"
    lines = [
        f"{emoji} <b>{_h(item['title'])}</b>",
        f"• Раздел: {_h(k_lbl)} · {scope_lbl}",
    ]
    if item.get("subject"):
        lines.append(f"• Метка / Место: <i>{_h(item['subject'])}</i>")
    if item.get("event_date"):
        lines.append(f"• Дата / Срок: <b>{format_date_display(item['event_date'])}</b>")
    if item.get("details"):
        lines.append(f"• Детали: {_h(item['details'])}")

    rows: List[List[InlineKeyboardButton]] = []
    if is_owner:
        row1 = [InlineKeyboardButton(text="✏️ Править", callback_data=f"vault:edit:{iid}:{kind}:{page}")]
        if item["kind"] not in repo.LIFE_VAULT_PRIVATE_ONLY_KINDS:
            toggle_lbl = "🔒 Сделать личным" if item["scope"] == "household" else "👥 Поделиться с домом"
            row1.append(InlineKeyboardButton(text=toggle_lbl, callback_data=f"vault:scope:{iid}:{kind}:{page}"))
        rows.append(row1)
        rows.append([
            InlineKeyboardButton(text="📦 В архив", callback_data=f"vault:archive:{iid}:{kind}:{page}"),
            InlineKeyboardButton(text="🗑 Удалить", callback_data=f"vault:del_ask:{iid}:{kind}:{page}"),
        ])
    rows.append([InlineKeyboardButton(text="⬅️ К списку", callback_data=f"vault:list:{kind}:{page}")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def handle_vault_photo_from_chat(
    message: types.Message,
    state: FSMContext,
    db,
    *,
    kind_hint: str = "",
) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    caption = str(getattr(message, "caption", None) or "").strip()
    img_bytes = await _download_photo_bytes(getattr(message, "bot", None), message)
    file_id = message.photo[-1].file_id if getattr(message, "photo", None) else ""
    parsed = await life_vault_service.parse_vault_input(
        raw_text=caption,
        image_bytes=img_bytes,
        kind_hint=kind_hint,
        tz_str=str(user.get("timezone") or "UTC"),
    )
    entry = parsed["entry"]
    saved = await repo.create_life_vault_item(
        db,
        int(user["id"]),
        kind=entry["kind"],
        title=entry["title"],
        subject=entry.get("subject") or "",
        details=entry.get("details") or "",
        tags=entry.get("tags") or [],
        meta=entry.get("meta") or {},
        telegram_file_id=file_id,
        event_date=entry.get("event_date") or "",
    )
    await state.clear()
    txt, kb = render_vault_card(saved, viewer_user_id=int(user["id"]), kind=saved["kind"], page=0)
    await message.answer(f"✅ Сохранила в Память жизни!\n\n{txt}", reply_markup=kb, parse_mode="HTML")


@router.message(Command("vault"))
async def cmd_vault(message: types.Message, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    txt, kb = await render_vault_hub(db, user)
    await message.answer(txt, reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data == "vault:hub")
async def vault_hub_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    txt, kb = await render_vault_hub(db, user)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("vault:list:"))
async def vault_list_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    parts = (callback.data or "").split(":")
    kind = parts[2] if len(parts) > 2 else "place"
    page = _safe_int(parts[3], 0) if len(parts) > 3 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    txt, kb = await render_vault_list(db, user, kind=kind, page=page)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("vault:view:"))
async def vault_view_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    parts = (callback.data or "").split(":")
    iid = _safe_int(parts[2], 0) if len(parts) > 2 else 0
    kind = parts[3] if len(parts) > 3 else "place"
    page = _safe_int(parts[4], 0) if len(parts) > 4 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    item = await repo.get_life_vault_item(db, int(user["id"]), iid)
    if not item:
        await callback.answer("Запись не найдена или недоступна.", show_alert=True)
        return
    txt, kb = render_vault_card(item, viewer_user_id=int(user["id"]), kind=kind, page=page)
    file_id = str(item.get("telegram_file_id") or "").strip()
    bot = getattr(callback.message, "bot", None)
    if file_id and bot is not None and getattr(bot, "send_photo", None):
        try:
            await bot.send_photo(
                callback.message.chat.id,
                photo=file_id,
                caption=txt,
                reply_markup=kb,
                parse_mode="HTML",
            )
            await callback.answer()
            return
        except Exception:
            pass
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("vault:add:"))
async def vault_add_start_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    raw_kind = (callback.data or "").split(":")[2]
    kind_hint = raw_kind if raw_kind in repo.LIFE_VAULT_KINDS else ""
    await state.set_state(VaultAddState.waiting_input)
    await state.update_data(vault_kind_hint=kind_hint)
    back_cb = f"vault:list:{kind_hint}:0" if kind_hint else "vault:hub"
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data=back_cb)]])
    await callback.message.answer(
        "🧠 <b>Добавить в Память жизни</b>\n\n"
        "Пришли <b>фото</b> (полка, аптечка, бланк анализов, чек/гарантия) или <b>текст</b>:\n"
        "• <code>Паспорта лежат в синей папке на верхней полке</code>\n"
        "• <code>Ибупрофен годен до 2027-05-01</code>\n"
        "• <code>Витамин D 34 нг/мл, ферритин 42</code>\n"
        "• <code>Папа хочет термос, ДР 15.12.2026</code>",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(VaultAddState.waiting_input, F.photo)
async def vault_add_photo_msg(message: types.Message, state: FSMContext, db) -> None:
    data = await state.get_data()
    kind_hint = str(data.get("vault_kind_hint") or "")
    await handle_vault_photo_from_chat(message, state, db, kind_hint=kind_hint)


@router.message(VaultAddState.waiting_input, lambda m: bool(m.text and not m.text.startswith("/")))
async def vault_add_text_msg(message: types.Message, state: FSMContext, db) -> None:
    data = await state.get_data()
    kind_hint = str(data.get("vault_kind_hint") or "")
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    raw = (message.text or "").strip()
    if raw.lower() in {"отмена", "назад"}:
        await state.clear()
        txt, kb = await render_vault_hub(db, user)
        await message.answer(txt, reply_markup=kb, parse_mode="HTML")
        return
    parsed = await life_vault_service.parse_vault_input(
        raw_text=raw,
        kind_hint=kind_hint,
        tz_str=str(user.get("timezone") or "UTC"),
    )
    entry = parsed["entry"]
    saved = await repo.create_life_vault_item(
        db,
        int(user["id"]),
        kind=entry["kind"],
        title=entry["title"],
        subject=entry.get("subject") or "",
        details=entry.get("details") or "",
        tags=entry.get("tags") or [],
        meta=entry.get("meta") or {},
        event_date=entry.get("event_date") or "",
    )
    await state.clear()
    txt, kb = render_vault_card(saved, viewer_user_id=int(user["id"]), kind=saved["kind"], page=0)
    await message.answer(f"✅ Сохранила в Память жизни!\n\n{txt}", reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data and c.data.startswith("vault:scope:"))
async def vault_scope_cb(callback: types.CallbackQuery, db) -> None:
    parts = (callback.data or "").split(":")
    iid = _safe_int(parts[2], 0) if len(parts) > 2 else 0
    kind = parts[3] if len(parts) > 3 else "place"
    page = _safe_int(parts[4], 0) if len(parts) > 4 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    res = await repo.toggle_life_vault_scope(db, int(user["id"]), iid)
    if not res.get("ok"):
        err = res.get("error")
        msg = (
            "Медкарта и анализы всегда строго личные 🔒"
            if err == "private_kind"
            else "Менять доступ может только автор записи."
        )
        await callback.answer(msg, show_alert=True)
        return
    updated = res["item"]
    txt, kb = render_vault_card(updated, viewer_user_id=int(user["id"]), kind=kind, page=page)
    if getattr(callback.message, "photo", None):
        await callback.message.answer(txt, reply_markup=kb, parse_mode="HTML")
    else:
        await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")
    await callback.answer("Доступ обновлён ✅")


@router.callback_query(lambda c: c.data and c.data.startswith("vault:archive:"))
async def vault_archive_cb(callback: types.CallbackQuery, db) -> None:
    parts = (callback.data or "").split(":")
    iid = _safe_int(parts[2], 0) if len(parts) > 2 else 0
    kind = parts[3] if len(parts) > 3 else "place"
    page = _safe_int(parts[4], 0) if len(parts) > 4 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    updated = await repo.set_life_vault_status(db, int(user["id"]), iid, "archived")
    if not updated:
        await callback.answer("Архивировать может только автор записи.", show_alert=True)
        return
    txt, kb = await render_vault_list(db, user, kind=kind, page=page)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")
    await callback.answer("Убрано в архив 📦")


@router.callback_query(lambda c: c.data and c.data.startswith("vault:edit:"))
async def vault_edit_menu_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    parts = (callback.data or "").split(":")
    iid = _safe_int(parts[2], 0) if len(parts) > 2 else 0
    kind = parts[3] if len(parts) > 3 else "place"
    page = _safe_int(parts[4], 0) if len(parts) > 4 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    item = await repo.get_life_vault_item(db, int(user["id"]), iid)
    if not item or int(item["owner_id"]) != int(user["id"]):
        await callback.answer("Редактировать может только автор записи.", show_alert=True)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="📝 Название", callback_data=f"vault:ef:title:{iid}:{kind}:{page}"),
            InlineKeyboardButton(text="📄 Детали", callback_data=f"vault:ef:details:{iid}:{kind}:{page}"),
        ],
        [
            InlineKeyboardButton(text="📅 Дата / Срок", callback_data=f"vault:ef:date:{iid}:{kind}:{page}"),
            InlineKeyboardButton(text="⬅️ Назад", callback_data=f"vault:view:{iid}:{kind}:{page}"),
        ],
    ])
    msg_txt = f"✏️ <b>Редактирование:</b> {_h(item['title'])}\nЧто изменить?"
    if getattr(callback.message, "photo", None):
        await callback.message.answer(msg_txt, reply_markup=kb, parse_mode="HTML")
    else:
        await safe_edit(callback.message, msg_txt, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("vault:ef:"))
async def vault_edit_field_start_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    parts = (callback.data or "").split(":")
    field = parts[2] if len(parts) > 2 else ""
    iid = _safe_int(parts[3], 0) if len(parts) > 3 else 0
    kind = parts[4] if len(parts) > 4 else "place"
    page = _safe_int(parts[5], 0) if len(parts) > 5 else 0
    if field not in {"title", "details", "date"}:
        await callback.answer("Неизвестное поле.", show_alert=True)
        return
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    item = await repo.get_life_vault_item(db, int(user["id"]), iid)
    if not item or int(item["owner_id"]) != int(user["id"]):
        await callback.answer("Редактировать может только автор записи.", show_alert=True)
        return
    await state.set_state(VaultEditState.waiting_input)
    await state.update_data(v_edit_id=iid, v_edit_field=field, v_edit_kind=kind, v_edit_page=page)
    prompts = {
        "title": "📝 Введи новое название:",
        "details": "📄 Введи детали / заметку (где лежит, размер, показатели):",
        "date": "📅 Введи дату/срок (например <code>2026-12-20</code> или <code>20.12.2026</code>, либо <code>нет</code>):",
    }
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отмена", callback_data=f"vault:view:{iid}:{kind}:{page}")]
    ])
    await callback.message.answer(prompts[field], reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.message(VaultEditState.waiting_input, lambda m: bool(m.text and not m.text.startswith("/")))
async def vault_edit_input_msg(message: types.Message, state: FSMContext, db) -> None:
    data = await state.get_data()
    iid = int(data.get("v_edit_id") or 0)
    field = str(data.get("v_edit_field") or "")
    kind = str(data.get("v_edit_kind") or "place")
    page = int(data.get("v_edit_page") or 0)
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    raw = (message.text or "").strip()
    cancel_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отмена", callback_data=f"vault:view:{iid}:{kind}:{page}")]
    ])
    if raw.lower() in {"отмена", "назад"}:
        await state.clear()
        it = await repo.get_life_vault_item(db, int(user["id"]), iid)
        if it:
            txt, kb = render_vault_card(it, viewer_user_id=int(user["id"]), kind=kind, page=page)
            await message.answer(txt, reply_markup=kb, parse_mode="HTML")
        return

    kwargs: Dict[str, Any] = {}
    if field == "title":
        if len(raw) < 2:
            await message.answer("Название слишком короткое.", reply_markup=cancel_kb)
            return
        kwargs["title"] = raw[:100]
    elif field == "details":
        kwargs["details"] = raw[:600]
    elif field == "date":
        if raw.lower() in {"нет", "-", "очистить"}:
            kwargs["event_date"] = ""
        else:
            parsed_d = life_vault_service._extract_event_date(raw)  # noqa: SLF001
            if not parsed_d:
                await message.answer("Укажи дату в формате <code>20.12.2026</code> или <code>2026-12-20</code>.", reply_markup=cancel_kb, parse_mode="HTML")
                return
            kwargs["event_date"] = parsed_d
    else:
        await state.clear()
        return

    updated = await repo.update_life_vault_item(db, int(user["id"]), iid, **kwargs)
    await state.clear()
    if not updated:
        await message.answer("Запись не найдена или нет прав автора.")
        return
    txt, kb = render_vault_card(updated, viewer_user_id=int(user["id"]), kind=kind, page=page)
    await message.answer(f"✅ Обновлено!\n\n{txt}", reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data and c.data.startswith("vault:del_ask:"))
async def vault_del_ask_cb(callback: types.CallbackQuery, db) -> None:
    parts = (callback.data or "").split(":")
    iid = _safe_int(parts[2], 0) if len(parts) > 2 else 0
    kind = parts[3] if len(parts) > 3 else "place"
    page = _safe_int(parts[4], 0) if len(parts) > 4 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    item = await repo.get_life_vault_item(db, int(user["id"]), iid)
    if not item or int(item["owner_id"]) != int(user["id"]):
        await callback.answer("Удалить может только автор записи.", show_alert=True)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Да, удалить", callback_data=f"vault:del_do:{iid}:{kind}:{page}"),
            InlineKeyboardButton(text="❌ Отмена", callback_data=f"vault:view:{iid}:{kind}:{page}"),
        ]
    ])
    ask_txt = f"🗑 <b>Удалить запись «{_h(item['title'])}»?</b>"
    if getattr(callback.message, "photo", None):
        await callback.message.answer(ask_txt, reply_markup=kb, parse_mode="HTML")
    else:
        await safe_edit(callback.message, ask_txt, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("vault:del_do:"))
async def vault_del_do_cb(callback: types.CallbackQuery, db) -> None:
    parts = (callback.data or "").split(":")
    iid = _safe_int(parts[2], 0) if len(parts) > 2 else 0
    kind = parts[3] if len(parts) > 3 else "place"
    page = _safe_int(parts[4], 0) if len(parts) > 4 else 0
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    existing = await repo.get_life_vault_item(db, int(user["id"]), iid)
    if existing and int(existing["owner_id"]) != int(user["id"]):
        await callback.answer("Удалить может только автор записи.", show_alert=True)
        return
    deleted = await repo.delete_life_vault_item(db, int(user["id"]), iid)
    txt, kb = await render_vault_list(db, user, kind=kind, page=page)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")
    await callback.answer("Удалено 🗑" if deleted else "Уже удалено")


@router.callback_query(lambda c: c.data == "vault:search")
async def vault_search_start_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    await state.set_state(VaultSearchState.waiting_input)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="vault:hub")]])
    await callback.message.answer(
        "🔍 Что найти в Памяти жизни? Напиши (например: <code>переходник</code>, <code>паспорт</code>, <code>подарок папе</code>).",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(VaultSearchState.waiting_input, lambda m: bool(m.text and not m.text.startswith("/")))
async def vault_search_input_msg(message: types.Message, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    raw = (message.text or "").strip()
    if raw.lower() in {"отмена", "назад"}:
        await state.clear()
        txt, kb = await render_vault_hub(db, user)
        await message.answer(txt, reply_markup=kb, parse_mode="HTML")
        return
    await state.clear()
    res = await life_vault_service.answer_vault_query(db, user, raw)
    bot = getattr(message, "bot", None)
    if res.get("top_file_id") and bot is not None and getattr(bot, "send_photo", None):
        try:
            await bot.send_photo(message.chat.id, photo=res["top_file_id"])
        except Exception:
            pass
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🧠 Память жизни", callback_data="vault:hub")]])
    await message.answer(res["text"], reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data == "vault:weekend")
async def vault_weekend_cb(callback: types.CallbackQuery, db) -> None:
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    data = await life_vault_service.build_couple_weekend_ideas(db, user)
    lines = [
        f"💑 <b>Досуг пары и свободные окна</b> (участников: {data['members_count']})\n",
        "🗓 <b>Ближайшие 4 дня:</b>",
        *data["windows"],
    ]
    if data["wishes"]:
        lines.append("\n🍿 <b>Идеи с общей полки:</b>")
        for w in data["wishes"][:6]:
            det = f" — {_h(w['details'])}" if w.get("details") else ""
            lines.append(f"• <b>{_h(w['title'])}</b>{det}")
    else:
        lines.append("\nПока нет сохранённых идей мест/фильмов — добавь через ➕!")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Идея досуга", callback_data="vault:add:couple_wish")],
        [InlineKeyboardButton(text="⬅️ Память жизни", callback_data="vault:hub")],
    ])
    await safe_edit(callback.message, "\n".join(lines), reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data == "vault:doctor")
async def vault_doctor_cb(callback: types.CallbackQuery, db) -> None:
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    data = await life_vault_service.build_doctor_prep_summary(db, user)
    lines = ["🩺 <b>Личная сводка к врачу</b> (строго приватная)\n"]
    if data["docs"]:
        lines.append("<b>📋 Анализы и документы:</b>")
        for d in data["docs"][:8]:
            dt_s = f" ({format_date_display(d['event_date'])})" if d.get("event_date") else ""
            det = f": {_h(d['details'][:140])}" if d.get("details") else ""
            lines.append(f"• <b>{_h(d['title'])}</b>{dt_s}{det}")
    else:
        lines.append("Анализов и выписок пока нет — сфоткай бланк и добавь сюда.")
    if data["notes"]:
        lines.append("\n<b>📓 Упоминания самочувствия из дневника:</b>")
        for n in data["notes"]:
            lines.append(f"• {format_date_display(n.get('entry_date') or '')}: {_h(str(n.get('user_text') or '')[:120])}")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Добавить анализ", callback_data="vault:add:health_doc")],
        [InlineKeyboardButton(text="⬅️ Память жизни", callback_data="vault:hub")],
    ])
    await safe_edit(callback.message, "\n".join(lines), reply_markup=kb, parse_mode="HTML")
    await callback.answer()
