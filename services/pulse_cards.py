"""Карточки, клавиатуры, контекст слотов и безопасная отправка сообщений Пульса."""

from __future__ import annotations

import datetime
from typing import TYPE_CHECKING, Any, Dict, Optional, Tuple

from services.pulse_copy import (
    SLOT_TITLES,
    SUGGEST_DISABLE_SLOTS,
    _build_pulse_slot_text,
    _extract_open_thread,
)
from utils.profile import get_disabled_pulse_slots, is_student_mode
from utils.time import local_date_plus_days

if TYPE_CHECKING:
    from aiogram import Bot
    from aiogram.types import InlineKeyboardMarkup


def _hub():
    import services.pulse_service as _mod

    return _mod


def _card_ref(checkin: Optional[Dict[str, Any]]) -> Tuple[Optional[int], Optional[int]]:
    row = checkin or {}
    return row.get("card_chat_id"), row.get("card_message_id")


def _transition_snapshot(checkin: Dict[str, Any]) -> Dict[str, Any]:
    """Fields that make a scheduled-send CAS fail after any newer state/card update."""
    names = ("status", "ping_count", "snooze_count", "next_ping_at_utc", "card_chat_id", "card_message_id")
    return {name: checkin.get(name) for name in names if name in checkin}


async def _already_resolved_result(
    db, user: Dict[str, Any], checkin: Dict[str, Any], *, is_wake: bool = False
) -> Dict[str, Any]:
    hub = _hub()
    state = await hub.repo.get_or_create_karma_state(db, int(user["id"]))
    raw_score = state.get("score")
    score = int(70 if raw_score is None else raw_score)
    status = str(checkin.get("status") or "")
    return {
        "ok": True,
        "already_resolved": True,
        "already_done": status == "done",
        "status": status,
        "checkin": checkin,
        "previous_card": _card_ref(checkin),
        "is_wake": is_wake or str(checkin.get("slot_key") or "") == "wake",
        "karma": {
            "score_after": score,
            "delta": 0,
            "mode": hub.karma_service.get_karma_mode(score, user),
        },
    }


async def _clear_saved_card(bot, card_ref: Tuple[Optional[int], Optional[int]]) -> None:
    chat_id, message_id = card_ref
    if chat_id is None or message_id is None:
        return
    from utils.sender import safe_delete_or_clear_markup

    await safe_delete_or_clear_markup(bot, chat_id, message_id)


async def _gather_slot_context(
    db, user: Dict[str, Any], local_date: str, slot_key: str
) -> Dict[str, Any]:
    hub = _hub()
    ctx: Dict[str, Any] = {}
    if slot_key == "wake" and not is_student_mode(user):
        try:
            mem = await hub.repo.get_or_create_profile_memory(db, int(user["id"]))
            portrait = str((dict(mem) if mem else {}).get("portrait_text") or "")
            thread = _extract_open_thread(portrait)
            if thread:
                ctx["open_thread"] = thread
        except Exception:
            pass
    if slot_key in {"wake", "winddown", "afternoon"}:
        await hub.repo.sync_overdue_day_plan_items(db, int(user["id"]), local_date)
        plan_items = await hub.repo.list_day_plan_items(db, int(user["id"]), local_date)
        pending_items = [dict(i) for i in plan_items if not i["done"]]
        ctx["pending_titles"] = [str(i.get("title") or "") for i in pending_items if i.get("title")]
        ctx["pending_count"] = len(pending_items)
    if slot_key in {"dinner", "winddown"}:
        shop_rows = await hub.repo.list_shopping_items(db, int(user["id"]), scope="household")
        unbought = [dict(r) for r in shop_rows if not r["is_bought"]]
        ctx["unbought_count"] = len(unbought)
    if slot_key in {"wake", "breakfast", "lunch", "dinner"}:
        from services import kitchen_ai

        raw_meal_rows = await hub.repo.get_meal_plan_for_date(db, int(user["id"]), local_date)
        meal_rows = await kitchen_ai.filter_meal_plan_rows_for_user(
            db, int(user["id"]), raw_meal_rows
        )
        if slot_key == "wake":
            bfast = next(
                (m for m in meal_rows if m.get("meal_slot") == "breakfast" and m.get("status") != "cooked"),
                None,
            )
            if bfast:
                ctx["planned_breakfast"] = bfast
        else:
            meal = next(
                (m for m in meal_rows if m.get("meal_slot") == slot_key and m.get("status") != "cooked"),
                None,
            )
            if meal:
                ctx["planned_meal"] = meal
    if slot_key in SUGGEST_DISABLE_SLOTS and slot_key not in get_disabled_pulse_slots(user):
        try:
            d_end = datetime.date.fromisoformat(local_date)
            d_start = (d_end - datetime.timedelta(days=6)).isoformat()
            recent_rows = await hub.repo.list_pulse_checkins_range(db, int(user["id"]), d_start, local_date)
            misses = sum(
                1
                for r in recent_rows
                if str(r.get("slot_key") or "") == slot_key
                and str(r.get("status") or "") in {"ignored", "skipped"}
            )
            if misses >= 3:
                ctx["suggest_disable_slot"] = True
        except Exception:
            pass
    return ctx


def _build_pulse_slot_keyboard(
    cid: int,
    slot_key: str,
    *,
    suggest_disable_slot: bool = False,
) -> InlineKeyboardMarkup:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    if slot_key == "wake":
        rows = [
            [InlineKeyboardButton(text="☀️ Я встал", callback_data=f"pulse:done:{cid}")],
            [
                InlineKeyboardButton(text="⏰ Ещё 10 мин", callback_data=f"pulse:snooze:{cid}:10"),
                InlineKeyboardButton(text="⏭ Пропустить", callback_data=f"pulse:skip:{cid}"),
            ],
        ]
    elif slot_key == "breakfast":
        rows = [
            [
                InlineKeyboardButton(text="✅ Позавтракал", callback_data=f"pulse:done:{cid}"),
                InlineKeyboardButton(text="➕ Записать в КБЖУ", callback_data="kbju:add"),
            ],
            [
                InlineKeyboardButton(text="🍳 Что приготовить?", callback_data="kitchen:quick_pick"),
                InlineKeyboardButton(text="⏰ Через 30 мин", callback_data=f"pulse:snooze:{cid}:30"),
            ],
            [
                InlineKeyboardButton(text="⏭ Пропустить", callback_data=f"pulse:skip:{cid}"),
            ],
        ]
    elif slot_key == "lunch":
        rows = [
            [
                InlineKeyboardButton(text="✅ Поел", callback_data=f"pulse:done:{cid}"),
                InlineKeyboardButton(text="➕ Записать в КБЖУ", callback_data="kbju:add"),
            ],
            [
                InlineKeyboardButton(text="🍳 Что приготовить?", callback_data="kitchen:quick_pick"),
                InlineKeyboardButton(text="⏰ Через 30 мин", callback_data=f"pulse:snooze:{cid}:30"),
            ],
            [
                InlineKeyboardButton(text="⏭ Пропустить", callback_data=f"pulse:skip:{cid}"),
            ],
        ]
    elif slot_key == "afternoon":
        rows = [
            [InlineKeyboardButton(text="💧 Вода + в строю", callback_data=f"pulse:done:{cid}")],
            [
                InlineKeyboardButton(text="📋 План дня", callback_data="dplan:list"),
                InlineKeyboardButton(text="⏰ Через 30 мин", callback_data=f"pulse:snooze:{cid}:30"),
            ],
            [
                InlineKeyboardButton(text="⏭ Пропустить", callback_data=f"pulse:skip:{cid}"),
                InlineKeyboardButton(text="🆘 Нет сил", callback_data="help:menu"),
            ],
        ]
    elif slot_key == "dinner":
        rows = [
            [
                InlineKeyboardButton(text="✅ Поужинал", callback_data=f"pulse:done:{cid}"),
                InlineKeyboardButton(text="➕ Записать в КБЖУ", callback_data="kbju:add"),
            ],
            [
                InlineKeyboardButton(text="🍳 Что приготовить?", callback_data="kitchen:quick_pick"),
                InlineKeyboardButton(text="🛒 Покупки", callback_data="kitchen:shoplist"),
            ],
            [
                InlineKeyboardButton(text="⏰ Через 30 мин", callback_data=f"pulse:snooze:{cid}:30"),
                InlineKeyboardButton(text="⏭ Пропустить", callback_data=f"pulse:skip:{cid}"),
            ],
        ]
    elif slot_key == "winddown":
        rows = [
            [
                InlineKeyboardButton(text="➡️ Перенести хвосты", callback_data=f"pulse:rollover:{cid}"),
                InlineKeyboardButton(text="📋 План дня", callback_data="dplan:list"),
            ],
            [
                InlineKeyboardButton(text="🪥 Зубы почистил", callback_data=f"pulse:hygiene:{cid}:teeth"),
                InlineKeyboardButton(text="✅ Сворачиваю день", callback_data=f"pulse:done:{cid}"),
            ],
            [
                InlineKeyboardButton(text="⏰ Ещё 20 мин", callback_data=f"pulse:snooze:{cid}:20"),
                InlineKeyboardButton(text="⏭ Пропустить", callback_data=f"pulse:skip:{cid}"),
            ],
        ]
    elif slot_key == "bedtime":
        rows = [
            [InlineKeyboardButton(text="🌙 Убрал мобилу, ложусь", callback_data=f"pulse:bedtime_ok:{cid}")],
            [
                InlineKeyboardButton(text="⏰ Ещё 20 мин", callback_data=f"pulse:snooze:{cid}:20"),
                InlineKeyboardButton(text="😅 Позже (+45 мин)", callback_data=f"pulse:snooze:{cid}:45"),
            ],
        ]
    else:
        rows = [
            [InlineKeyboardButton(text="✅ Сделал", callback_data=f"pulse:done:{cid}")],
            [
                InlineKeyboardButton(text="⏰ Ещё 20 мин", callback_data=f"pulse:snooze:{cid}:20"),
                InlineKeyboardButton(text="⏭ Пропустить", callback_data=f"pulse:skip:{cid}"),
            ],
        ]
    if suggest_disable_slot and slot_key in SUGGEST_DISABLE_SLOTS:
        slot_title = SLOT_TITLES.get(slot_key, slot_key)
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🔕 Отключить «{slot_title}»",
                    callback_data=f"pulse:slot_off:{slot_key}",
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_pulse_message(
    checkin: Dict[str, Any],
    karma_state: Dict[str, Any],
    *,
    level: int,
    is_snooze_reminder: bool = False,
    context: Optional[Dict[str, Any]] = None,
    user: Optional[Dict[str, Any]] = None,
    wellness: Optional[Dict[str, Any]] = None,
    suggest_disable_slot: bool = False,
) -> Tuple[str, InlineKeyboardMarkup]:
    """Собрать текст и кнопки для чек-ина Пульса с учётом кармы, стиля и уровня."""
    cid = int(checkin["id"])
    slot_key = str(checkin.get("slot_key") or "")
    text = _build_pulse_slot_text(
        checkin,
        karma_state,
        level=level,
        is_snooze_reminder=is_snooze_reminder,
        context=context,
        user=user,
        wellness=wellness,
    )
    show_slot_off = bool(suggest_disable_slot or (context or {}).get("suggest_disable_slot"))
    kb = _hub()._build_pulse_slot_keyboard(cid, slot_key, suggest_disable_slot=show_slot_off)
    return text, kb


def build_wake_checklist_keyboard(
    checkin_id: int,
    meta: Optional[Dict[str, Any]] = None,
    *,
    is_student: bool = False,
) -> InlineKeyboardMarkup:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    m = meta or {}
    water_mark = "✅" if m.get("water_done") else "⬜️"
    teeth_mark = "✅" if m.get("teeth_done") else "⬜️"
    rows = [
        [
            InlineKeyboardButton(
                text=f"{water_mark} 💧 Стакан воды (+2)",
                callback_data=f"pulse:hygiene:{checkin_id}:water",
            ),
            InlineKeyboardButton(
                text=f"{teeth_mark} 🪥 Почистил зубы (+2)",
                callback_data=f"pulse:hygiene:{checkin_id}:teeth",
            ),
        ],
    ]
    if not is_student:
        rows.append(
            [
                InlineKeyboardButton(text="🥣 Записать завтрак", callback_data="kbju:add"),
                InlineKeyboardButton(text="🍳 Что на завтрак?", callback_data="kitchen:quick_pick"),
            ]
        )
    rows.append([InlineKeyboardButton(text="📅 План на сегодня", callback_data="today:menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _safe_bot_send(
    bot: Bot,
    user: Dict[str, Any],
    local_date: str,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    *,
    db=None,
) -> Optional[Any]:
    telegram_id = user.get("telegram_id")
    if not telegram_id:
        return None
    hub = _hub()
    try:
        return await bot.send_message(chat_id=telegram_id, text=text, reply_markup=reply_markup)
    except Exception as exc:
        if type(exc).__name__ == "TelegramForbiddenError" and db is not None and user.get("id"):
            pause_until = local_date_plus_days(
                hub.utc_now(), str(user.get("timezone") or "UTC"), 30
            )
            try:
                await hub.repo.set_user_pause(db, int(user["id"]), pause_until)
            except Exception:
                pass
        return None
