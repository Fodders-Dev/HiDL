"""Хендлер Личного Агента / Продюсера дня (`/agent`, таймлайн, плейбуки и культурный досуг)."""

from __future__ import annotations

import datetime
import html
import re
from typing import Any, Dict, List, Optional, Tuple

from aiogram import Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from db import repositories as repo
from keyboards.common import main_menu_keyboard
from services import day_agent_service as svc
from services import pulse_service
from utils.menu_match import match_menu_label
from utils.profile import is_student_mode
from utils.rows import rows_to_dicts
from utils.sender import safe_edit
from utils.time import format_date_display, format_time_local, local_date_str, parse_hhmm, utc_now
from utils.user import ensure_user

router = Router()

_CULTURE_CACHE: Dict[int, List[Dict[str, Any]]] = {}


class DayAgentState(StatesGroup):
    add_block = State()
    edit_block_title = State()
    edit_block_time = State()
    edit_city = State()
    edit_hobbies = State()
    edit_culture = State()
    evening_note = State()


def _safe_int(raw: Any, default: int = 0) -> int:
    try:
        return int(raw)
    except Exception:
        return default


def _esc(val: Any) -> str:
    return html.escape(str(val or ""))


def _parse_hhmm_range(raw: str) -> Optional[Tuple[int, int, str]]:
    m = re.match(
        r"^\s*(\d{1,2}:\d{2})\s*[-–—]\s*(\d{1,2}:\d{2})(?:\s+(.*))?$",
        str(raw or "").strip(),
    )
    if not m:
        return None
    t1 = parse_hhmm(m.group(1))
    t2 = parse_hhmm(m.group(2))
    if not t1 or not t2:
        return None
    s_m = t1.hour * 60 + t1.minute
    e_m = t2.hour * 60 + t2.minute
    if e_m <= s_m:
        return None
    return s_m, e_m, str(m.group(3) or "").strip()


async def render_agent_hub(
    db,
    user: Dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
    force_rebuild: bool = False,
    local_date_override: Optional[str] = None,
    replan_from_now: bool = False,
) -> Tuple[str, InlineKeyboardMarkup]:
    """Собрать главный экран Личного Агента дня."""
    now = now_utc or utc_now()
    tz = str(user.get("timezone") or "UTC")
    local_d = str(local_date_override or local_date_str(now, tz))
    now_hhmm = "08:00" if local_date_override and local_d != local_date_str(now, tz) else format_time_local(now, tz)

    plan = await svc.build_day_schedule(
        db, user, local_date=local_d, now_utc=now, force_rebuild=force_rebuild, replan_from_now=replan_from_now
    )
    blocks = list(plan.get("blocks") or [])
    profile = dict(plan.get("profile") or {})
    active_blk, next_blk, mins_left = svc.get_current_and_next_block(blocks, now_hhmm)

    done_cnt = sum(1 for b in blocks if b.get("status") == "done")
    total_cnt = len(blocks)
    style = str(profile.get("schedule_style") or "timeline")
    style_lbl = svc.SCHEDULE_STYLE_LABELS.get(style, "🗓 Поминутный график")
    pace_lbl = svc.PACE_LABELS.get(str(profile.get("pace") or "balanced"), "⚖️ Сбалансированный")
    mode_badge = style_lbl if style == "anchors" else f"{style_lbl} · {pace_lbl}"

    lines = [
        f"🧭 <b>Мой день · {format_date_display(local_d)}</b>",
        f"<i>Сейчас {now_hhmm} · {mode_badge} · {done_cnt}/{total_cnt} блоков</i>",
    ]
    if active_blk:
        a_icon = svc.KIND_ICONS.get(str(active_blk.get("block_kind")), "🎯")
        now_m = svc._to_min(now_hhmm, 12 * 60)  # noqa: SLF001
        s_m = svc._to_min(active_blk["start_time"])  # noqa: SLF001
        if s_m < 6 * 60 and now_m >= 18 * 60:
            s_m += 24 * 60
        if active_blk.get("status") == "in_progress" or s_m <= now_m:
            st_lbl = f"идёт, осталось ~{mins_left} мин"
        else:
            st_lbl = f"старт через ~{mins_left} мин"
        lines.append(
            f"\n🔥 <b>Сейчас ({_esc(active_blk['start_time'])}–{_esc(active_blk['end_time'])} · {st_lbl}):</b>\n"
            f"{a_icon} <b>{_esc(active_blk['title'])}</b>"
        )
        ctx_note = str((active_blk.get("playbook") or {}).get("context_note") or "").strip()
        if ctx_note:
            lines.append(f"<i>💡 {_esc(ctx_note)}</i>")
    elif total_cnt > 0:
        has_planned = any(b.get("status") == "planned" for b in blocks)
        if has_planned:
            lines.append("\n🌙 <b>На сегодня запланированные слоты уже прошли — отдыхай</b> (можно нажать «🔄 Пересобрать день» или добавить вечерний блок).")
        else:
            lines.append("\n✅ <b>Все блоки на сегодня закрыты!</b> Можно переключиться на отдых или культуру.")

    if next_blk:
        n_icon = svc.KIND_ICONS.get(str(next_blk.get("block_kind")), "🎯")
        lines.append(
            f"⏭ <b>Дальше ({_esc(next_blk['start_time'])}–{_esc(next_blk['end_time'])}):</b> "
            f"{n_icon} {_esc(next_blk['title'])}"
        )

    lines.append("\n<b>⚓ Якоря дня:</b>" if style == "anchors" else "\n<b>Расписание дня:</b>")
    if not blocks:
        lines.append("• Свободный день — нажми «➕ Добавить блок» или «🔄 Пересобрать день».")
    else:
        for b in blocks[:14]:
            k_icon = svc.KIND_ICONS.get(str(b.get("block_kind")), "🎯")
            s_icon = svc.STATUS_ICONS.get(str(b.get("status")), "⏳")
            is_cur = active_blk and int(b["id"]) == int(active_blk["id"])
            lead_icon = ("▶️" if b.get("status") == "in_progress" else "👉") if is_cur else s_icon
            title_html = f"<b>{_esc(b['title'])}</b>" if is_cur else _esc(b["title"])
            lines.append(
                f"{lead_icon} <code>{_esc(b['start_time'])}–{_esc(b['end_time'])}</code> "
                f"{k_icon} {title_html}"
            )
    if not is_student_mode(user) and not any(b.get("block_kind") == "task" for b in blocks):
        lines.append(
            "\n📝 <i>Задач на день пока нет — надиктуй или напиши их в чат, и я впишу их в окна дня.</i>"
        )
    stale_items: List[Dict[str, Any]] = []
    try:
        from services import antiparalysis_service

        stale_items = await antiparalysis_service.find_stale_tasks(
            db, int(user["id"]), min_age_days=5
        )
        if stale_items:
            lines.append(
                f"\n♻️ <i>В плане есть старые хвосты (&gt;5 дн., {len(stale_items)} шт.) — "
                f"разбери их кнопкой ниже или напиши в чат «убери задачу про …».</i>"
            )
    except Exception:
        stale_items = []

    rows: List[List[InlineKeyboardButton]] = []
    if active_blk:
        rows.append([
            InlineKeyboardButton(text="▶️ Шаги блока", callback_data=f"agent:view:{int(active_blk['id'])}"),
            InlineKeyboardButton(text="✅ Сделано", callback_data=f"agent:done:{int(active_blk['id'])}"),
        ])
    rows.append([
        InlineKeyboardButton(text="🌙 Итог дня", callback_data="agent:evening"),
        InlineKeyboardButton(text="🗓 На завтра", callback_data="agent:tomorrow"),
    ])
    rows.append([
        InlineKeyboardButton(text="➕ Добавить блок", callback_data="agent:add"),
        InlineKeyboardButton(text="✏️ Править график", callback_data="agent:list"),
    ])
    rows.append([
        InlineKeyboardButton(text="🌊 День поехал", callback_data="agent:replan_now"),
        InlineKeyboardButton(text="🔄 Пересобрать", callback_data="agent:rebuild"),
    ])
    culture_row = [InlineKeyboardButton(text="🎭 Досуг и афиша", callback_data="agent:culture")]
    if stale_items:
        culture_row.append(
            InlineKeyboardButton(
                text=f"🧹 Разобрать хвосты ({len(stale_items)})",
                callback_data="dplan:stale_triage:0",
            )
        )
    rows.append(culture_row)
    rows.append([
        InlineKeyboardButton(text="⚙ Настройки", callback_data="agent:prefs"),
        InlineKeyboardButton(text="⬅️ Меню", callback_data="main:menu"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def render_block_playbook_card(
    db,
    user: Dict[str, Any],
    block_id: int,
    *,
    refresh: bool = False,
) -> Optional[Tuple[str, InlineKeyboardMarkup]]:
    """Собрать карточку блока с пошаговым плейбуком 100% выполнения."""
    uid = int(user["id"])
    block = await repo.get_agent_block(db, uid, int(block_id))
    if not block:
        return None
    pb = await svc.get_or_build_playbook(db, user, block, refresh=refresh)
    kind = str(block.get("block_kind") or "task")
    k_icon = svc.KIND_ICONS.get(kind, "🎯")
    k_label = svc.KIND_LABELS.get(kind, "Блок")
    s_icon = svc.STATUS_ICONS.get(str(block.get("status")), "⏳")

    lines = [
        f"{k_icon} <b>{_esc(block['title'])}</b>",
        f"<i>{s_icon} {_esc(block['start_time'])}–{_esc(block['end_time'])} ({int(block['duration_min'])} мин) · {k_label}</i>",
        "",
        f"🚀 <b>С чего начать (2 мин):</b>\n{_esc(pb.get('start_step'))}",
        "",
        "📋 <b>План шагов:</b>",
    ]
    for idx, step in enumerate(list(pb.get("steps") or [])[:5], 1):
        lines.append(f"{idx}. {_esc(step)}")

    if pb.get("watch_out"):
        lines.append(f"\n⚠️ <b>Не забыть:</b> {_esc(pb['watch_out'])}")
    if pb.get("done_criteria"):
        lines.append(f"🏁 <b>Когда готово:</b> {_esc(pb['done_criteria'])}")
    if pb.get("action_hint"):
        lines.append(f"<i>💡 {_esc(pb['action_hint'])}</i>")

    bid = int(block["id"])
    rows: List[List[InlineKeyboardButton]] = []
    cta_type = str(pb.get("cta_type") or "none")
    cta_payload = str(pb.get("cta_payload") or "")
    if cta_type == "recipe":
        cb_cta = f"kitchen:cook_view:{cta_payload}:1:plan:0" if cta_payload else "kitchen:quick_pick"
        rows.append([InlineKeyboardButton(text="🍳 Открыть рецепт / подбор", callback_data=cb_cta)])
    elif cta_type == "workout":
        cb_w = f"move:{cta_payload}" if cta_payload in {"home10", "home20", "warmup"} else "move:home20"
        rows.append([InlineKeyboardButton(text="🏋️ Старт тренировки", callback_data=cb_w)])
    elif cta_type == "focus":
        rows.append([InlineKeyboardButton(text="☕ Запустить Фокус-кафе", callback_data="more:focus")])
    elif cta_type == "culture":
        rows.append([InlineKeyboardButton(text="🎭 Идеи культуры и досуга", callback_data="agent:culture")])

    rows.append([
        InlineKeyboardButton(text="▶️ Начать", callback_data=f"agent:start:{bid}"),
        InlineKeyboardButton(text="✅ Сделано", callback_data=f"agent:done:{bid}"),
    ])
    rows.append([
        InlineKeyboardButton(text="⏰ +15 мин", callback_data=f"agent:shift:{bid}:15"),
        InlineKeyboardButton(text="⏭ Пропустить", callback_data=f"agent:skip:{bid}"),
    ])
    rows.append([
        InlineKeyboardButton(text="✏️ Править", callback_data=f"agent:edit:{bid}"),
        InlineKeyboardButton(text="🗑 Убрать", callback_data=f"agent:del_ask:{bid}"),
    ])
    rows.append([
        InlineKeyboardButton(text="✨ Другие шаги", callback_data=f"agent:pb_refresh:{bid}"),
        InlineKeyboardButton(text="⬅️ К графику", callback_data="agent:hub"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def render_culture_picks(
    db,
    user: Dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
    exclude_prev: bool = False,
    user_request: str = "",
) -> Tuple[str, InlineKeyboardMarkup]:
    """Собрать экран культурного консьержа (3 идеи под город, интересы и свободные окна)."""
    uid = int(user["id"])
    prev_titles = [str(x.get("title") or "") for x in _CULTURE_CACHE.get(uid, [])] if exclude_prev else []
    res = await svc.suggest_cultural_events(
        db, user, now_utc=now_utc, exclude_titles=prev_titles, user_request=user_request
    )
    items = list(res.get("items") or [])
    _CULTURE_CACHE[uid] = items

    lines = [
        f"🎭 <b>Культура и досуг · {_esc(res.get('city'))}</b>",
        f"<i>Свободное окно: {_esc(res.get('slot_hint'))} · Интересы: {_esc(', '.join(res.get('interests') or []))}</i>",
    ]
    rows: List[List[InlineKeyboardButton]] = []
    for idx, it in enumerate(items[:3]):
        lines.append(
            f"\n<b>{idx + 1}. {_esc(it['title'])}</b> ({_esc(it['category'])}, ~{int(it.get('duration_min') or 90)} мин)\n"
            f"🕒 Окно: {_esc(it.get('suggested_slot'))}\n"
            f"✨ {_esc(it.get('why'))}\n"
            f"👣 Как пойти: {_esc(it.get('how_to_go'))}\n"
            f"<i>🔎 {_esc(it.get('check_note'))}</i>"
        )
        rows.append([
            InlineKeyboardButton(text=f"📌 #{idx + 1} в график", callback_data=f"agent:culture_pin:{idx}"),
            InlineKeyboardButton(text=f"💾 #{idx + 1} в Досуг пары", callback_data=f"agent:culture_save:{idx}"),
        ])
    rows.append([
        InlineKeyboardButton(text="🔄 Другие идеи", callback_data="agent:culture_more"),
        InlineKeyboardButton(text="⚙ Город и интересы", callback_data="agent:prefs"),
    ])
    rows.append([InlineKeyboardButton(text="⬅️ Мой день", callback_data="agent:hub")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def _render_prefs(db, user: Dict[str, Any]) -> Tuple[str, InlineKeyboardMarkup]:
    profile = await repo.get_or_create_agent_profile(db, int(user["id"]))
    pro_on = bool(profile.get("proactive_enabled"))
    style = str(profile.get("schedule_style") or "timeline")
    style_lbl = svc.SCHEDULE_STYLE_LABELS.get(style, "🗓 Поминутный график")
    pace_lbl = svc.PACE_LABELS.get(str(profile.get("pace") or "balanced"), "⚖️ Сбалансированный")
    lines = [
        "⚙ <b>Настройки моего дня</b>",
        f"• <b>Формат графика:</b> {style_lbl}",
        f"• <b>Город:</b> {_esc(profile.get('city'))}",
        f"• <b>Темп дня:</b> {pace_lbl}",
        f"• <b>Увлечения / досуг:</b> {_esc(', '.join(profile.get('hobbies') or []))}",
        f"• <b>Культурные интересы:</b> {_esc(', '.join(profile.get('culture_interests') or []))}",
        f"• <b>Авто-пинки расписания и старта блока:</b> {'🔔 Включены' if pro_on else '🔕 Выключены'}",
    ]
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"Формат: {style_lbl}", callback_data="agent:prefs_style")],
        [InlineKeyboardButton(
            text=f"{'🔕 Выключить' if pro_on else '🔔 Включить'} авто-пинки агента",
            callback_data="agent:prefs_proactive",
        )],
        [InlineKeyboardButton(text=f"Темп: {pace_lbl}", callback_data="agent:prefs_pace")],
        [
            InlineKeyboardButton(text="🏙 Город", callback_data="agent:prefs_city"),
            InlineKeyboardButton(text="🎨 Увлечения", callback_data="agent:prefs_hobbies"),
        ],
        [InlineKeyboardButton(text="🎭 Культурные интересы", callback_data="agent:prefs_culture")],
        [InlineKeyboardButton(text="⬅️ Мой день", callback_data="agent:hub")],
    ])
    return "\n".join(lines), kb


@router.message(Command("agent", "producer"))
@router.message(lambda m: match_menu_label(m.text, {"мой день", "агент дня", "личный агент", "мой агент"}))
async def cmd_agent(message: types.Message, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    txt, kb = await render_agent_hub(db, user)
    await message.answer(txt, reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data == "agent:hub")
async def agent_hub_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    txt, kb = await render_agent_hub(db, user)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data == "agent:rebuild")
async def agent_rebuild_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    await callback.answer("Пересобираю график дня…")
    txt, kb = await render_agent_hub(db, user, force_rebuild=True)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data == "agent:replan_now")
async def agent_replan_now_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    await callback.answer("🌊 Пересобрала остаток дня от сейчас")
    txt, kb = await render_agent_hub(db, user, force_rebuild=True, replan_from_now=True)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data == "agent:now")
async def agent_now_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    now = utc_now()
    tz = str(user.get("timezone") or "UTC")
    local_d = local_date_str(now, tz)
    plan = await svc.build_day_schedule(db, user, local_date=local_d, now_utc=now)
    active_blk, _, _ = svc.get_current_and_next_block(plan["blocks"], format_time_local(now, tz))
    if not active_blk:
        await callback.answer("На сегодня активных блоков больше нет — можно отдыхать!", show_alert=True)
        return
    card = await render_block_playbook_card(db, user, int(active_blk["id"]))
    if card:
        await safe_edit(callback.message, card[0], reply_markup=card[1], parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data == "agent:list")
async def agent_list_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    tz = str(user.get("timezone") or "UTC")
    local_d = local_date_str(utc_now(), tz)
    blocks = await repo.list_agent_blocks(db, int(user["id"]), local_d)
    rows: List[List[InlineKeyboardButton]] = []
    for b in blocks[:20]:
        s_icon = svc.STATUS_ICONS.get(str(b.get("status")), "⏳")
        rows.append([
            InlineKeyboardButton(
                text=f"{s_icon} {b['start_time']}–{b['end_time']} · {str(b['title'])[:24]}",
                callback_data=f"agent:view:{int(b['id'])}",
            )
        ])
    rows.append([
        InlineKeyboardButton(text="➕ Добавить блок", callback_data="agent:add"),
        InlineKeyboardButton(text="⬅️ К графику", callback_data="agent:hub"),
    ])
    await safe_edit(
        callback.message,
        "📋 <b>Все блоки расписания</b>\nНажми на любой блок, чтобы открыть шаги, сдвинуть время или удалить:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(lambda c: c.data and (c.data.startswith("agent:view:") or c.data.startswith("agent:pb_refresh:")))
async def agent_view_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else "view"
    bid = _safe_int(parts[2] if len(parts) > 2 else 0)
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    if action == "pb_refresh":
        await callback.answer("Обновляю шаги…")
    card = await render_block_playbook_card(db, user, bid, refresh=(action == "pb_refresh"))
    if not card:
        await callback.answer("Блок не найден.", show_alert=True)
        return
    await safe_edit(callback.message, card[0], reply_markup=card[1], parse_mode="HTML")
    if action != "pb_refresh":
        await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("agent:start:"))
async def agent_start_cb(callback: types.CallbackQuery, db) -> None:
    bid = _safe_int((callback.data or "").split(":")[2] if ":" in (callback.data or "") else 0)
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    updated = await repo.set_agent_block_status(db, int(user["id"]), bid, "in_progress")
    if not updated:
        await callback.answer("Блок не найден.", show_alert=True)
        return
    await callback.answer("Погнали! Статус: ▶️ В процессе")
    card = await render_block_playbook_card(db, user, bid)
    if card:
        await safe_edit(callback.message, card[0], reply_markup=card[1], parse_mode="HTML")


@router.callback_query(lambda c: c.data and c.data.startswith("agent:done:"))
async def agent_done_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    bid = _safe_int((callback.data or "").split(":")[2] if ":" in (callback.data or "") else 0)
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    res = await svc.complete_agent_block(db, user, bid)
    if not res:
        await callback.answer("Блок не найден.", show_alert=True)
        return
    pts = int(res.get("points_awarded") or 0)
    synced = str(res.get("synced_target") or "")
    note = "✅ Блок закрыт" + (f" (+{pts} очк.)" if pts else "") + (f" · синхр.: {synced}" if synced else "")
    await callback.answer(note)
    txt, kb = await render_agent_hub(db, user)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data and c.data.startswith("agent:skip:"))
async def agent_skip_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    bid = _safe_int((callback.data or "").split(":")[2] if ":" in (callback.data or "") else 0)
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    updated = await repo.set_agent_block_status(db, int(user["id"]), bid, "skipped")
    if not updated:
        await callback.answer("Блок не найден.", show_alert=True)
        return
    await callback.answer("⏭ Пропущено")
    txt, kb = await render_agent_hub(db, user)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data and c.data.startswith("agent:shift:"))
async def agent_shift_cb(callback: types.CallbackQuery, db) -> None:
    parts = (callback.data or "").split(":")
    bid = _safe_int(parts[2] if len(parts) > 2 else 0)
    delta = _safe_int(parts[3] if len(parts) > 3 else 15, 15)
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    updated = await svc.shift_agent_block(db, int(user["id"]), bid, delta_min=delta)
    if not updated:
        await callback.answer("Блок не найден.", show_alert=True)
        return
    await callback.answer(f"⏰ Сдвинула на {updated['start_time']}–{updated['end_time']}")
    card = await render_block_playbook_card(db, user, bid)
    if card:
        await safe_edit(callback.message, card[0], reply_markup=card[1], parse_mode="HTML")


@router.callback_query(lambda c: c.data == "agent:add")
async def agent_add_start_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    await state.set_state(DayAgentState.add_block)
    await callback.message.answer(
        "➕ <b>Новый блок в график дня</b>\n"
        "Напиши интервал и название (или просто название — я сама найду свободное окно 45 мин):\n"
        "• <code>16:00-17:00 Доделать сайт</code>\n"
        "• <code>Почитать книгу</code>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="agent:hub")]]),
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(DayAgentState.add_block, lambda m: bool(m.text and not m.text.startswith("/")))
async def agent_add_input_msg(message: types.Message, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    raw = (message.text or "").strip()
    if raw.lower() in {"отмена", "назад"}:
        await state.clear()
        txt, kb = await render_agent_hub(db, user)
        await message.answer(txt, reply_markup=kb, parse_mode="HTML")
        return

    now = utc_now()
    tz = str(user.get("timezone") or "UTC")
    local_d = local_date_str(now, tz)
    parsed = _parse_hhmm_range(raw)
    if parsed:
        s_m, e_m, title = parsed
        title = title or "Новый блок"
    else:
        title = raw[:140]
        wake_str, sleep_str, _ = pulse_service.get_effective_schedule(user, local_d)
        wake_m = svc._to_min(wake_str, 8 * 60)  # noqa: SLF001
        sleep_m = svc._to_min(sleep_str, 23 * 60)  # noqa: SLF001
        if sleep_m <= wake_m:
            sleep_m += 24 * 60
        existing = await repo.list_agent_blocks(db, int(user["id"]), local_d)
        busy = [
            (
                svc._to_rel_min(b["start_time"], wake_m, sleep_m, 0),  # noqa: SLF001
                max(
                    svc._to_rel_min(b["start_time"], wake_m, sleep_m, 0) + 5,  # noqa: SLF001
                    svc._to_rel_min(b["end_time"], wake_m, sleep_m, 0),  # noqa: SLF001
                ),
            )
            for b in existing
        ]
        now_m = max(wake_m, svc._round_up_5(svc._now_local_min(now, tz)))  # noqa: SLF001
        free = svc._free_windows(now_m, sleep_m, busy)  # noqa: SLF001
        alloc = svc._allocate_window(free, 45) or svc._allocate_window(free, 25)  # noqa: SLF001
        if alloc:
            s_m, e_m, _ = alloc
        else:
            s_m = now_m
            if sleep_m > s_m:
                e_m = max(s_m + 15, min(sleep_m, s_m + 45))
            else:
                e_m = s_m + 30

    created = await repo.create_agent_block(
        db,
        int(user["id"]),
        local_d,
        start_time=svc._from_min(s_m),  # noqa: SLF001
        end_time=svc._from_min(e_m),  # noqa: SLF001
        duration_min=max(10, e_m - s_m),
        block_kind="task",
        title=title,
        source_type="manual",
    )
    await state.clear()
    card = await render_block_playbook_card(db, user, int(created["id"]))
    if card:
        await message.answer(f"✅ Добавила в график!\n\n{card[0]}", reply_markup=card[1], parse_mode="HTML")


@router.callback_query(lambda c: c.data and c.data.startswith("agent:edit:"))
async def agent_edit_menu_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    bid = _safe_int((callback.data or "").split(":")[2] if ":" in (callback.data or "") else 0)
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    blk = await repo.get_agent_block(db, int(user["id"]), bid)
    if not blk:
        await callback.answer("Блок не найден.", show_alert=True)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✏️ Название", callback_data=f"agent:edit_title:{bid}"),
            InlineKeyboardButton(text="🕒 Время", callback_data=f"agent:edit_time:{bid}"),
        ],
        [InlineKeyboardButton(text="⬅️ Назад к блоку", callback_data=f"agent:view:{bid}")],
    ])
    await safe_edit(
        callback.message,
        f"✏️ <b>Редактирование блока</b>\n<code>{_esc(blk['start_time'])}–{_esc(blk['end_time'])}</code> · {_esc(blk['title'])}",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("agent:edit_title:"))
async def agent_edit_title_start_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    bid = _safe_int((callback.data or "").split(":")[2] if ":" in (callback.data or "") else 0)
    await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    await state.set_state(DayAgentState.edit_block_title)
    await state.update_data(edit_block_id=bid)
    await callback.message.answer(
        "Введи новое название блока:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data=f"agent:view:{bid}")]]),
    )
    await callback.answer()


@router.message(DayAgentState.edit_block_title, lambda m: bool(m.text and not m.text.startswith("/")))
async def agent_edit_title_input_msg(message: types.Message, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    data = await state.get_data()
    bid = _safe_int(data.get("edit_block_id"))
    raw = (message.text or "").strip()
    if raw.lower() not in {"отмена", "назад"}:
        await repo.update_agent_block(db, int(user["id"]), bid, title=raw, playbook={})
    await state.clear()
    card = await render_block_playbook_card(db, user, bid)
    if card:
        await message.answer(card[0], reply_markup=card[1], parse_mode="HTML")


@router.callback_query(lambda c: c.data and c.data.startswith("agent:edit_time:"))
async def agent_edit_time_start_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    bid = _safe_int((callback.data or "").split(":")[2] if ":" in (callback.data or "") else 0)
    await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    await state.set_state(DayAgentState.edit_block_time)
    await state.update_data(edit_block_id=bid)
    await callback.message.answer(
        "Введи новое время в формате <code>HH:MM-HH:MM</code>, например <code>17:00-17:45</code>:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data=f"agent:view:{bid}")]]),
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(DayAgentState.edit_block_time, lambda m: bool(m.text and not m.text.startswith("/")))
async def agent_edit_time_input_msg(message: types.Message, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    data = await state.get_data()
    bid = _safe_int(data.get("edit_block_id"))
    raw = (message.text or "").strip()
    if raw.lower() in {"отмена", "назад"}:
        await state.clear()
        card = await render_block_playbook_card(db, user, bid)
        if card:
            await message.answer(card[0], reply_markup=card[1], parse_mode="HTML")
        return
    parsed = _parse_hhmm_range(raw)
    if not parsed:
        await message.answer("Не распознала интервал. Пример: <code>17:00-17:45</code>", parse_mode="HTML")
        return
    s_m, e_m, _ = parsed
    await repo.update_agent_block(
        db,
        int(user["id"]),
        bid,
        start_time=svc._from_min(s_m),  # noqa: SLF001
        end_time=svc._from_min(e_m),  # noqa: SLF001
        duration_min=e_m - s_m,
    )
    await state.clear()
    card = await render_block_playbook_card(db, user, bid)
    if card:
        await message.answer(card[0], reply_markup=card[1], parse_mode="HTML")


@router.callback_query(lambda c: c.data and c.data.startswith("agent:del_ask:"))
async def agent_del_ask_cb(callback: types.CallbackQuery, db) -> None:
    bid = _safe_int((callback.data or "").split(":")[2] if ":" in (callback.data or "") else 0)
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    blk = await repo.get_agent_block(db, int(user["id"]), bid)
    if not blk:
        await callback.answer("Блок уже удалён.", show_alert=True)
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Да, убрать", callback_data=f"agent:del_do:{bid}"),
        InlineKeyboardButton(text="❌ Отмена", callback_data=f"agent:view:{bid}"),
    ]])
    await safe_edit(
        callback.message,
        f"🗑 Убрать из графика «<b>{_esc(blk['title'])}</b>» ({_esc(blk['start_time'])}–{_esc(blk['end_time'])})?",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("agent:del_do:"))
async def agent_del_do_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    bid = _safe_int((callback.data or "").split(":")[2] if ":" in (callback.data or "") else 0)
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    deleted = await repo.delete_agent_block(db, int(user["id"]), bid)
    await callback.answer("Удалено 🗑" if deleted else "Уже удалено")
    txt, kb = await render_agent_hub(db, user)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data in {"agent:culture", "agent:culture_more"})
async def agent_culture_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    exclude_prev = callback.data == "agent:culture_more"
    if exclude_prev:
        await callback.answer("Подбираю свежие идеи…")
    txt, kb = await render_culture_picks(db, user, exclude_prev=exclude_prev)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")
    if not exclude_prev:
        await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("agent:culture_pin:"))
async def agent_culture_pin_cb(callback: types.CallbackQuery, db) -> None:
    idx = _safe_int((callback.data or "").split(":")[2] if ":" in (callback.data or "") else 0)
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    uid = int(user["id"])
    picks = _CULTURE_CACHE.get(uid)
    if not picks:
        res = await svc.suggest_cultural_events(db, user)
        picks = list(res.get("items") or [])
        _CULTURE_CACHE[uid] = picks
    if idx < 0 or idx >= len(picks):
        await callback.answer("Идея не найдена, обнови список.", show_alert=True)
        return
    pick = picks[idx]
    now = utc_now()
    tz = str(user.get("timezone") or "UTC")
    local_d = local_date_str(now, tz)
    wake_str, sleep_str, _ = pulse_service.get_effective_schedule(user, local_d)
    wake_m = svc._to_min(wake_str, 8 * 60)  # noqa: SLF001
    sleep_m = svc._to_min(sleep_str, 23 * 60)  # noqa: SLF001
    if sleep_m <= wake_m:
        sleep_m += 24 * 60
    existing = await repo.list_agent_blocks(db, uid, local_d)
    busy: List[Tuple[int, int]] = []
    for b in existing:
        bs = svc._to_rel_min(b["start_time"], wake_m, sleep_m, 0)  # noqa: SLF001
        be = svc._to_rel_min(b["end_time"], wake_m, sleep_m, 0)  # noqa: SLF001
        if be <= bs:
            be += 24 * 60
        busy.append((bs, be))
    now_m = svc._now_local_min(now, tz)  # noqa: SLF001
    if sleep_m > 24 * 60 and now_m < wake_m and now_m <= sleep_m - 24 * 60:
        now_m += 24 * 60
    start_floor = max(18 * 60, svc._round_up_5(now_m))  # noqa: SLF001
    if start_floor >= sleep_m - 60:
        start_floor = max(wake_m, 18 * 60)
    free = svc._free_windows(start_floor, sleep_m, busy)  # noqa: SLF001
    dur = min(120, int(pick.get("duration_min") or 90))
    alloc = svc._allocate_window(free, dur) or svc._allocate_window(free, 60)  # noqa: SLF001
    if alloc:
        s_m, e_m = alloc[0], alloc[1]
    else:
        fallback_end = min(sleep_m, max(start_floor + 60, 19 * 60 + 60))
        s_m = max(wake_m, fallback_end - 60)
        e_m = fallback_end
    await repo.create_agent_block(
        db,
        uid,
        local_d,
        start_time=svc._from_min(s_m),  # noqa: SLF001
        end_time=svc._from_min(e_m),  # noqa: SLF001
        duration_min=e_m - s_m,
        block_kind="culture",
        title=str(pick.get("title") or "Культурное событие"),
        source_type="culture_pick",
    )
    await callback.answer(f"📌 Поставила на {svc._from_min(s_m)}–{svc._from_min(e_m)}!")  # noqa: SLF001
    txt, kb = await render_agent_hub(db, user)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data and c.data.startswith("agent:culture_save:"))
async def agent_culture_save_cb(callback: types.CallbackQuery, db) -> None:
    idx = _safe_int((callback.data or "").split(":")[2] if ":" in (callback.data or "") else 0)
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    uid = int(user["id"])
    picks = _CULTURE_CACHE.get(uid)
    if not picks:
        res = await svc.suggest_cultural_events(db, user)
        picks = list(res.get("items") or [])
        _CULTURE_CACHE[uid] = picks
    if idx < 0 or idx >= len(picks):
        await callback.answer("Идея не найдена, обнови список.", show_alert=True)
        return
    pick = picks[idx]
    await repo.create_life_vault_item(
        db,
        uid,
        kind="couple_wish",
        title=str(pick.get("title") or "Культурная идея"),
        subject=str(pick.get("category") or ""),
        details=f"{pick.get('why', '')} {pick.get('how_to_go', '')}".strip(),
        tags=["агент", "культура"],
    )
    await callback.answer("💾 Сохранила в «Досуг пары» (/vault)!", show_alert=True)


@router.callback_query(lambda c: c.data == "agent:prefs")
async def agent_prefs_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    txt, kb = await _render_prefs(db, user)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data == "agent:prefs_style")
async def agent_prefs_style_cb(callback: types.CallbackQuery, db) -> None:
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    uid = int(user["id"])
    cur = await repo.get_or_create_agent_profile(db, uid)
    nxt = "timeline" if cur.get("schedule_style") == "anchors" else "anchors"
    await repo.update_agent_profile(db, uid, schedule_style=nxt)
    local_d = local_date_str(utc_now(), str(user.get("timezone") or "UTC"))
    await svc.invalidate_planned_day_blocks(db, uid, local_d)
    await callback.answer(f"Формат: {svc.SCHEDULE_STYLE_LABELS[nxt]}")
    txt, kb = await _render_prefs(db, user)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data == "agent:prefs_proactive")
async def agent_prefs_proactive_cb(callback: types.CallbackQuery, db) -> None:
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    uid = int(user["id"])
    cur = await repo.get_or_create_agent_profile(db, uid)
    nxt = 0 if cur.get("proactive_enabled") else 1
    await repo.update_agent_profile(db, uid, proactive_enabled=nxt)
    await callback.answer("🔔 Авто-пинки включены" if nxt else "🔕 Авто-пинки выключены")
    txt, kb = await _render_prefs(db, user)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data == "agent:prefs_pace")
async def agent_prefs_pace_cb(callback: types.CallbackQuery, db) -> None:
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    uid = int(user["id"])
    cur = await repo.get_or_create_agent_profile(db, uid)
    order = ["calm", "balanced", "intense"]
    idx = order.index(cur["pace"]) if cur.get("pace") in order else 1
    nxt = order[(idx + 1) % len(order)]
    await repo.update_agent_profile(db, uid, pace=nxt)
    await callback.answer(f"Темп: {svc.PACE_LABELS[nxt]}")
    txt, kb = await _render_prefs(db, user)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data in {"agent:prefs_city", "agent:prefs_hobbies", "agent:prefs_culture"})
async def agent_prefs_input_start_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    prompts = {
        "agent:prefs_city": (DayAgentState.edit_city, "Напиши твой город (для культурной афиши и идей):"),
        "agent:prefs_hobbies": (DayAgentState.edit_hobbies, "Напиши увлечения через запятую (например: <code>чтение, гитара, прогулка</code>):"),
        "agent:prefs_culture": (DayAgentState.edit_culture, "Напиши культурные интересы через запятую (например: <code>выставки, кино, джаз, лекции</code>):"),
    }
    st, msg = prompts[callback.data]
    await state.set_state(st)
    await callback.message.answer(
        msg,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="agent:prefs")]]),
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(DayAgentState.edit_city, lambda m: bool(m.text and not m.text.startswith("/")))
async def agent_edit_city_msg(message: types.Message, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    raw = (message.text or "").strip()
    if raw.lower() not in {"отмена", "назад"}:
        await repo.update_agent_profile(db, int(user["id"]), city=raw)
    await state.clear()
    txt, kb = await _render_prefs(db, user)
    await message.answer(txt, reply_markup=kb, parse_mode="HTML")


@router.message(DayAgentState.edit_hobbies, lambda m: bool(m.text and not m.text.startswith("/")))
async def agent_edit_hobbies_msg(message: types.Message, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    raw = (message.text or "").strip()
    if raw.lower() not in {"отмена", "назад"}:
        items = [x.strip() for x in raw.split(",") if x.strip()]
        if items:
            await repo.update_agent_profile(db, int(user["id"]), hobbies=items)
    await state.clear()
    txt, kb = await _render_prefs(db, user)
    await message.answer(txt, reply_markup=kb, parse_mode="HTML")


@router.message(DayAgentState.edit_culture, lambda m: bool(m.text and not m.text.startswith("/")))
async def agent_edit_culture_msg(message: types.Message, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    raw = (message.text or "").strip()
    if raw.lower() not in {"отмена", "назад"}:
        items = [x.strip() for x in raw.split(",") if x.strip()]
        if items:
            await repo.update_agent_profile(db, int(user["id"]), culture_interests=items)
    await state.clear()
    txt, kb = await _render_prefs(db, user)
    await message.answer(txt, reply_markup=kb, parse_mode="HTML")


async def render_evening_review_view(
    db,
    user: Dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> Tuple[str, InlineKeyboardMarkup]:
    res = await svc.build_evening_review(db, user, now_utc=now_utc)
    rows: List[List[InlineKeyboardButton]] = []
    if int(res.get("open_tasks_count") or 0) > 0:
        rows.append([
            InlineKeyboardButton(
                text=f"➡️ Хвосты на завтра ({res['open_tasks_count']})",
                callback_data="agent:evening_rollover",
            )
        ])
    rows.append([
        InlineKeyboardButton(text="🗓 График на завтра", callback_data="agent:tomorrow"),
        InlineKeyboardButton(text="✍️ Заметка дня", callback_data="agent:evening_note"),
    ])
    rows.append([
        InlineKeyboardButton(text="🧭 Мой день", callback_data="agent:hub"),
        InlineKeyboardButton(text="⬅️ Меню", callback_data="main:menu"),
    ])
    return str(res["text_html"]), InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("evening"))
async def cmd_evening(message: types.Message, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    txt, kb = await render_evening_review_view(db, user)
    await message.answer(txt, reply_markup=kb, parse_mode="HTML")


@router.callback_query(lambda c: c.data == "agent:evening")
async def agent_evening_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    txt, kb = await render_evening_review_view(db, user)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data == "agent:evening_rollover")
async def agent_evening_rollover_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    tz = str(user.get("timezone") or "UTC")
    local_today = local_date_str(utc_now(), tz)
    tomorrow_d = (datetime.date.fromisoformat(local_today) + datetime.timedelta(days=1)).isoformat()
    moved = await repo.rollover_unfinished_day_plan_items(db, int(user["id"]), local_today, tomorrow_d)
    txt, kb = await render_evening_review_view(db, user)
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")
    await callback.answer(
        f"➡️ Перенесла задач на завтра: {moved}" if moved else "Открытых задач на перенос нет."
    )


@router.callback_query(lambda c: c.data == "agent:tomorrow")
async def agent_tomorrow_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    await state.clear()
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    tz = str(user.get("timezone") or "UTC")
    tomorrow_d = (datetime.date.fromisoformat(local_date_str(utc_now(), tz)) + datetime.timedelta(days=1)).isoformat()
    txt, kb = await render_agent_hub(
        db,
        user,
        now_utc=datetime.datetime.fromisoformat(f"{tomorrow_d}T06:00:00"),
        local_date_override=tomorrow_d,
    )
    await safe_edit(callback.message, txt, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(lambda c: c.data == "agent:evening_note")
async def agent_evening_note_start_cb(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    await state.set_state(DayAgentState.evening_note)
    await callback.message.answer(
        "Напиши короткую заметку или главную мысль сегодняшнего дня (сохраню в Дневник):",
        reply_markup=main_menu_keyboard(user),
    )
    await callback.answer()


@router.message(DayAgentState.evening_note, lambda m: bool(m.text and not m.text.startswith("/")))
async def agent_evening_note_msg(message: types.Message, state: FSMContext, db) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    raw = (message.text or "").strip()
    await state.clear()
    if not raw or raw.lower() in {"отмена", "назад"}:
        await message.answer("Заметку отменила.")
        return
    local_today = local_date_str(utc_now(), str(user.get("timezone") or "UTC"))
    await repo.create_journal_entry(
        db,
        user_id=int(user["id"]),
        entry_type="diary",
        entry_date=local_today,
        source="agent_evening",
        user_text=raw,
        title=raw[:80],
    )
    txt, kb = await render_evening_review_view(db, user)
    await message.answer(f"✍️ Заметку сохранила в Дневник.\n\n{txt}", reply_markup=kb, parse_mode="HTML")
