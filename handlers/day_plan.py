import datetime
import html
import logging
from typing import Dict, List, Tuple

from aiogram import Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from db import repositories as repo
from keyboards.common import main_menu_keyboard
from services import day_agent_service
from utils.time import local_date_str, utc_now
from utils.menu_match import match_menu_label
from utils.sender import safe_edit
from utils.user import ensure_user
from utils.rows import rows_to_dicts
from utils.profile import is_karma_enabled, is_student_mode


router = Router()
logger = logging.getLogger(__name__)


class DayPlanState(StatesGroup):
    important = State()
    extra = State()
    morning_add = State()
    rename_item = State()


def _split_items(text: str) -> List[str]:
    raw = text.replace(";", "\n")
    parts: List[str] = []
    for line in raw.splitlines():
        for piece in line.split(","):
            piece = piece.strip()
            if piece:
                parts.append(piece)
    return parts


def _plan_item_line(item: dict) -> str:
    icon = "✅" if item.get("done") else "⬜️"
    title = html.escape(str(item.get("title") or ""))
    kind = " (важное)" if item.get("is_important") else ""
    if str(item.get("external_key") or "").startswith("desk:"):
        url = str(item.get("external_url") or "")
        title = f"🎓 Desk · {title}"
        if url.startswith(("https://", "http://")):
            title = f'<a href="{html.escape(url, quote=True)}">{title}</a>'
    return f"{icon} {title}{kind}"


async def _save_plan(db, user_id: int, plan_date: str, important: List[str], extra: List[str]) -> None:
    items: List[Dict] = []
    for title in important:
        items.append({"title": title, "category": "work", "is_important": True})
    for title in extra:
        items.append({"title": title, "category": "misc", "is_important": False})
    await repo.upsert_day_plan(db, user_id, plan_date, items)
    await day_agent_service.invalidate_planned_day_blocks(db, user_id, plan_date)
    logger.info(
        "day_plan.saved",
        extra={"user_id": user_id, "plan_date": plan_date, "important_cnt": len(important), "extra_cnt": len(extra)},
    )


@router.message(lambda m: match_menu_label(m.text, {"план на день"}))
async def show_day_plan_list_msg(message: types.Message, state: FSMContext, db) -> None:
    """Открыть список задач плана на сегодня с адаптивной кнопки меню."""
    await state.clear()
    user = await ensure_user(db, message.from_user.id, message.from_user.full_name)
    local_date = local_date_str(utc_now(), user["timezone"])
    await repo.sync_overdue_day_plan_items(db, user["id"], local_date)
    items = rows_to_dicts(await repo.list_day_plan_items(db, user["id"], local_date))
    text, kb = _render_day_plan_list_view(items, page=0)
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.message(Command("plan_tomorrow"))
async def plan_tomorrow(message: types.Message, state: FSMContext, db) -> None:
    """Вечернее планирование завтрашнего дня."""
    user = await ensure_user(db, message.from_user.id, message.from_user.full_name)
    now_utc = utc_now()
    local_today = local_date_str(now_utc, user["timezone"])
    today_date = datetime.date.fromisoformat(local_today)
    tomorrow = (today_date + datetime.timedelta(days=1)).isoformat()
    await state.update_data(plan_date=tomorrow)
    await state.set_state(DayPlanState.important)
    await message.answer(
        "Давай придумаем завтрашний день.\n"
        "Напиши 1–3 самых важных дела, которые точно хочешь успеть. "
        "Это не жёсткий список, а ориентир. Утром мы сможем что‑то убрать или добавить.\n"
        "Можно через запятую или с новой строки. Если ничего не приходит в голову — напиши «нет».",
        reply_markup=main_menu_keyboard(user),
    )


@router.message(DayPlanState.important)
async def plan_tomorrow_important(message: types.Message, state: FSMContext, db) -> None:
    text = (message.text or "").strip().lower()
    important: List[str] = []
    if text not in ("нет", "ничего", "no"):
        important = _split_items(message.text or "")
    await state.update_data(important=important)
    await state.set_state(DayPlanState.extra)
    user = await ensure_user(db, message.from_user.id, message.from_user.full_name)
    prompt = ("Есть ли ещё учебное или личное дело? Напиши 1–3 пункта или «нет»." if is_student_mode(user)
              else "Теперь давай чуть по жизни.\nЕсть ли что-то по дому, здоровью или для себя? Напиши 1–3 дела или «нет», если ничего добавлять не хочешь.")
    await message.answer(prompt, reply_markup=main_menu_keyboard(user))


@router.message(DayPlanState.extra)
async def plan_tomorrow_extra(message: types.Message, state: FSMContext, db) -> None:
    data = await state.get_data()
    plan_date = data.get("plan_date")
    important: List[str] = data.get("important", [])
    text = (message.text or "").strip().lower()
    extra: List[str] = []
    if text not in ("нет", "ничего", "no"):
        extra = _split_items(message.text or "")
    user = await ensure_user(db, message.from_user.id, message.from_user.full_name)
    await _save_plan(db, user["id"], plan_date, important, extra)
    
    # Award points for planning
    await repo.add_points(db, user["id"], 1, local_date=local_date_str(utc_now(), user["timezone"]))
    
    await state.clear()
    lines = ["Завтра для тебя главное:"]
    if important:
        for title in important:
            lines.append(f"• {title}")
    else:
        lines.append("• без жёстких обязательных дел.")
    if extra:
        lines.append("\nДополнительно по жизни:")
        for title in extra:
            lines.append(f"• {title}")
    lines.append("\nОстальное — бонус. Утром я напомню про этот план (+1 💎 за планирование).")
    if is_student_mode(user):
        lines = [line.replace("Дополнительно по жизни:", "Дополнительно:") for line in lines]
        lines = [line.replace(" (+1 💎 за планирование)", "") for line in lines]
    await message.answer("\n".join(lines), reply_markup=main_menu_keyboard(user))


def _render_day_plan_list_view(items: List[Dict], page: int = 0) -> tuple[str, types.InlineKeyboardMarkup]:
    items_per_page = 15
    total_items = len(items)
    total_pages = (total_items + items_per_page - 1) // items_per_page if total_items > 0 else 1
    page = max(0, min(page, total_pages - 1))
    start_idx = page * items_per_page
    page_items = items[start_idx : start_idx + items_per_page]

    lines = ["<b>🎯 План на день — детали:</b>"]
    if not items:
        lines.append("Пока пусто.")
    else:
        for item in items:
            lines.append(_plan_item_line(item))
        if any(not item.get("done") for item in items):
            lines.append("\n<i>Долгосрочное (не на сегодня) перенеси в «⏳ На потом» — сохранится в «💡 Идеи и на потом».</i>")

    kb_rows = []
    for item in page_items:
        if not item.get("done"):
            title = (item.get("title") or "")[:30]
            kb_rows.append([
                types.InlineKeyboardButton(
                    text=f"✅ {title}",
                    callback_data=f"dplan:done:{item.get('id')}:list:{page}",
                )
            ])

    if total_pages > 1:
        pagination_row = []
        if page > 0:
            pagination_row.append(
                types.InlineKeyboardButton(text="⬅️ Пред", callback_data=f"dplan:list:{page - 1}")
            )
        pagination_row.append(
            types.InlineKeyboardButton(text=f"📄 {page + 1}/{total_pages}", callback_data="dplan:noop")
        )
        if page < total_pages - 1:
            pagination_row.append(
                types.InlineKeyboardButton(text="След ➡️", callback_data=f"dplan:list:{page + 1}")
            )
        kb_rows.append(pagination_row)

    kb_rows.append([
        types.InlineKeyboardButton(text="➕ Добавить", callback_data="dplan:add"),
        types.InlineKeyboardButton(text="✏️ Переименовать", callback_data="dplan:renmenu"),
    ])
    kb_rows.append([
        types.InlineKeyboardButton(text="⏳ На потом", callback_data="dplan:defermenu"),
        types.InlineKeyboardButton(text="🗑 Удалить", callback_data="dplan:delmenu"),
    ])
    kb_rows.append([
        types.InlineKeyboardButton(text="💡 Идеи и на потом", callback_data="diary:tab:idea"),
        types.InlineKeyboardButton(text="⬅️ Назад", callback_data="today:menu"),
    ])
    return "\n".join(lines), types.InlineKeyboardMarkup(inline_keyboard=kb_rows)


@router.callback_query(lambda c: c.data and c.data.startswith("dplan:"))
async def day_plan_callbacks(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    """Обработка утреннего пинга плана дня: всё ок / удалить / добавить."""
    parts = callback.data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    now_utc = utc_now()
    local_date = local_date_str(now_utc, user["timezone"])
    await repo.sync_overdue_day_plan_items(db, user["id"], local_date)
    items_rows = await repo.list_day_plan_items(db, user["id"], local_date)
    items = rows_to_dicts(items_rows)
    
    if action == "list":
        page = 0
        if len(parts) > 2:
            try:
                page = int(parts[2])
            except ValueError:
                page = 0
        text, kb = _render_day_plan_list_view(items, page=page)
        await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
        await callback.answer()
        return
    
    if action == "noop":
        # Игнорируем клик на индикатор страниц
        await callback.answer()
        return

    if action == "hide":
        await callback.message.delete()
        await callback.answer()
        return

    if action == "ok":
        # помечаем важные пункты как «синхронизированные» с сегодняшним днём
        important_ids = [it["id"] for it in items if it.get("is_important")]
        if important_ids:
            await repo.mark_day_plan_items_synced(db, important_ids)
            logger.info(
                "day_plan.synced_to_today",
                extra={"user_id": user["id"], "date": local_date, "count": len(important_ids)},
            )
        await callback.answer("Ок, держу твой план в голове.")
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        return
    if action == "defermenu":
        open_items = [it for it in items if not it.get("done")]
        if not open_items:
            await callback.answer("Открытых дел в плане нет.", show_alert=True)
            return
        kb_rows = [
            [types.InlineKeyboardButton(text=f"⏳ {it['title'][:30]}", callback_data=f"dplan:defer:{it['id']}")]
            for it in open_items
        ]
        kb_rows.append([types.InlineKeyboardButton(text="⬅️ Отмена", callback_data="dplan:list")])
        await safe_edit(
            callback.message,
            "⏳ <b>Перенести на потом</b>\n"
            "Выбери дело — уберу из сегодняшнего списка и сохраню в «💡 Идеи и на потом» (сможешь вернуть в 1 тап).",
            reply_markup=types.InlineKeyboardMarkup(inline_keyboard=kb_rows),
            parse_mode="HTML",
        )
        await callback.answer()
        return
    if action == "defer" and len(parts) > 2:
        try:
            item_id = int(parts[2])
        except ValueError:
            await callback.answer()
            return
        uid = int(user["id"])
        item = await repo.get_day_plan_item(db, uid, item_id)
        if not item:
            await callback.answer("Дело уже убрано.", show_alert=True)
            return
        title = str(item.get("title") or "").strip() or "Отложенное дело"
        await repo.create_journal_entry(
            db,
            user_id=uid,
            entry_type="idea",
            entry_date=local_date,
            source="chat",
            user_text=title,
            title=title,
            model_note="Отложено из плана дня",
            tags=["backlog"],
        )
        await repo.delete_day_plan_item(db, uid, item_id)
        await day_agent_service.sync_removed_day_plan_item(db, uid, item_id, local_date)
        items = rows_to_dicts(await repo.list_day_plan_items(db, uid, local_date))
        text, kb = _render_day_plan_list_view(items, page=0)
        await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
        await callback.answer("Перенесла в 💡 Идеи и на потом ⏳")
        return
    if action == "renmenu":
        if not items:
            await callback.answer("План на сегодня пуст.", show_alert=True)
            return
        kb_rows = [
            [types.InlineKeyboardButton(text=f"✏️ {it['title'][:30]}", callback_data=f"dplan:ren:{it['id']}")]
            for it in items
        ]
        kb_rows.append([types.InlineKeyboardButton(text="⬅️ Отмена", callback_data="dplan:list")])
        await safe_edit(
            callback.message,
            "Выбери задачу, которую хочешь переименовать:",
            reply_markup=types.InlineKeyboardMarkup(inline_keyboard=kb_rows),
        )
        await callback.answer()
        return
    if action == "ren" and len(parts) > 2:
        try:
            item_id = int(parts[2])
        except ValueError:
            await callback.answer()
            return
        uid = int(user["id"])
        item = await repo.get_day_plan_item(db, uid, item_id)
        if not item:
            await callback.answer("Задача не найдена.", show_alert=True)
            return
        await state.set_state(DayPlanState.rename_item)
        await state.update_data(rename_item_id=item_id)
        await callback.message.answer(
            f"Напиши новое название для задачи:\n<i>{html.escape(str(item.get('title') or ''))}</i>",
            parse_mode="HTML",
            reply_markup=main_menu_keyboard(user),
        )
        await callback.answer()
        return
    if action == "delmenu":
        if not items:
            await callback.answer("План на сегодня пуст.", show_alert=True)
            return
        kb_rows = [
            [types.InlineKeyboardButton(text=it["title"][:32], callback_data=f"dplan:del:{it['id']}")]
            for it in items
        ]
        # button to return to list
        kb_rows.append([types.InlineKeyboardButton(text="⬅️ Отмена", callback_data="dplan:list")])
        kb = types.InlineKeyboardMarkup(inline_keyboard=kb_rows)
        # Edit text
        await callback.message.edit_text("Что убираем? Это нормально, планы меняются.", reply_markup=kb)
        await callback.answer()
        return
    if action == "add":
        await state.set_state(DayPlanState.morning_add)
        # For 'add', we usually need user input, so sending a new message is safer/easier
        # Or we can edit the text to prompt, but then we need to handle the message response to delete/update it.
        # Let's keep sending new message for input to avoid FSM confusion with old messages.
        await callback.message.answer(
            "Напиши одно дело, которое хочешь добавить к сегодняшнему плану.",
            reply_markup=main_menu_keyboard(user),
        )
        await callback.answer()
        return
    if action == "done" and len(parts) > 2:
        # отметка пункта плана как выполненного
        # Формат: dplan:done:ID или dplan:done:ID:list:PAGE
        try:
            item_id = int(parts[2])
        except ValueError:
            await callback.answer()
            return
        
        # Определяем откуда вызвано (list/today) и текущую страницу
        from_list = len(parts) > 3 and parts[3] == "list"
        page = 0
        if from_list and len(parts) > 4:
            try:
                page = int(parts[4])
            except ValueError:
                page = 0
        
        uid = int(user["id"])
        item = await repo.get_day_plan_item(db, uid, item_id)
        if not item:
            await callback.answer("Задача не найдена или уже удалена.", show_alert=True)
            return
        was_done = bool(item.get("done"))
        await repo.mark_day_plan_item_done(db, item_id, True, user_id=uid)
        await day_agent_service.sync_removed_day_plan_item(db, uid, item_id, local_date)
        # важные дела дают больше очков (начисляем один раз)
        base_points = (3 if item.get("is_important") else 1) if not was_done else 0
        if base_points:
            await repo.add_points(db, uid, base_points, local_date=local_date)
        logger.info(
            "day_plan.done",
            extra={"user_id": uid, "date": local_date, "item_id": item_id, "points": base_points},
        )
        await callback.answer("Отметила дело из плана.")
        
        # SMART REFRESH
        if from_list:
            items = rows_to_dicts(await repo.list_day_plan_items(db, uid, local_date))
            text, kb = _render_day_plan_list_view(items, page=page)
            await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
        else:
            # Refresh /today dashboard
            from utils.today import render_today
            text, kb = await render_today(db, user)
            await safe_edit(callback.message, text, reply_markup=kb or main_menu_keyboard(user), parse_mode="HTML")
        return
    if action == "del" and len(parts) > 2:
        try:
            item_id = int(parts[2])
        except ValueError:
            await callback.answer()
            return
        uid = int(user["id"])
        item = await repo.get_day_plan_item(db, uid, item_id)
        if not item:
            await callback.answer("Задача не найдена или уже удалена.", show_alert=True)
            return
        await repo.delete_day_plan_item(db, uid, item_id)
        await day_agent_service.sync_removed_day_plan_item(db, uid, item_id, local_date)
        items = rows_to_dicts(await repo.list_day_plan_items(db, uid, local_date))
        text, kb = _render_day_plan_list_view(items, page=0)
        await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
        await callback.answer("Убрала из плана.")
        return
    if action == "unstick" and len(parts) > 2:
        try:
            item_id = int(parts[2])
        except ValueError:
            await callback.answer()
            return
        cur = await db.execute(
            "SELECT id, title FROM day_plan_items WHERE id = ? AND user_id = ?",
            (item_id, int(user["id"])),
        )
        row = await cur.fetchone()
        if not row:
            await callback.answer("Задача уже закрыта или удалена.", show_alert=True)
            return
        from services import antiparalysis_service

        steps = antiparalysis_service.suggest_unstick_steps(str(row["title"] or ""))
        step_lines = "\n".join(f"{idx}. {html.escape(s)}" for idx, s in enumerate(steps, 1))
        kb = types.InlineKeyboardMarkup(inline_keyboard=[
            [
                types.InlineKeyboardButton(text="⏱ Старт 5 мин", callback_data="cafe:duration:5"),
                types.InlineKeyboardButton(text="✅ Уже сделал", callback_data=f"dplan:done:{item_id}"),
            ],
            [
                types.InlineKeyboardButton(text="⏳ В идеи на потом", callback_data=f"dplan:to_idea:{item_id}"),
                types.InlineKeyboardButton(text="🗑 Выкинуть", callback_data=f"dplan:del:{item_id}"),
            ],
        ])
        await callback.message.answer(
            f"🧩 <b>Разбор висяка:</b> {html.escape(str(row['title']))}\n\n"
            f"Не пытайся сделать всё идеально. Начни с одного шага:\n{step_lines}",
            reply_markup=kb,
            parse_mode="HTML",
        )
        await callback.answer()
        return
    if action == "to_idea" and len(parts) > 2:
        try:
            item_id = int(parts[2])
        except ValueError:
            await callback.answer()
            return
        cur = await db.execute(
            "SELECT id, title FROM day_plan_items WHERE id = ? AND user_id = ?",
            (item_id, int(user["id"])),
        )
        row = await cur.fetchone()
        if not row:
            await callback.answer("Задача уже перенесена или удалена.", show_alert=True)
            return
        title_s = str(row["title"] or "")
        await repo.create_journal_entry(
            db,
            user_id=int(user["id"]),
            entry_type="idea",
            entry_date=local_date,
            source="day_plan",
            user_text=title_s,
            title=title_s[:80],
        )
        await repo.delete_day_plan_item(db, int(user["id"]), item_id)
        await day_agent_service.sync_removed_day_plan_item(db, int(user["id"]), item_id, local_date)
        await safe_edit(
            callback.message,
            f"⏳ Перенесла «{html.escape(title_s)}» в Идеи на потом — голова свободна!",
            reply_markup=None,
            parse_mode="HTML",
        )
        await callback.answer("Перенесено в Идеи 💡")
        return
    if action == "stale_triage":
        page_idx = 0
        if len(parts) > 2:
            try:
                page_idx = int(parts[2])
            except ValueError:
                page_idx = 0
        text, kb = await _build_stale_triage_payload(db, user, page_idx)
        await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
        await callback.answer()
        return
    if action in {"stale_done", "stale_idea", "stale_del"} and len(parts) > 2:
        try:
            item_id = int(parts[2])
        except ValueError:
            await callback.answer()
            return
        page_idx = 0
        if len(parts) > 3:
            try:
                page_idx = int(parts[3])
            except ValueError:
                page_idx = 0
        uid = int(user["id"])
        item = await repo.get_day_plan_item(db, uid, item_id)
        if not item:
            await callback.answer("Задача не найдена или уже закрыта.", show_alert=True)
            text, kb = await _build_stale_triage_payload(db, user, page_idx)
            await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
            return
        title_s = str(item.get("title") or "")
        if action == "stale_done":
            await repo.mark_day_plan_item_done(db, item_id, True, user_id=uid)
            await day_agent_service.sync_removed_day_plan_item(db, uid, item_id, local_date)
            toast = "Готово ✅"
        elif action == "stale_idea":
            await repo.create_journal_entry(
                db,
                user_id=uid,
                entry_type="idea",
                entry_date=local_date,
                source="day_plan",
                user_text=title_s,
                title=title_s[:80],
            )
            await repo.delete_day_plan_item(db, uid, item_id)
            await day_agent_service.sync_removed_day_plan_item(db, uid, item_id, local_date)
            toast = "Перенесено в Идеи 💡"
        else:
            await repo.delete_day_plan_item(db, uid, item_id)
            await day_agent_service.sync_removed_day_plan_item(db, uid, item_id, local_date)
            toast = "Удалено 🗑"
        text, kb = await _build_stale_triage_payload(db, user, page_idx)
        await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
        await callback.answer(toast)
        return
    if action == "stale_all_idea_ask":
        from services import antiparalysis_service

        uid = int(user["id"])
        stale_items = await antiparalysis_service.find_stale_tasks(
            db, uid, min_age_days=5, now_utc=utc_now()
        )
        if not stale_items:
            text, kb = await _build_stale_triage_payload(db, user, 0)
            await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
            await callback.answer()
            return
        kb = types.InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    types.InlineKeyboardButton(
                        text="✅ Да, перенести все",
                        callback_data="dplan:stale_all_idea_do",
                    ),
                    types.InlineKeyboardButton(
                        text="⬅️ Назад",
                        callback_data="dplan:stale_triage:0",
                    ),
                ]
            ]
        )
        await safe_edit(
            callback.message,
            f"💡 Перенести все старые хвосты ({len(stale_items)} шт.) в <b>Идеи</b> и очистить активный список?\n"
            f"<i>Они не пропадут — к ним можно вернуться в разделе Идей.</i>",
            reply_markup=kb,
            parse_mode="HTML",
        )
        await callback.answer()
        return
    if action == "stale_all_idea_do":
        from services import antiparalysis_service

        uid = int(user["id"])
        stale_items = await antiparalysis_service.find_stale_tasks(
            db, uid, min_age_days=5, now_utc=utc_now()
        )
        moved = 0
        for st in stale_items:
            st_id = int(st["id"])
            title_s = str(st.get("title") or "").strip()
            await repo.create_journal_entry(
                db,
                user_id=uid,
                entry_type="idea",
                entry_date=local_date,
                source="day_plan",
                user_text=title_s,
                title=title_s[:80],
            )
            await repo.delete_day_plan_item(db, uid, st_id)
            await day_agent_service.sync_removed_day_plan_item(db, uid, st_id, local_date)
            moved += 1
        text, kb = await _build_stale_triage_payload(db, user, 0)
        await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
        await callback.answer(f"Перенесено в Идеи: {moved} 💡")
        return
    if action == "stale_amnesty_ask":
        from services import antiparalysis_service

        uid = int(user["id"])
        ancient = await antiparalysis_service.find_stale_tasks(
            db, uid, min_age_days=15, now_utc=utc_now()
        )
        if not ancient:
            from utils.today import render_today

            text, kb = await render_today(db, dict(user))
            await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
            await callback.answer("Старых хвостов старше 14 дней уже нет.")
            return
        kb = types.InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    types.InlineKeyboardButton(text="✅ Да, перенести в Идеи", callback_data="dplan:stale_amnesty_do"),
                    types.InlineKeyboardButton(text="⬅️ Назад", callback_data="main:today"),
                ]
            ]
        )
        await safe_edit(
            callback.message,
            f"🌱 <b>Отпустить старые задачи ({len(ancient)} шт.)?</b>\n\n"
            "Задачи старше 14 дней бережно перенесу в <b>Идеи и на потом</b>, чтобы они не давили с главного экрана. "
            "Вернуть любую можно в любой момент.",
            reply_markup=kb,
            parse_mode="HTML",
        )
        await callback.answer()
        return
    if action == "stale_amnesty_do":
        from services import antiparalysis_service
        from utils.today import render_today

        uid = int(user["id"])
        now_u = utc_now()
        ancient = await antiparalysis_service.find_stale_tasks(
            db, uid, min_age_days=15, now_utc=now_u
        )
        moved = 0
        for st in ancient:
            st_id = int(st["id"])
            title_s = str(st.get("title") or "").strip()
            await repo.create_journal_entry(
                db,
                user_id=uid,
                entry_type="idea",
                entry_date=local_date,
                source="day_plan",
                user_text=title_s,
                title=title_s[:80],
            )
            await repo.delete_day_plan_item(db, uid, st_id)
            await day_agent_service.sync_removed_day_plan_item(db, uid, st_id, local_date)
            moved += 1
        fresh_user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
        text, kb = await render_today(db, fresh_user, now_utc=now_u)
        await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
        await callback.answer(f"🌱 Перенесла в Идеи: {moved}")
        return
    if action == "stale_amnesty_triage":
        from services import antiparalysis_service

        uid = int(user["id"])
        now_u = utc_now()
        ancient = await antiparalysis_service.find_stale_tasks(
            db, uid, min_age_days=15, now_utc=now_u
        )
        moved = 0
        for st in ancient:
            st_id = int(st["id"])
            title_s = str(st.get("title") or "").strip()
            await repo.create_journal_entry(
                db,
                user_id=uid,
                entry_type="idea",
                entry_date=local_date,
                source="day_plan",
                user_text=title_s,
                title=title_s[:80],
            )
            await repo.delete_day_plan_item(db, uid, st_id)
            await day_agent_service.sync_removed_day_plan_item(db, uid, st_id, local_date)
            moved += 1
        text, kb = await _build_stale_triage_payload(db, user, 0)
        await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
        await callback.answer(
            f"🌱 Отпустила старые в идеи: {moved}" if moved else "Задач старше 14 дней уже нет."
        )
        return
    if action == "fresh_start":
        from services import antiparalysis_service
        from utils.today import render_today

        uid = int(user["id"])
        now_u = utc_now()
        await repo.mark_user_fresh_start(db, uid, local_date)
        ancient = await antiparalysis_service.find_stale_tasks(
            db, uid, min_age_days=15, now_utc=now_u
        )
        for st in ancient:
            st_id = int(st["id"])
            title_s = str(st.get("title") or "").strip()
            await repo.create_journal_entry(
                db,
                user_id=uid,
                entry_type="idea",
                entry_date=local_date,
                source="day_plan",
                user_text=title_s,
                title=title_s[:80],
            )
            await repo.delete_day_plan_item(db, uid, st_id)
            await day_agent_service.sync_removed_day_plan_item(db, uid, st_id, local_date)
        await day_agent_service.invalidate_planned_day_blocks(db, uid, local_date)
        if is_karma_enabled(user):
            ks = await repo.get_or_create_karma_state(db, uid)
            if int(ks.get("score") if ks.get("score") is not None else 70) < 60:
                await repo.update_karma_state(db, uid, score=70)
        fresh_user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
        text, kb = await render_today(db, fresh_user, now_utc=now_u)
        await safe_edit(callback.message, text, reply_markup=kb, parse_mode="HTML")
        await callback.answer("🌱 Чистый лист! Начинаем спокойно.")
        return
    await callback.answer()


_STALE_TRIAGE_PAGE_SIZE = 3


async def _build_stale_triage_payload(db, user: Dict, page: int = 0) -> Tuple[str, types.InlineKeyboardMarkup]:
    from services import antiparalysis_service

    uid = int(user["id"])
    grouped = await antiparalysis_service.group_stale_tasks(
        db, uid, min_age_days=5, ancient_after_days=14, now_utc=utc_now()
    )
    stale_items = grouped["all"]
    recent_items = grouped["recent"]
    ancient_items = grouped["ancient"]
    if not stale_items:
        text = (
            "🧹 <b>Разбор старых хвостов</b>\n\n"
            "Открытых хвостов старше 5 дней нет — план на сегодня чистый!"
        )
        kb = types.InlineKeyboardMarkup(
            inline_keyboard=[
                [types.InlineKeyboardButton(text="☀️ К /today", callback_data="main:today")],
                [types.InlineKeyboardButton(text="⬅️ Меню", callback_data="main:menu")],
            ]
        )
        return text, kb

    total = len(stale_items)
    total_pages = max(1, (total + _STALE_TRIAGE_PAGE_SIZE - 1) // _STALE_TRIAGE_PAGE_SIZE)
    page_idx = max(0, min(int(page), total_pages - 1))
    start = page_idx * _STALE_TRIAGE_PAGE_SIZE
    chunk = stale_items[start : start + _STALE_TRIAGE_PAGE_SIZE]

    lines = [
        f"🧹 <b>Разбор старых хвостов ({total})</b>",
        f"<i>Задачи старше 5 дней — выбери действие в 1 тап (стр. {page_idx + 1}/{total_pages}):</i>",
    ]
    if ancient_items:
        lines.append(
            f"<i>Недавние (5–14 дн.): {len(recent_items)} · Давние (&gt;14 дн.): {len(ancient_items)}</i>"
        )
    lines.append("")
    kb_rows: List[List[types.InlineKeyboardButton]] = []
    for idx_in_page, item in enumerate(chunk, start=start + 1):
        item_id = int(item["id"])
        title = str(item.get("title") or "").strip()
        age_days = int(item.get("age_days") or 0)
        imp_mark = "⭐ " if item.get("is_important") else ""
        age_tag = f"🕰 {age_days} дн." if item.get("bucket") == "ancient" else f"{age_days} дн."
        lines.append(f"{idx_in_page}. {imp_mark}<b>{html.escape(title)}</b> <i>({age_tag})</i>")
        kb_rows.append(
            [
                types.InlineKeyboardButton(
                    text="✅ Выполнено",
                    callback_data=f"dplan:stale_done:{item_id}:{page_idx}",
                ),
                types.InlineKeyboardButton(
                    text="💡 В идеи",
                    callback_data=f"dplan:stale_idea:{item_id}:{page_idx}",
                ),
            ]
        )
        kb_rows.append(
            [
                types.InlineKeyboardButton(
                    text="🗑 Выкинуть",
                    callback_data=f"dplan:stale_del:{item_id}:{page_idx}",
                ),
            ]
        )

    nav_row: List[types.InlineKeyboardButton] = []
    if page_idx > 0:
        nav_row.append(
            types.InlineKeyboardButton(text="⬅️ Назад", callback_data=f"dplan:stale_triage:{page_idx - 1}")
        )
    if page_idx + 1 < total_pages:
        nav_row.append(
            types.InlineKeyboardButton(text="Вперёд ➡️", callback_data=f"dplan:stale_triage:{page_idx + 1}")
        )
    if nav_row:
        kb_rows.append(nav_row)

    if ancient_items:
        kb_rows.append(
            [
                types.InlineKeyboardButton(
                    text=f"🌱 Отпустить старые в идеи ({len(ancient_items)})",
                    callback_data="dplan:stale_amnesty_triage",
                )
            ]
        )

    kb_rows.append(
        [
            types.InlineKeyboardButton(
                text=f"💡 Все в Идеи ({total})",
                callback_data="dplan:stale_all_idea_ask",
            ),
            types.InlineKeyboardButton(text="☀️ К /today", callback_data="main:today"),
        ]
    )
    return "\n".join(lines), types.InlineKeyboardMarkup(inline_keyboard=kb_rows)


@router.message(DayPlanState.morning_add)
async def day_plan_morning_add(message: types.Message, state: FSMContext, db) -> None:
    """Добавить одно дело в план текущего дня утром."""
    text = (message.text or "").strip()
    if not text:
        await message.answer("Если дела нет — можно ничего не добавлять.")
        await state.clear()
        return
    user = await ensure_user(db, message.from_user.id, message.from_user.full_name)
    now_utc = utc_now()
    local_date = local_date_str(now_utc, user["timezone"])
    await repo.add_day_plan_item(db, user["id"], local_date, text, category="misc", is_important=False)
    await day_agent_service.invalidate_planned_day_blocks(db, user["id"], local_date)
    await state.clear()
    await message.answer(
        f"Добавила в план на сегодня: {text}.",
        reply_markup=main_menu_keyboard(user),
    )


@router.message(DayPlanState.rename_item)
async def day_plan_rename_item_msg(message: types.Message, state: FSMContext, db) -> None:
    """Переименовать выбранную задачу в плане дня."""
    new_title = (message.text or "").strip()
    data = await state.get_data()
    item_id = int(data.get("rename_item_id") or 0)
    await state.clear()
    if not new_title or not item_id or new_title.lower() in {"отмена", "/cancel"}:
        await message.answer("Переименование отменено.")
        return
    user = await ensure_user(db, message.from_user.id, message.from_user.full_name)
    uid = int(user["id"])
    item = await repo.get_day_plan_item(db, uid, item_id)
    if not item:
        await message.answer("Задача не найдена.")
        return
    await repo.update_day_plan_item_title(db, uid, item_id, new_title)
    local_date = local_date_str(utc_now(), user["timezone"])
    await day_agent_service.invalidate_planned_day_blocks(db, uid, local_date)
    items = rows_to_dicts(await repo.list_day_plan_items(db, uid, local_date))
    text, kb = _render_day_plan_list_view(items, page=0)
    await message.answer(f"✏️ Переименовала задачу.\n\n{text}", reply_markup=kb, parse_mode="HTML")
