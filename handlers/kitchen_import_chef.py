from __future__ import annotations

import asyncio
import io
from typing import Any, Dict, List, Optional, Tuple

from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from handlers.kitchen_common import (
    CartImportState,
    RecipeImportState,
    _CART_ALBUM_BUFFERS,
    _CART_ALBUM_DEBOUNCE_SEC,
    _WS_RE,
    _cancel_fsm_keyboard,
    _diet_label,
    _format_ing_line,
    _get_meal_profile,
    _h,
    _hub,
    _is_cancel_text,
    _safe_answer_callback,
    _safe_int,
    kitchen_main_keyboard,
)
from keyboards.common import main_menu_keyboard
from utils.pantry import format_quantity
from utils.profile import is_student_mode
from utils.sender import safe_edit
from utils.user import ensure_user


# --- HANDLERS: CART / RECEIPT IMPORT ---
def _merge_cart_previews(existing: Optional[Dict[str, Any]], incoming: Dict[str, Any]) -> Dict[str, Any]:
    """Объединить несколько распознанных скриншотов корзины/чека без дублей и повторного суммирования итога."""
    base = dict(existing or {})
    merged_items: List[Dict[str, Any]] = []
    seen_keys: set[tuple[str, float, str]] = set()
    for src in (base.get("items") or [], incoming.get("items") or []):
        for raw_it in src:
            if not isinstance(raw_it, dict):
                continue
            name = str(raw_it.get("name") or "").strip()
            if not name:
                continue
            try:
                amt = round(float(raw_it.get("amount") or 1.0), 2)
            except (TypeError, ValueError):
                amt = 1.0
            unit = str(raw_it.get("unit") or "шт").strip().lower()
            key = (_WS_RE.sub(" ", name.casefold().replace("ё", "е")), amt, unit)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            merged_items.append(dict(raw_it))

    prev_total = base.get("total_amount")
    new_total = incoming.get("total_amount")
    total_vals = [float(v) for v in (prev_total, new_total) if v is not None and float(v) > 0]
    merged_total = max(total_vals) if total_vals else None

    store = str(base.get("store") or incoming.get("store") or "").strip()
    prev_photos = int(base.get("photos_count") or (1 if base.get("items") else 0))
    inc_photos = int(incoming.get("photos_count") or (1 if (incoming.get("items") or incoming.get("ok") is not None) else 0))
    prev_failed = int(base.get("failed_photos") or 0)
    inc_failed = int(incoming.get("failed_photos") or (0 if incoming.get("ok") else 1))
    last_err = incoming.get("error") or base.get("error")

    return {
        "ok": bool(merged_items),
        "items": merged_items,
        "total_amount": merged_total,
        "store": store,
        "photos_count": max(1, prev_photos + inc_photos) if (prev_photos or inc_photos) else 0,
        "failed_photos": prev_failed + inc_failed,
        "used_llm": bool(base.get("used_llm") or incoming.get("used_llm")),
        "error": None if merged_items else last_err,
    }


async def _show_cart_preview(message: types.Message, state: FSMContext, parsed: dict) -> None:
    items = list(parsed.get("items") or [])
    if not parsed.get("ok") or not items:
        err = parsed.get("error") or ""
        hint = (
            "ИИ-распознавание фото сейчас недоступно — пришли позиции корзины текстом (каждый продукт с новой строки)."
            if err in {"llm_not_configured", "vision_parse_failed"}
            else "Не удалось найти продукты. Пришли скриншот корзины или список строками, например:\n<code>Тофу 300 г\nМолоко овсяное 1 л</code>"
        )
        await message.answer(hint, reply_markup=_cancel_fsm_keyboard(), parse_mode="HTML")
        return

    await state.set_state(CartImportState.confirm)
    await state.update_data(cart_preview=parsed)

    store = str(parsed.get("store") or "").strip()
    photos_cnt = int(parsed.get("photos_count") or 1)
    failed_cnt = int(parsed.get("failed_photos") or 0)
    ctx_parts = []
    if store:
        ctx_parts.append(_h(store))
    if photos_cnt > 1:
        ctx_parts.append(f"{photos_cnt} скрин.")
    ctx_note = f" ({', '.join(ctx_parts)})" if ctx_parts else ""
    header = f"🛒 <b>Разобрала корзину{ctx_note}: {len(items)} поз.</b>"
    lines = [header]
    for it in items[:25]:
        lines.append(f"• {_h(it['name'])} ({format_quantity(it['amount'], it['unit'])})")
    if len(items) > 25:
        lines.append(f"… и ещё {len(items) - 25} поз.")
    if failed_cnt > 0:
        lines.append(f"\n⚠️ Не удалось разобрать фото: {failed_cnt} (остальные сохранила).")

    total_amt = parsed.get("total_amount")
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text=f"🧊 Всё в холодильник ({len(items)} поз.)", callback_data="kitchen:cart_confirm:pantry")]
    ]
    if total_amt is not None and float(total_amt) > 0:
        amt_val = float(total_amt)
        lines.append(f"\n💸 Итого по чеку/корзине: <b>{amt_val:g} ₽</b>")
        rows.append([
            InlineKeyboardButton(
                text=f"🧊 В холодильник + 💸 Трата {amt_val:g} ₽",
                callback_data="kitchen:cart_confirm:both",
            )
        ])
    lines.append("\n<i>Если скринов было больше — просто докинь ещё фото сюда же.</i>")
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="kitchen:cancel_fsm")])
    await message.answer("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML")


async def cart_import_start(callback: types.CallbackQuery, state: FSMContext):
    await _safe_answer_callback(callback)
    await state.set_state(CartImportState.waiting_input)
    await callback.message.answer(
        "📥 <b>Импорт корзины / чека</b>\n\n"
        "Пришли <b>1 или сразу 3–4 скриншота</b> корзины/чека (например, ВкусВилл или Перекрёсток) — либо вставь <b>список покупок текстом</b>.\n"
        "Я сама склею все позиции без дублей, вычеркну их из покупок и положу в общий холодильник.",
        reply_markup=_cancel_fsm_keyboard(),
        parse_mode="HTML",
    )


async def _download_photo_bytes(message: types.Message) -> bytes:
    photo = message.photo[-1]
    buf = io.BytesIO()
    dl = await message.bot.download(photo, destination=buf)
    img_bytes = buf.getvalue()
    if not img_bytes and dl is not None:
        if hasattr(dl, "getvalue"):
            img_bytes = dl.getvalue()
        elif isinstance(dl, (bytes, bytearray)):
            img_bytes = bytes(dl)
    return img_bytes


async def _parse_cart_messages_batch(
    messages: List[types.Message],
    state: FSMContext,
    existing_preview: Optional[Dict[str, Any]] = None,
) -> None:
    caption = next((str(getattr(m, "caption", None) or "").strip() for m in messages if getattr(m, "caption", None)), "")
    blobs: List[bytes] = []
    for msg in messages:
        blobs.append(await _download_photo_bytes(msg))
    parsed_list = await asyncio.gather(
        *[
            _hub().kitchen_ai.parse_cart_input(
                raw_text=caption if idx == 0 else "",
                image_bytes=blob,
                image_mime="image/jpeg",
            )
            for idx, blob in enumerate(blobs)
        ]
    )
    acc = dict(existing_preview) if existing_preview else None
    for parsed in parsed_list:
        acc = _merge_cart_previews(acc, parsed)
    await _show_cart_preview(messages[-1], state, acc or {"ok": False, "items": [], "error": "no_items_found"})


async def handle_cart_photo_batch_from_chat(messages: List[types.Message], state: FSMContext) -> None:
    """Принять пачку скриншотов корзины напрямую из свободного чата и показать единое превью."""
    if not messages:
        return
    data = await state.get_data()
    cur_state = await state.get_state()
    existing = data.get("cart_preview") if cur_state == CartImportState.confirm.state else None
    await _parse_cart_messages_batch(messages, state, existing_preview=existing)


async def handle_cart_photo_from_chat(message: types.Message, state: FSMContext) -> None:
    """Принять одиночный или альбомный скриншот корзины из экрана импорта или свободного чата."""
    mgid = getattr(message, "media_group_id", None)
    if mgid:
        buf_key = f"{int(message.chat.id)}:{mgid}"
        buf = _CART_ALBUM_BUFFERS.get(buf_key)
        if buf is None:
            buf = {"messages": [message], "task": None}
            _CART_ALBUM_BUFFERS[buf_key] = buf

            async def _flush_album() -> None:
                try:
                    await asyncio.sleep(_CART_ALBUM_DEBOUNCE_SEC)
                finally:
                    entry = _CART_ALBUM_BUFFERS.pop(buf_key, None)
                if entry and entry.get("messages"):
                    await handle_cart_photo_batch_from_chat(list(entry["messages"]), state)

            buf["task"] = asyncio.create_task(_flush_album())
        else:
            buf["messages"].append(message)
        return

    data = await state.get_data()
    cur_state = await state.get_state()
    existing = data.get("cart_preview") if cur_state == CartImportState.confirm.state else None
    await _parse_cart_messages_batch([message], state, existing_preview=existing)


async def cart_import_photo(message: types.Message, state: FSMContext):
    await handle_cart_photo_from_chat(message, state)


async def cart_import_text(message: types.Message, state: FSMContext):
    if _is_cancel_text(message.text):
        await state.clear()
        await message.answer("Отменила.", reply_markup=main_menu_keyboard())
        return
    parsed = await _hub().kitchen_ai.parse_cart_input(raw_text=message.text or "")
    await _show_cart_preview(message, state, parsed)


async def cart_import_confirm(callback: types.CallbackQuery, state: FSMContext, db):
    await _safe_answer_callback(callback)
    parts = (callback.data or "").split(":")
    mode = parts[2] if len(parts) > 2 else "pantry"
    data = await state.get_data()
    preview = data.get("cart_preview") or {}
    items = list(preview.get("items") or [])
    if not items:
        await state.clear()
        await safe_edit(callback.message, "Корзина пуста или уже была добавлена.", reply_markup=kitchen_main_keyboard())
        return

    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    hid = await _hub().repo.get_or_create_household(db, int(user["id"]))
    members = await _hub().repo.list_household_members(db, hid)
    exp_scope = "household" if len(members) > 1 else "personal"
    total_amt = preview.get("total_amount") if mode == "both" else None
    res = await _hub().kitchen_ai.import_cart_items(
        db,
        user,
        items,
        total_amount=total_amt,
        expense_scope=exp_scope,
        sync_shopping=True,
    )
    await state.clear()

    added = res.get("added") or []
    synced = res.get("synced_shopping") or []
    actor_name = _h(user.get("name") or "Партнёр")
    if added:
        preview_names = ", ".join(_h(it["name"]) for it in added[:6])
        more = f" и ещё {len(added) - 6}" if len(added) > 6 else ""
        await _hub().household_service.notify_household_partners(
            getattr(callback, "bot", None),
            db,
            user,
            f"🛒 <b>{actor_name}</b> пополнил(а) общий холодильник (+{len(added)} поз.): {preview_names}{more}",
        )
    lines = [f"✅ <b>Перенесла в холодильник: {len(added)} поз.</b>"]
    for it in added[:12]:
        lines.append(f"• {_h(it['name'])} ({format_quantity(it['amount'], it['unit'])})")
    if len(added) > 12:
        lines.append(f"… и ещё {len(added) - 12} поз.")
    if synced:
        lines.append(f"\n🗑 Вычеркнула из списка покупок: {_h(', '.join(synced[:10]))}")
    if res.get("total_amount"):
        lines.append(f"💸 Записала трату: <b>{float(res['total_amount']):g} ₽</b> (продукты)")

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✨ Придумать блюдо из холодильника", callback_data="kitchen:ai_chef")],
        [
            InlineKeyboardButton(text="❄️ Мой холодильник", callback_data="kitchen:fridge"),
            InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main"),
        ],
    ])
    await safe_edit(callback.message, "\n".join(lines), reply_markup=kb, parse_mode="HTML")


# --- HANDLERS: AI CHEF ---
def _render_ai_recipes_list(
    recipes: list[dict],
    *,
    profile: str,
    slot_label: str,
    pantry_count: int,
    expiring_names: list[str],
    advice_summary: str = "",
) -> Tuple[str, InlineKeyboardMarkup]:
    lines = [
        f"✨ <b>ИИ-шеф: идеи на {_h(slot_label)}</b>",
        f"Питание: <b>{_diet_label(profile)}</b> • В холодильнике: {pantry_count} поз.",
    ]
    if advice_summary:
        lines.append(f"🔥 {_h(advice_summary)}")
    if expiring_names:
        lines.append(f"⏰ В первую очередь пускаем в дело: {_h(', '.join(expiring_names[:5]))}")
    lines.append("")

    rows: list[list[InlineKeyboardButton]] = []
    if recipes:
        lines.append(f"<i>Выбери 1 из {len(recipes)} вариантов — нажми на блюдо, чтобы открыть рецепт:</i>")
    for idx, rec in enumerate(recipes, 1):
        title = str(rec.get("title") or f"Блюдо {idx}")
        t_min = int(rec.get("time_minutes") or 20)
        desc = str(rec.get("desc") or "").strip()
        nutr = rec.get("nutrition") or {}
        nutr_str = (
            f" · ~{int(nutr['kcal'])} ккал (Б{float(nutr['protein_g']):g}/Ж{float(nutr['fat_g']):g}/У{float(nutr['carbs_g']):g})"
            if nutr.get("kcal")
            else ""
        )
        lines.append(f"<b>{idx}. {_h(title)}</b> · {t_min} мин{nutr_str}")
        if desc:
            lines.append(f"<i>{_h(desc)}</i>")
        rows.append([
            InlineKeyboardButton(
                text=f"👁 {idx}. {title[:32]}",
                callback_data=f"kitchen:ai_view:{idx - 1}",
            )
        ])

    rows.append([InlineKeyboardButton(text="🔄 Ещё варианты", callback_data="kitchen:ai_chef")])
    rows.append([
        InlineKeyboardButton(text="❄️ Холодильник", callback_data="kitchen:fridge"),
        InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def ai_chef_suggest(callback: types.CallbackQuery, state: FSMContext, db):
    await _safe_answer_callback(callback, "Подбираю идеи из холодильника...")
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    res = await _hub().kitchen_ai.generate_ai_recipes_from_pantry(db, user)
    if not res.get("ok") or not res.get("recipes"):
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🍳 Подбор из базы", callback_data="kitchen:quick_pick")],
            [InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main")],
        ])
        if res.get("error") == "daily_quota_exceeded":
            msg = (
                "На сегодня дневной лимит ИИ-запросов исчерпан — попробуй завтра или воспользуйся мгновенным подбором из базы рецептов."
            )
        else:
            msg = (
                "Не получилось связаться с ИИ-шефом прямо сейчас — можно воспользоваться мгновенным подбором из базы рецептов."
            )
        await safe_edit(callback.message, msg, reply_markup=kb)
        return

    advice_summary = str((res.get("daily_advice") or {}).get("summary_line") or "")
    await state.update_data(
        ai_recipes=res["recipes"],
        ai_chef_meta={
            "profile": res["meal_profile"],
            "slot_label": res["meal_slot_label"],
            "pantry_count": res["pantry_count"],
            "expiring_names": res["expiring_names"],
            "advice_summary": advice_summary,
        },
    )
    text, kb = _render_ai_recipes_list(
        res["recipes"],
        profile=res["meal_profile"],
        slot_label=res["meal_slot_label"],
        pantry_count=int(res["pantry_count"] or 0),
        expiring_names=list(res["expiring_names"] or []),
        advice_summary=advice_summary,
    )
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")


async def ai_chef_view_recipe(callback: types.CallbackQuery, state: FSMContext):
    await _safe_answer_callback(callback)
    parts = (callback.data or "").split(":")
    idx = _safe_int(parts[2], -1) if len(parts) > 2 else -1
    data = await state.get_data()
    recipes = list(data.get("ai_recipes") or [])
    if idx < 0 or idx >= len(recipes):
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✨ Подобрать заново", callback_data="kitchen:ai_chef")],
            [InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main")],
        ])
        await safe_edit(callback.message, "Эти варианты уже устарели — давай подберём свежие.", reply_markup=kb)
        return

    rec = recipes[idx]
    nutr = rec.get("nutrition") or _hub().fitness_nutrition.estimate_recipe_nutrition(rec)
    lines = [f"✨ <b>{_h(rec.get('title'))}</b>"]
    if rec.get("desc"):
        lines.append(_h(rec["desc"]))
    lines.append(f"\n⏱ {int(rec.get('time_minutes') or 20)} мин • 🍽 {int(rec.get('base_servings') or 2)} порц.")
    if nutr.get("kcal"):
        lines.append(
            f"🔥 ~<b>{nutr['kcal']} ккал</b> на 1 порцию "
            f"(Б {float(nutr['protein_g']):g}г / Ж {float(nutr['fat_g']):g}г / У {float(nutr['carbs_g']):g}г)"
        )
    lines.append("\n🧾 <b>Ингредиенты:</b>")
    for ing in rec.get("ingredients") or []:
        lines.append(_format_ing_line(ing.get("name", ""), float(ing.get("qty") or 1), str(ing.get("unit") or "")))
    lines.append("\n👩‍🍳 <b>Шаги:</b>")
    for s_idx, step in enumerate(rec.get("steps") or [], 1):
        lines.append(f"{s_idx}. {_h(step)}")

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🍳 Приготовить и в КБЖУ", callback_data=f"kitchen:ai_cook:{idx}")],
        [InlineKeyboardButton(text="⭐ В мои рецепты", callback_data=f"kitchen:ai_save:{idx}")],
        [
            InlineKeyboardButton(text="⬅️ К вариантам", callback_data="kitchen:ai_back"),
            InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main"),
        ],
    ])
    await safe_edit(callback.message, "\n".join(lines), reply_markup=kb, parse_mode="HTML")


async def ai_chef_cook_and_log(callback: types.CallbackQuery, state: FSMContext, db):
    """Сохранить рецепт ИИ-шефа, списать продукты и сразу записать 1 порцию в КБЖУ."""
    parts = (callback.data or "").split(":")
    idx = _safe_int(parts[2], -1) if len(parts) > 2 else -1
    data = await state.get_data()
    recipes = list(data.get("ai_recipes") or [])
    if idx < 0 or idx >= len(recipes):
        await _safe_answer_callback(callback, "Вариант не найден, сгенерируй заново.", show_alert=True)
        return

    rec = dict(recipes[idx])
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    saved = await _hub().repo.upsert_user_recipe(
        db,
        int(user["id"]),
        recipe_key=str(rec.get("saved_key") or "").strip() or None,
        title=str(rec.get("title") or "Рецепт"),
        desc=str(rec.get("desc") or ""),
        tags=list(rec.get("tags") or []),
        base_servings=int(rec.get("base_servings") or 2),
        time_minutes=int(rec.get("time_minutes") or 20),
        ingredients=list(rec.get("ingredients") or []),
        steps=list(rec.get("steps") or []),
        nutrition=rec.get("nutrition") if isinstance(rec.get("nutrition"), dict) else None,
        source="ai_chef",
        source_label="ИИ-шеф",
    )
    rid = str(saved.get("id") or "")
    rec["saved_key"] = rid
    recipes[idx] = rec
    await state.update_data(ai_recipes=recipes)

    now_utc = _hub().utc_now()
    cook_res = await _hub().kitchen_ai.commit_cooked_recipe(
        db, user, rid, servings=int(saved.get("base_servings") or 2), now_utc=now_utc
    )
    per_serv = (
        cook_res.get("nutrition_per_serving")
        or saved.get("nutrition")
        or _hub().fitness_nutrition.estimate_recipe_nutrition(saved)
    )
    local_date = local_date_str(now_utc, user.get("timezone") or "UTC")
    kcal = round(float(per_serv.get("kcal") or 0))
    p_g = round(float(per_serv.get("protein_g") or 0), 1)
    f_g = round(float(per_serv.get("fat_g") or 0), 1)
    c_g = round(float(per_serv.get("carbs_g") or 0), 1)
    await _hub().repo.add_meal_log(
        db,
        int(user["id"]),
        local_date,
        str(saved.get("title") or "Блюдо"),
        recipe_id=rid,
        servings=1.0,
        kcal=kcal,
        protein_g=p_g,
        fat_g=f_g,
        carbs_g=c_g,
        source="recipe",
    )
    from services import pulse_service

    pulse_extra = await pulse_service.close_open_food_pulse_slot(db, user, "", now_utc=now_utc)
    lines = [
        f"✨🍳 <b>{_h(saved.get('title'))}</b> — сохранено, продукты списаны!",
        f"🔥 Записано в КБЖУ (1 порц.): <b>{kcal} ккал</b> (Б {p_g:g}г / Ж {f_g:g}г / У {c_g:g}г)",
    ]
    deducted = cook_res.get("deducted") or []
    if deducted:
        ded_str = ", ".join(f"{_h(d['name'])} (ост. {format_quantity(d['remaining'], d['unit'])})" for d in deducted[:4])
        lines.append(f"❄️ Списано: {ded_str}")
    closed_slot = cook_res.get("pulse_closed") or (pulse_extra.get("slot") if pulse_extra else None)
    if closed_slot:
        slot_ru = {"breakfast": "Завтрак", "lunch": "Обед", "dinner": "Ужин"}.get(str(closed_slot), "Еда")
        lines.append(f"💓 Чек-ин Пульса «{slot_ru}» закрыт.")

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today"),
            InlineKeyboardButton(text="❄️ Холодильник", callback_data="kitchen:fridge"),
        ],
        [
            InlineKeyboardButton(text="⬅️ К вариантам", callback_data="kitchen:ai_back"),
            InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main"),
        ],
    ])
    await safe_edit(callback.message, "\n".join(lines), reply_markup=kb, parse_mode="HTML")
    await _safe_answer_callback(callback, "Приготовлено и записано в КБЖУ! 🍽")


async def ai_chef_save_recipe(callback: types.CallbackQuery, state: FSMContext, db):
    parts = (callback.data or "").split(":")
    idx = _safe_int(parts[2], -1) if len(parts) > 2 else -1
    data = await state.get_data()
    recipes = list(data.get("ai_recipes") or [])
    if idx < 0 or idx >= len(recipes):
        await _safe_answer_callback(callback, "Вариант не найден, сгенерируй заново.", show_alert=True)
        return

    rec = dict(recipes[idx])
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    saved = await _hub().repo.upsert_user_recipe(
        db,
        int(user["id"]),
        recipe_key=str(rec.get("saved_key") or "").strip() or None,
        title=str(rec.get("title") or "Рецепт"),
        desc=str(rec.get("desc") or ""),
        tags=list(rec.get("tags") or []),
        base_servings=int(rec.get("base_servings") or 2),
        time_minutes=int(rec.get("time_minutes") or 20),
        ingredients=list(rec.get("ingredients") or []),
        steps=list(rec.get("steps") or []),
        nutrition=rec.get("nutrition") if isinstance(rec.get("nutrition"), dict) else None,
        source="ai_chef",
        source_label="ИИ-шеф",
    )
    rec["saved_key"] = saved.get("id")
    recipes[idx] = rec
    await state.update_data(ai_recipes=recipes)

    await _safe_answer_callback(callback, "Сохранила в «Мои рецепты» ⭐")
    rid = str(saved.get("id") or "")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🍳 Приготовить / списать продукты", callback_data=f"kitchen:cook_view:{rid}:2:mine:0")],
        [
            InlineKeyboardButton(text="⭐ Мои рецепты", callback_data="kitchen:recipes_cat:mine:0"),
            InlineKeyboardButton(text="⬅️ К вариантам", callback_data="kitchen:ai_back"),
        ],
    ])
    await safe_edit(
        callback.message,
        f"⭐ Рецепт <b>«{_h(saved.get('title'))}»</b> сохранён в <b>«Мои рецепты»</b>.\n"
        "Теперь он участвует и в подборе блюд, и его можно сразу приготовить со списанием продуктов.",
        reply_markup=kb,
        parse_mode="HTML",
    )


async def ai_chef_back(callback: types.CallbackQuery, state: FSMContext, db):
    await _safe_answer_callback(callback)
    data = await state.get_data()
    recipes = list(data.get("ai_recipes") or [])
    if not recipes:
        await ai_chef_suggest(callback, state, db)
        return
    meta = data.get("ai_chef_meta") or {}
    text, kb = _render_ai_recipes_list(
        recipes,
        profile=str(meta.get("profile") or "omnivore"),
        slot_label=str(meta.get("slot_label") or "блюдо"),
        pantry_count=int(meta.get("pantry_count") or 0),
        expiring_names=list(meta.get("expiring_names") or []),
        advice_summary=str(meta.get("advice_summary") or ""),
    )
    await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")


# --- HANDLERS: RECIPE IMPORT (PHOTO / URL / TEXT) ---
_RECIPE_IMPORT_PROMPT = (
    "📥 <b>Импорт рецепта в общую книгу</b>\n\n"
    "Пришли <b>любой вариант</b>:\n"
    "• <b>Фото</b> страницы кулинарной книги или скриншот рецепта;\n"
    "• <b>Ссылку</b> (<code>https://...</code>) на рецепт;\n"
    "• <b>Текст</b> рецепта (название, ингредиенты, шаги).\n\n"
    "Я разберу граммовки, посчитаю КБЖУ и сохраню в «Мои рецепты»."
)


async def addrecipe_cmd(message: types.Message, state: FSMContext, db):
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    if is_student_mode(user):
        await message.answer("Импорт рецептов доступен во взрослом режиме HiDL.")
        return
    await state.set_state(RecipeImportState.waiting_input)
    await message.answer(_RECIPE_IMPORT_PROMPT, reply_markup=_cancel_fsm_keyboard(), parse_mode="HTML")


async def recipe_import_start(callback: types.CallbackQuery, state: FSMContext, db):
    await _safe_answer_callback(callback)
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if is_student_mode(user):
        await callback.message.answer("Импорт рецептов доступен во взрослом режиме HiDL.")
        return
    await state.set_state(RecipeImportState.waiting_input)
    await callback.message.answer(_RECIPE_IMPORT_PROMPT, reply_markup=_cancel_fsm_keyboard(), parse_mode="HTML")


async def _show_recipe_import_preview(message: types.Message, state: FSMContext, parsed: dict) -> None:
    rec = parsed.get("recipe") if parsed.get("ok") else None
    if not rec:
        err = str(parsed.get("error") or "")
        if err == "llm_not_configured":
            hint = "ИИ-распознавание фото сейчас недоступно — пришли рецепт текстом или ссылкой на сайт с рецептом."
        elif err == "unsafe_url":
            hint = "Эта ссылка не подходит (принимаются только внешние публичные http/https страницы)."
        elif err == "fetch_failed":
            hint = "Не удалось открыть страницу по ссылке — скопируй текст рецепта сюда, и я разберу его."
        else:
            hint = (
                "Не получилось разобрать рецепт. Пришли название, ингредиенты и шаги с новой строки, "
                "ссылку на сайт или чёткое фото страницы."
            )
        await message.answer(hint, reply_markup=_cancel_fsm_keyboard())
        return

    src = str(parsed.get("source") or "text_import")
    src_lbl = str(parsed.get("source_label") or "Импорт")
    await state.set_state(RecipeImportState.confirm)
    await state.update_data(imported_recipe=rec, import_source=src, import_source_label=src_lbl)

    nutr = rec.get("nutrition") or _hub().fitness_nutrition.estimate_recipe_nutrition(rec)
    lines = [
        f"📥 <b>Проверь рецепт</b> ({_h(src_lbl)})",
        f"\n<b>{_h(rec.get('title'))}</b>",
    ]
    if rec.get("desc"):
        lines.append(f"<i>{_h(rec['desc'])}</i>")
    lines.append(
        f"⏱ {int(rec.get('time_minutes') or 20)} мин • 🍽 {int(rec.get('base_servings') or 2)} порц."
    )
    if nutr.get("kcal"):
        lines.append(
            f"🔥 ~<b>{int(nutr['kcal'])} ккал</b> на 1 порцию "
            f"(Б {float(nutr['protein_g']):g}г / Ж {float(nutr['fat_g']):g}г / У {float(nutr['carbs_g']):g}г)"
        )
    lines.append("\n🧾 <b>Ингредиенты:</b>")
    ings = list(rec.get("ingredients") or [])
    for ing in ings[:20]:
        lines.append(_format_ing_line(ing.get("name", ""), float(ing.get("qty") or 1), str(ing.get("unit") or "")))
    if len(ings) > 20:
        lines.append(f"… и ещё {len(ings) - 20}")

    lines.append("\n👩‍🍳 <b>Шаги:</b>")
    steps = list(rec.get("steps") or [])
    for idx, step in enumerate(steps[:10], 1):
        lines.append(f"{idx}. {_h(step)}")
    if len(steps) > 10:
        lines.append("…")

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Сохранить в «Мои рецепты»", callback_data="kitchen:recipe_import_save")],
        [
            InlineKeyboardButton(text="🔄 Прислать другой", callback_data="kitchen:recipe_import"),
            InlineKeyboardButton(text="❌ Отмена", callback_data="kitchen:cancel_fsm"),
        ],
    ])
    await message.answer("\n".join(lines)[:4000], reply_markup=kb, parse_mode="HTML")


async def recipe_import_photo(message: types.Message, state: FSMContext, db):
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    profile = await _get_meal_profile(db, user["id"])
    img_bytes = await _download_photo_bytes(message)
    parsed = await _hub().kitchen_ai.parse_recipe_from_input(
        raw_text=message.caption or "",
        image_bytes=img_bytes,
        image_mime="image/jpeg",
        profile=profile,
    )
    await _show_recipe_import_preview(message, state, parsed)


async def recipe_import_text(message: types.Message, state: FSMContext, db):
    if _is_cancel_text(message.text):
        await state.clear()
        await message.answer("Отменила.", reply_markup=main_menu_keyboard())
        return
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    profile = await _get_meal_profile(db, user["id"])
    parsed = await _hub().kitchen_ai.parse_recipe_from_input(
        raw_text=message.text or "",
        profile=profile,
    )
    await _show_recipe_import_preview(message, state, parsed)


async def recipe_import_save(callback: types.CallbackQuery, state: FSMContext, db):
    data = await state.get_data()
    rec = data.get("imported_recipe")
    if not isinstance(rec, dict):
        await state.clear()
        await _safe_answer_callback(callback, "Рецепт не найден или уже сохранён.", show_alert=True)
        await safe_edit(callback.message, "Пришли рецепт заново, чтобы сохранить его.", reply_markup=kitchen_main_keyboard())
        return

    src = str(data.get("import_source") or rec.get("source") or "text_import")
    src_lbl = str(data.get("import_source_label") or "Импорт")
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    saved = await _hub().repo.upsert_user_recipe(
        db,
        int(user["id"]),
        title=str(rec.get("title") or "Рецепт"),
        desc=str(rec.get("desc") or ""),
        tags=list(rec.get("tags") or []),
        base_servings=int(rec.get("base_servings") or 2),
        time_minutes=int(rec.get("time_minutes") or 20),
        ingredients=list(rec.get("ingredients") or []),
        steps=list(rec.get("steps") or []),
        nutrition=rec.get("nutrition") if isinstance(rec.get("nutrition"), dict) else None,
        source=src,
        source_label=src_lbl,
    )
    await state.clear()
    await _safe_answer_callback(callback, "Сохранила в «Мои рецепты» ⭐")

    actor_name = _h(user.get("name") or "Партнёр")
    await _hub().household_service.notify_household_partners(
        getattr(callback, "bot", None),
        db,
        user,
        f"📖 <b>{actor_name}</b> добавил(а) рецепт в общую книгу: <b>{_h(saved.get('title'))}</b>",
    )

    rid = str(saved.get("id") or "")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🍳 Открыть / приготовить", callback_data=f"kitchen:cook_view:{rid}:2:mine:0")],
        [
            InlineKeyboardButton(text="⭐ Мои рецепты", callback_data="kitchen:recipes_cat:mine:0"),
            InlineKeyboardButton(text="📥 Ещё рецепт", callback_data="kitchen:recipe_import"),
        ],
        [InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main")],
    ])
    await safe_edit(
        callback.message,
        f"⭐ Рецепт <b>«{_h(saved.get('title'))}»</b> сохранён в общую книгу <b>«Мои рецепты»</b>!\n"
        "Теперь он доступен вам обоим, участвует в подборе и меню на 3–4 дня.",
        reply_markup=kb,
        parse_mode="HTML",
    )
