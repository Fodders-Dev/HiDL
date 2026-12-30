"""Рендер ответов на NL-запросы (сегодня, календарь, карма, дневник, гардероб, память, агент)."""

from __future__ import annotations

import datetime
import re
from typing import TYPE_CHECKING, Any, Callable, Optional

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from services.inbox_formatting import _esc
from services.inbox_parser import InboxParseResult
from services.inbox_queries_food import (
    _latest_advice_ids,
    _render_query_food,
    _render_query_kbju,
    _render_query_meal_check,
    _render_query_pantry,
    _render_query_shopping,
)
from utils.profile import is_student_mode
from utils.rows import rows_to_dicts
from utils.sender import clamp_telegram_text
from utils.time import format_date_display, format_time_local, local_date_str

if TYPE_CHECKING:
    from llm_client import LLMClient

_TODAY_FOOD_MORNING_RE = re.compile(
    r"(?iu)\b(?:завтрак\w*|поесть|съесть|покушать|приготов\w*|холодильник\w*|из\s+того\s+что\s+(?:есть\s+)?дома)\b"
)


def _hub():
    import services.inbox_service as _mod
    return _mod


async def _render_query_today(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    h = _hub()
    if not is_student_mode(user) and _TODAY_FOOD_MORNING_RE.search(raw_text or ""):
        now = now_utc or h.utc_now()
        tz = user.get("timezone") or "UTC"
        d_today = local_date_str(now, tz)
        uid_i = int(user["id"])
        events = await h.calendar_service.get_unified_events_range(db, uid_i, d_today, d_today)
        plan_items = rows_to_dicts(await h.repo.list_day_plan_items(db, uid_i, d_today))
        open_tasks = [t for t in plan_items if not t.get("done")]
        meal_slot = "breakfast" if "завтрак" in (raw_text or "").casefold() else "normal"
        picked = await h.kitchen_ai.suggest_meals_now(
            db,
            user,
            meal_slot=(meal_slot if meal_slot == "breakfast" else None),
            limit=2,
            now_utc=now,
        )
        lines = [f"☀️ <b>Утренний брифинг на {format_date_display(d_today)}</b>"]
        if events:
            lines.append("\n🗓 <b>Встречи и слоты:</b>")
            for ev in events[:5]:
                when = "Весь день" if ev.get("is_all_day") else f"{ev.get('start_time')}–{ev.get('end_time')}"
                lines.append(f"• {when} — {_esc(ev.get('title'))}")
        if open_tasks:
            lines.append(f"\n🎯 <b>Главное по плану ({len(open_tasks)} откр.):</b>")
            for t in open_tasks[:3]:
                lines.append(f"• {'❗️ ' if t.get('is_important') else ''}{_esc(t.get('title'))}")
        elif not events:
            lines.append("\n🗓 На сегодня свободный день и открытых задач пока нет.")

        suggs = picked.get("suggestions") or []
        slot_lbl = "На завтрак из холодильника" if meal_slot == "breakfast" else "Быстро поесть из холодильника"
        if suggs:
            lines.append(f"\n🍳 <b>{slot_lbl}:</b>")
            for s in suggs:
                rec = s.get("recipe") or {}
                miss_n = len(s.get("missing") or [])
                miss_txt = "✅ всё дома" if miss_n == 0 else f"не хватает {miss_n}"
                lines.append(
                    f"• <b>{_esc(rec.get('title'))}</b> · {int(rec.get('time_minutes') or 15)} мин ({miss_txt})"
                )
        kb_rows: list[list[InlineKeyboardButton]] = [
            [
                InlineKeyboardButton(text="📅 Полный /today", callback_data="today:menu"),
                InlineKeyboardButton(text="🍳 Что приготовить?", callback_data="kitchen:quick_pick"),
            ],
            [InlineKeyboardButton(text="❄️ Холодильник", callback_data="kitchen:fridge")],
        ]
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows), {"query_type": "today"}

    from utils.today import render_today

    txt, kb = await render_today(db, user)
    return txt, kb, {"query_type": "today"}


async def _render_query_calendar(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    h = _hub()
    now = now_utc or h.utc_now()
    tz = user.get("timezone") or "UTC"
    d_today = local_date_str(now, tz)
    d_tomorrow = (datetime.date.fromisoformat(d_today) + datetime.timedelta(days=1)).isoformat()
    events = await h.calendar_service.get_unified_events_range(db, int(user["id"]), d_today, d_tomorrow)
    today_evs = [e for e in events if e.get("event_date") == d_today]
    tom_evs = [e for e in events if e.get("event_date") == d_tomorrow]
    lines = [f"🗓 <b>Календарь на {format_date_display(d_today)} и завтра</b>"]
    if not events:
        lines.append("\nНа ближайшие два дня событий не запланировано.")
    if today_evs:
        lines.append("\n<b>Сегодня:</b>")
        for ev in today_evs[:8]:
            when = "Весь день" if ev.get("is_all_day") else f"{ev.get('start_time')}–{ev.get('end_time')}"
            lines.append(f"• {when} — {_esc(ev.get('title'))}")
    if tom_evs:
        lines.append("\n<b>Завтра:</b>")
        for ev in tom_evs[:8]:
            when = "Весь день" if ev.get("is_all_day") else f"{ev.get('start_time')}–{ev.get('end_time')}"
            lines.append(f"• {when} — {_esc(ev.get('title'))}")
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🗓 Расписание", callback_data="sched:home"),
                InlineKeyboardButton(text="🔄 Синхр.", callback_data="sched:sync"),
            ],
            [InlineKeyboardButton(text="⬅️ Меню", callback_data="main:menu")],
        ]
    )
    return "\n".join(lines), kb, {"query_type": "calendar"}


async def _render_query_karma(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    h = _hub()
    now = now_utc or h.utc_now()
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    state = await h.repo.get_or_create_karma_state(db, int(user["id"]))
    events = await h.repo.list_karma_events(db, int(user["id"]), limit=5)
    checkins = await h.repo.list_pulse_checkins_for_date(db, int(user["id"]), local_date)
    eff = h.pulse_service.get_effective_schedule(user, local_date)
    txt = h.karma_service.format_karma_screen(
        user, state, events, checkins, now_utc=now, effective_schedule=eff
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🌙 Открыть «Сон и карма»", callback_data="pulse:hub"),
                InlineKeyboardButton(text="🧠 Портрет привычек", callback_data="pulse:portrait"),
            ],
            [InlineKeyboardButton(text="💡 Совет сейчас", callback_data="advice:more")],
        ]
    )
    return txt, kb, {"query_type": "karma"}


async def _render_query_advice(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    h = _hub()
    is_more = parsed.query_term.strip().lower() == "more"
    prev_ids = _latest_advice_ids(recent_context) if is_more else set()
    reply_html, meta = await h.advice_service.build_situational_advice_reply(
        db,
        user,
        user_text="" if is_more else raw_text,
        reply_context="" if is_more else reply_context,
        recent_context=None if is_more else recent_context,
        llm_client_instance=llm_client_instance,
        exclude_ids=prev_ids,
        now_utc=now_utc,
    )
    card = meta.get("card") or {}
    if card.get("id"):
        prev_ids.add(str(card["id"]))
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💡 Ещё совет", callback_data="advice:more"),
                InlineKeyboardButton(text="📅 Сегодня", callback_data="today:menu"),
            ],
            [InlineKeyboardButton(text="🌙 Сон и карма", callback_data="pulse:hub")],
        ]
    )
    return reply_html, kb, {"query_type": "advice", "shown_advice_ids": sorted(prev_ids)}


async def _render_query_diary(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    h = _hub()
    term = (parsed.query_term or "").strip()
    notes = await h.repo.search_user_notes(db, user["id"], term, limit=8)
    header = (
        f"🔍 <b>Нашла по запросу «{_esc(term)}»:</b>"
        if term
        else "📓 <b>Последние записи дневника:</b>"
    )
    lines = [header]
    if not notes:
        lines.append("Пока ничего похожего не нашла.")
    else:
        for idx, item in enumerate(notes, 1):
            d = format_date_display(item.get("entry_date") or "")
            src_icon = "🎙" if item.get("source") == "voice" else "💬"
            txt = (item.get("user_text") or item.get("title") or "").strip()
            if len(txt) > 160:
                txt = txt[:157] + "..."
            lines.append(f"{idx}. {d} {src_icon} {_esc(txt)}")
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📓 Открыть дневник", callback_data="diary:tab:diary")],
            [InlineKeyboardButton(text="⬅️ Меню", callback_data="main:menu")],
        ]
    )
    return "\n".join(lines), kb, {"query_type": "diary", "query_term": term}


async def _render_query_wardrobe(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    h = _hub()
    if is_student_mode(user):
        return (
            "Режим «Ученик» сейчас сфокусирован на учёбе — раздел гардероба доступен в основном режиме.",
            None,
            {"query_type": "wardrobe"},
        )
    res = await h.wardrobe_service.suggest_daily_outfit(
        db, user, occasion=raw_text, llm_client_instance=llm_client_instance, now_utc=now_utc
    )
    if not res.get("ok"):
        err = res.get("error")
        msg = (
            "🧺 Все вещи сейчас в стирке! Отметь постиранные в Гардеробе."
            if err == "laundry_only"
            else "👗 В гардеробе пока нет вещей. Пришли фото одежды в чат с подписью «гардероб» или открой раздел."
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="➕ Добавить вещь", callback_data="wardrobe:add"),
                    InlineKeyboardButton(text="👗 Гардероб", callback_data="wardrobe:hub"),
                ],
            ]
        )
        return msg, kb, {"query_type": "wardrobe"}

    items = list(res["items"])
    photo_ids = [
        str(it["telegram_file_id"]) for it in items if str(it.get("telegram_file_id") or "").strip()
    ][:6]
    lines = [
        f"✨ <b>Образ дня</b> ({_esc(res['weather']['label'])})",
        _esc(res["reason"]),
        "",
    ]
    for it in items:
        c_emoji = h.wardrobe_service.WARDROBE_CAT_LABELS.get(it["category"], "👕").split(" ")[0]
        ph_tag = " 📸" if it.get("telegram_file_id") else ""
        lines.append(f"• {c_emoji} <b>{_esc(it['title'])}</b>{ph_tag}")
    tok = "-".join(str(int(it["id"])) for it in items[:6])
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="👕 Надеваю это", callback_data=f"wardrobe:wear:{tok}"),
                InlineKeyboardButton(text="🔄 Другой вариант", callback_data=f"wardrobe:outfit_alt:{tok}"),
            ],
            [InlineKeyboardButton(text="👗 Открыть гардероб", callback_data="wardrobe:hub")],
        ]
    )
    return "\n".join(lines), kb, {"query_type": "wardrobe", "media_file_ids": photo_ids}


async def _render_query_vault(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    h = _hub()
    res = await h.life_vault_service.answer_vault_query(db, user, raw_text)
    kind_hint = str(res.get("kind_hint") or "place")
    rows_kb = [
        [
            InlineKeyboardButton(text="🧠 Открыть раздел", callback_data=f"vault:list:{kind_hint}:0"),
            InlineKeyboardButton(text="🔎 Поиск", callback_data="vault:search"),
        ],
    ]
    if not res.get("found"):
        rows_kb.append([InlineKeyboardButton(text="➕ Запомнить сейчас", callback_data=f"vault:add:{kind_hint}")])
    rows_kb.append([InlineKeyboardButton(text="🏠 Память дома", callback_data="vault:hub")])
    top_fid = str(res.get("top_file_id") or "").strip()
    return (
        res["text"],
        InlineKeyboardMarkup(inline_keyboard=rows_kb),
        {"query_type": "vault", "media_file_ids": ([top_fid] if top_fid else [])},
    )


async def _render_query_culture(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    from handlers import day_agent as day_agent_handler

    txt, kb = await day_agent_handler.render_culture_picks(
        db, user, now_utc=now_utc, user_request=raw_text
    )
    return txt, kb, {"query_type": "culture"}


async def _render_query_agent(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    from handlers import day_agent as day_agent_handler

    h = _hub()
    adj = h.day_agent_service.parse_agent_adjustment(raw_text)
    if adj:
        op = adj.get("op")
        adj_note = ""
        if op == "shift":
            res = await h.day_agent_service.shift_blocks_from(
                db,
                user,
                delta_minutes=int(adj.get("delta_minutes") or 30),
                from_hhmm=adj.get("from_hhmm"),
                now_utc=now_utc,
            )
            cnt = int(res.get("shifted_count") or 0)
            delta = int(res.get("delta_minutes") or 0)
            sign = "+" if delta >= 0 else ""
            adj_note = (
                f"⏰ <i>Сдвинула блоков: {cnt} ({sign}{delta} мин) — обновлённый график ниже:</i>\n\n"
                if cnt
                else "ℹ️ <i>Подходящих открытых блоков для сдвига не нашлось — показываю текущий график:</i>\n\n"
            )
        elif op == "replace":
            res = await h.day_agent_service.skip_or_replace_block_by_query(
                db,
                user,
                target_kind=adj.get("target_kind"),
                query=str(adj.get("query") or ""),
                replace_with_rest=bool(adj.get("replace_with_rest")),
                now_utc=now_utc,
            )
            if res.get("ok"):
                old_t = _esc(res.get("old_title") or "блок")
                adj_note = (
                    f"🛋 <i>Заменила «{old_t}» на отдых и восстановление:</i>\n\n"
                    if res.get("mode") == "replaced_rest"
                    else f"⏭ <i>Пропустила блок «{old_t}»:</i>\n\n"
                )
            else:
                adj_note = "ℹ️ <i>Такой открытый блок не найден в расписании на сегодня — график ниже:</i>\n\n"
        elif op == "add":
            res = await h.day_agent_service.add_quick_block_from_text(
                db,
                user,
                title=str(adj.get("title") or "Дело"),
                start_hhmm=str(adj.get("start_hhmm") or "18:00"),
                duration_min=int(adj.get("duration_min") or 60),
                block_kind=str(adj.get("block_kind") or "task"),
                now_utc=now_utc,
            )
            blk = res.get("block") or {}
            adj_note = f"✅ <i>Добавила в график {blk.get('start_time')}–{blk.get('end_time')}: {_esc(blk.get('title'))}</i>\n\n"

        txt, kb = await day_agent_handler.render_agent_hub(db, user, now_utc=now_utc, force_rebuild=False)
        return clamp_telegram_text(adj_note + txt), kb, {"query_type": "agent", "adjustment": op}

    low_q = (raw_text or "").casefold()
    want_rebuild = any(k in low_q for k in ("остаток дня", "до сна", "на остаток", "на вечер", "пересобер"))
    want_full_hub = want_rebuild or any(k in low_q for k in ("расписан", "весь день", "график", "агент дня"))
    tz_str = str(user.get("timezone") or "UTC")
    local_d = local_date_str(now_utc, tz_str)
    now_hhmm = format_time_local(now_utc, tz_str)
    local_hour = int(now_hhmm.split(":")[0]) if ":" in now_hhmm else 12
    if not want_full_hub and local_hour >= 5:
        plan = await h.day_agent_service.build_day_schedule(db, user, local_date=local_d, now_utc=now_utc)
        active_blk, _, _ = h.day_agent_service.get_current_and_next_block(plan["blocks"], now_hhmm)
        if active_blk:
            card = await day_agent_handler.render_block_playbook_card(db, user, int(active_blk["id"]))
            if card:
                return card[0], card[1], {"query_type": "agent", "block_id": int(active_blk["id"])}
    txt, kb = await day_agent_handler.render_agent_hub(
        db, user, now_utc=now_utc, force_rebuild=want_rebuild
    )
    if 0 <= local_hour < 5:
        txt = (
            f"🌙 <i>Сейчас {now_hhmm} ночи — лучше отдохнуть и поспать; на наступивший день график готов ниже:</i>\n\n"
            + txt
        )
    return clamp_telegram_text(txt), kb, {"query_type": "agent"}


async def _render_query_fallback(
    _db,
    _user: dict[str, Any],
    parsed: InboxParseResult,
    _raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    fallback_reply = _esc(parsed.reply_text) if parsed.reply_text else (
        "Не совсем поняла, где искать. Могу открыть план на сегодня или дневник."
    )
    return (
        fallback_reply,
        InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="📓 Открыть дневник", callback_data="diary:tab:diary")],
                [InlineKeyboardButton(text="⬅️ Меню", callback_data="main:menu")],
            ]
        ),
        {"query_type": "none"},
    )


_QUERY_RENDERERS: dict[str, Callable[..., Any]] = {
    "today": _render_query_today,
    "calendar": _render_query_calendar,
    "karma": _render_query_karma,
    "pantry": _render_query_pantry,
    "advice": _render_query_advice,
    "shopping": _render_query_shopping,
    "food": _render_query_food,
    "diary": _render_query_diary,
    "kbju": _render_query_kbju,
    "meal_check": _render_query_meal_check,
    "wardrobe": _render_query_wardrobe,
    "vault": _render_query_vault,
    "culture": _render_query_culture,
    "agent": _render_query_agent,
}


async def _build_query_response(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    qt = parsed.query_type
    if is_student_mode(user) and qt in {"shopping", "pantry", "food"}:
        return (
            "В режиме «Ученик» бытовые списки скрыты. Если это идея или дело для себя, напиши её обычным сообщением — я сохраню в дневник или план.",
            None,
            {"query_type": "hidden_household"},
        )
    renderer = _QUERY_RENDERERS.get(qt, _render_query_fallback)
    return await renderer(
        db,
        user,
        parsed,
        raw_text,
        reply_context=reply_context,
        llm_client_instance=llm_client_instance,
        now_utc=now_utc,
        recent_context=recent_context,
    )
