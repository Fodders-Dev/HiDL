"""Форматирование карточек, строк действий и клавиатур входящих сообщений."""

from __future__ import annotations

import html
import json
import re
from typing import Any, Optional

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from services import karma_service
from services.inbox_parser import (
    is_disrupted_routine_signal,
    is_meal_profile_change_signal,
    is_sick_signal,
)
from utils.pantry import format_quantity
from utils.profile import MODULE_META, is_karma_enabled, is_module_enabled, is_student_mode
from utils.sender import clamp_telegram_text
from utils.time import format_date_display, local_date_str, utc_now

_ITEM_KIND_TO_MODULE: dict[str, str] = {
    "expense": "home",
    "bill": "home",
    "home_task": "home",
    "supply": "home",
    "vault": "home",
    "wardrobe": "home",
    "pantry_add": "kitchen",
    "pantry_use": "kitchen",
    "pantry_expiry": "kitchen",
    "shopping": "kitchen",
    "recipe_add": "kitchen",
    "meal_log": "wellness",
    "pending_meal": "wellness",
    "profile_update": "wellness",
    "weight": "wellness",
    "workout": "wellness",
    "med": "wellness",
    "household_request": "family",
}

_DIARY_FATIGUE_RE = re.compile(
    r"(?iu)\b(?:устал\w*|выжат\w*|выгорел\w*|нет\s+сил|мало\s+сил|не\s+до\s+слежки\s+за\s+собой)\b"
)

KIND_LABELS = {
    "task": ("✅", "Задача"),
    "reminder": ("🔔", "Напоминание"),
    "calendar_event": ("📅", "Календарь"),
    "shopping": ("🛒", "Покупки"),
    "shopping_remove": ("🗑", "Убрано из покупок"),
    "pantry_add": ("🧊", "В холодильник"),
    "pantry_remove": ("🍽", "Убрано из холодильника"),
    "pantry_expiry": ("⏳", "Срок годности"),
    "recipe_add": ("📖", "Рецепт"),
    "pulse_log": ("💓", "Режим и карма"),
    "pulse_slot_toggle": ("🔕", "Слот Пульса"),
    "profile_update": ("⚙️", "Профиль и ритм"),
    "rollover_tasks": ("➡️", "Перенос хвостов"),
    "shift_bedtime": ("🌙", "Сдвиг отбоя"),
    "shift_wake": ("⏰", "Подъём"),
    "task_delete": ("🗑", "Удалена задача"),
    "reminder_delete": ("🗑", "Удалено напоминание"),
    "meal_log": ("🔥", "КБЖУ"),
    "weight_log": ("⚖", "Весы"),
    "workout_log": ("🏋️", "Тренировка"),
    "pending_meal": ("🍽", "Уточнить еду"),
    "expense": ("💸", "Трата"),
    "diary": ("📓", "Дневник"),
    "idea": ("💡", "Идея"),
    "done": ("✔", "Сделано"),
    "pending_clarification": ("❓", "Уточнить"),
    "ea_reschedule_event": ("📅", "Перенос встречи"),
    "ea_delete_event": ("🗑", "Удаление встречи"),
    "ea_replan_week": ("🗓", "Перекройка недели"),
    "ea_update_pref": ("⚙️", "Изменение настройки"),
}


def _esc(value: Any) -> str:
    return html.escape(str(value or ""))


def _load_payload(action: dict[str, Any]) -> dict[str, Any]:
    raw = action.get("payload_json")
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _format_amount(amount: Any) -> str:
    try:
        val = float(amount)
    except (TypeError, ValueError):
        return str(amount or 0)
    return str(int(val)) if val.is_integer() else f"{val:g}"


def _format_action_line(action: dict[str, Any]) -> str:
    kind = action.get("item_kind") or "diary"
    icon, label = KIND_LABELS.get(kind, ("📝", "Запись"))
    raw_title = str(action.get("title") or "").strip()
    if len(raw_title) > 240:
        raw_title = raw_title[:239].rstrip() + "…"
    title = _esc(raw_title)
    payload = _load_payload(action)

    if kind == "reminder":
        d = payload.get("resolved_date")
        t = payload.get("resolved_time")
        when = f"{format_date_display(d)} {t}".strip() if d else (t or "")
        return f"{icon} {label}: {title}" + (f" — {when}" if when else "")
    if kind == "calendar_event":
        d = payload.get("resolved_date")
        st_t = payload.get("start_time") or ""
        en_t = payload.get("end_time") or ""
        span = f"{st_t}–{en_t}" if st_t and en_t else st_t
        when = f"{format_date_display(d)} {span}".strip() if d else span
        g_note = " (Google Calendar)" if payload.get("google_synced") else ""
        return f"{icon} {label}: {title}" + (f" — {when}" if when else "") + g_note
    if kind == "shopping":
        qty = payload.get("quantity", 1)
        unit = payload.get("unit", "шт")
        return f"{icon} {label}: {title} ({_esc(format_quantity(qty, unit))})"
    if kind == "expense":
        amt_str = _format_amount(payload.get("amount", 0))
        cat = _esc(payload.get("category") or action.get("title") or "другое")
        over_note = ""
        if payload.get("limit_exceeded"):
            over_note = f" ⚠️ (лимит {_format_amount(payload.get('cat_limit', 0))} ₽ превышен: {_format_amount(payload.get('spent_month', 0))} ₽)"
        return f"💸 Трата: {amt_str} ₽ ({cat}){over_note}"
    if kind == "shopping_remove":
        if action.get("status") == "skipped" or payload.get("not_found"):
            return f"ℹ️ Не нашла «{title}» в покупках"
        return f"🗑 Убрала из покупок: {title}"
    if kind == "pantry_add":
        qty = payload.get("quantity", 1)
        unit = payload.get("unit", "шт")
        synced = " (и вычеркнула из покупок)" if payload.get("synced_shopping_item") else ""
        if payload.get("merged") and payload.get("total_amount") is not None:
            tot_u = str(payload.get("total_unit") or unit)
            return (
                f"🧊 В холодильник: {title} (+{_esc(format_quantity(qty, unit))} → "
                f"всего {_esc(format_quantity(payload['total_amount'], tot_u))}){synced}"
            )
        return f"🧊 В холодильник: {title} ({_esc(format_quantity(qty, unit))}){synced}"
    if kind == "recipe_add":
        ing_cnt = int(payload.get("ingredients_count") or 0)
        t_min = int(payload.get("time_minutes") or 0)
        details = [f"{ing_cnt} ингр." if ing_cnt else "", f"{t_min} мин" if t_min else ""]
        details_txt = ", ".join(d for d in details if d)
        suffix = f" ({details_txt})" if details_txt else ""
        return f"📖 Рецепт сохранён: {title}{suffix}"
    if kind == "pantry_remove":
        if action.get("status") == "skipped" or payload.get("not_found"):
            return f"ℹ️ Не нашла «{title}» в холодильнике"
        if payload.get("partial") and payload.get("deducted") is not None:
            unit = str(payload.get("unit") or "шт")
            ded_txt = _esc(format_quantity(float(payload["deducted"]), unit))
            rem_txt = _esc(format_quantity(float(payload.get("remaining") or 0), unit))
            return f"🍽 Списала из холодильника: {title} (−{ded_txt}, осталось {rem_txt})"
        return f"🍽 Убрала из холодильника: {title}"
    if kind == "pulse_log":
        delta = int(payload.get("delta") or 0)
        score_after = payload.get("score_after")
        already_resolved = bool(payload.get("already_resolved"))
        grace_refunded = bool(payload.get("grace_refunded"))
        prev_status = str(payload.get("prev_status") or "")
        late_wake_recorded = bool(payload.get("late_wake_recorded"))
        local_time = str(payload.get("local_time") or "").strip()

        if grace_refunded:
            time_prefix = f"{_esc(local_time)}, " if local_time else ""
            if delta > 0 and score_after is not None:
                return (
                    f"💓 Режим: {title} — отмечено ({time_prefix}штраф возвращён +{delta} кармы → {score_after}/100)"
                )
            return f"💓 Режим: {title} — отмечено вовремя ({time_prefix}без штрафа)"

        if already_resolved and prev_status in {"missed", "ignored"}:
            if payload.get("had_early_calendar_event"):
                return (
                    f"💓 Режим: судя по календарю, занятия уже начались — "
                    f"отметила подъём и сняла ночной режим (карма за старый слот не трогала)."
                )
            if late_wake_recorded:
                t_part = f" в {_esc(local_time)}" if local_time else ""
                return (
                    f"💓 Режим: «{title}» уже был пропущен раньше (карма без изменений), "
                    f"но я отметила, что ты встал{t_part}, и сняла ночной режим."
                )
            return f"💓 Режим: чек-ин «{title}» уже был пропущен раньше — карма не изменилась."
        if already_resolved and prev_status == "done":
            return f"💓 Режим: «{title}» уже отмечен сегодня — повторно карму не начисляла."

        time_prefix = f"{_esc(local_time)}, " if local_time else ""
        if delta > 0 and score_after is not None:
            return f"💓 Режим: {title} — отмечено в «Сон и карма» ({time_prefix}+{delta} кармы → {score_after}/100)"
        time_note = f" ({_esc(local_time)})" if local_time else ""
        return f"💓 Режим: {title} — отмечено в «Сон и карма»{time_note}"
    if kind == "meal_log":
        kcal = int(round(float(payload.get("kcal") or 0)))
        p_g = float(payload.get("protein_g") or 0)
        f_g = float(payload.get("fat_g") or 0)
        c_g = float(payload.get("carbs_g") or 0)
        src_map = {
            "openfoodfacts": " · Open Food Facts",
            "web_search": " · из меню в сети",
            "my_label": " · твоя этикетка",
            "text_label": " · с этикетки",
            "vision_label": " · с этикетки",
        }
        src_note = src_map.get(str(payload.get("lookup_source") or payload.get("source") or ""), "")
        rem_note = f"\n   {payload['remaining_line']}" if payload.get("remaining_line") else ""
        return (
            f"🔥 <b>{title}</b> — <b>{kcal} ккал</b> "
            f"(Б {p_g:g}/Ж {f_g:g}/У {c_g:g}){src_note}{rem_note}"
        )
    if kind == "weight_log":
        w = payload.get("weight")
        bits = [f"<b>{float(w):.1f} кг</b>"] if w else [title]
        if payload.get("body_fat_pct") is not None:
            bits.append(f"жир {float(payload['body_fat_pct']):.1f}%")
        if payload.get("muscle_mass_kg") is not None:
            bits.append(f"мышцы {float(payload['muscle_mass_kg']):.1f} кг")
        trend_note = f"\n   {_esc(payload['trend_note'])}" if payload.get("trend_note") else ""
        return f"⚖ Замер тела: {' · '.join(bits)}{trend_note}"
    if kind == "workout_log":
        dur = int(payload.get("duration_min") or 15)
        kb = int(payload.get("kcal_burned") or 0)
        delta = int(payload.get("karma_delta") or 0)
        k_txt = f", +{delta} кармы" if delta > 0 else ""
        return f"🏋️ Тренировка: {title} ({dur} мин · ~{kb} ккал{k_txt})"
    if kind in {"rollover_tasks", "shift_bedtime"}:
        if action.get("status") == "awaiting_confirm":
            return f"⏳ Подтвердить: {title}"
        return f"{icon} Выполнено: {title}"
    if kind == "shift_wake":
        if action.get("status") == "skipped":
            return f"ℹ️ {title}"
        return f"⏰ {title}"
    if kind in {"task_delete", "reminder_delete"}:
        if action.get("status") == "skipped" or payload.get("not_found"):
            return f"ℹ️ Не нашла «{title}»"
        return f"🗑 {label}: {title}"
    if kind == "done" and payload.get("completed_task_id"):
        delta = int(payload.get("karma_delta") or 0)
        score_after = payload.get("score_after")
        if delta > 0 and score_after is not None:
            return f"{icon} {label}: {title} (задача закрыта, +{delta} кармы → {score_after}/100)"
        return f"{icon} {label}: {title} (задача закрыта)"
    if payload.get("completed_regular_task_id"):
        reg_title = _esc(payload.get("completed_regular_task_title") or title)
        next_due = str(payload.get("completed_regular_next_due") or "")
        due_note = f", след. раз {format_date_display(next_due)}" if next_due else ""
        return f"🧹 Регулярка дома: «{reg_title}» отмечено{due_note}"
    if kind == "pantry_expiry":
        if action.get("status") == "skipped" or payload.get("not_found"):
            return f"ℹ️ Не нашла «{title}» в холодильнике"
        return f"⏳ Срок годности: {title}"
    if kind == "profile_update":
        return f"⚙️ Профиль: {title}"
    if kind == "pulse_slot_toggle":
        return f"🔕 {title}"
    if kind == "task":
        p_date = str(payload.get("plan_date") or "")
        c_date = str(payload.get("created_date") or "")
        if p_date and c_date and p_date != c_date:
            return f"{icon} {label} (на {format_date_display(p_date)[:5]}): {title}"
    return f"{icon} {label}: {title}"


def build_inbox_keyboard(
    inbox_id: int,
    actions: list[dict[str, Any]],
    *,
    llm_error: Optional[str] = None,
    intent: str = "capture",
    raw_text: str = "",
    user: Optional[dict[str, Any]] = None,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    clarifying = [a for a in actions if a.get("status") == "clarifying"]
    if clarifying:
        first = clarifying[0]
        aid = first["id"]
        payload = _load_payload(first)
        if first.get("item_kind") == "pending_meal":
            pid = int(payload.get("pending_meal_id") or first.get("target_id") or 0)
            est_k = int(round(float(payload.get("kcal") or 0)))
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"✅ ~{est_k} ккал",
                        callback_data=f"kbju:pcommit:{pid}:1",
                    ),
                    InlineKeyboardButton(
                        text="🍽 Полпорции",
                        callback_data=f"kbju:pcommit:{pid}:0.5",
                    ),
                ]
            )
            rows.append([InlineKeyboardButton(text="❌ Не писать", callback_data=f"kbju:pdrop:{pid}")])
        else:
            candidates = payload.get("candidate_times") or []
            resolved_date = payload.get("resolved_date")
            if candidates:
                rows.append(
                    [
                        InlineKeyboardButton(
                            text=f"🕒 {t}",
                            callback_data=f"inbox:clarify_time:{aid}:{t.replace(':', '_')}",
                        )
                        for t in candidates[:3]
                    ]
                )
            elif not resolved_date:
                rows.append(
                    [
                        InlineKeyboardButton(
                            text="Сегодня 19:00",
                            callback_data=f"inbox:clarify_preset:{aid}:today_19",
                        ),
                        InlineKeyboardButton(
                            text="Завтра 12:00",
                            callback_data=f"inbox:clarify_preset:{aid}:tomorrow_12",
                        ),
                    ]
                )
            rows.append(
                [
                    InlineKeyboardButton(text="🕒 Своё время", callback_data=f"inbox:clarify_custom:{aid}"),
                    InlineKeyboardButton(text="✅ Как задачу", callback_data=f"inbox:clarify_task:{aid}"),
                    InlineKeyboardButton(text="✖️ Убрать", callback_data=f"inbox:clarify_drop:{aid}"),
                ]
            )

    awaiting = [a for a in actions if a.get("status") == "awaiting_confirm"]
    for act in awaiting:
        aid = int(act["id"])
        payload = _load_payload(act)
        short = str(payload.get("short_label") or act.get("title") or "действие")[:24]
        rows.append(
            [
                InlineKeyboardButton(text=f"✅ Подтвердить: {short}", callback_data=f"inbox:confirm:{aid}"),
                InlineKeyboardButton(text="❌ Отмена", callback_data=f"inbox:reject:{aid}"),
            ]
        )

    sick_hit = is_sick_signal(raw_text)
    if (
        sick_hit
        and not (user and is_student_mode(user))
        and not (user and karma_service.is_sick_freeze_active(user))
    ):
        rows.append(
            [InlineKeyboardButton(text="🤒 Заморозить штрафы на 24ч", callback_data="pulse:sick:confirm")]
        )

    if (
        is_disrupted_routine_signal(raw_text)
        and not sick_hit
        and not (user and is_student_mode(user))
    ):
        already_paused = False
        if user:
            p_until = str(user.get("pause_until") or "").strip()
            if p_until:
                tz = str(user.get("timezone") or "UTC")
                already_paused = local_date_str(utc_now(), tz) <= p_until
        if not already_paused:
            rows.append(
                [
                    InlineKeyboardButton(text="🧘 Пауза на 1 дн.", callback_data="pause:quick:1"),
                    InlineKeyboardButton(text="🧘 Пауза на 2 дн.", callback_data="pause:quick:2"),
                ]
            )

    if (
        is_meal_profile_change_signal(raw_text)
        and not (user and is_student_mode(user))
        and str((user or {}).get("meal_profile") or "").strip().lower() not in {"omnivore", "normal"}
    ):
        rows.append(
            [
                InlineKeyboardButton(
                    text="🍽 Сменить питание на обычное",
                    callback_data="settings:meal_profile:omnivore",
                )
            ]
        )

    if intent == "support":
        rows.append(
            [
                InlineKeyboardButton(text="🆘 Помощь сейчас", callback_data="help:menu"),
                InlineKeyboardButton(text="😴 Режим сна", callback_data="sleep:menu:main"),
            ]
        )

    active_or_clar = [a for a in actions if a.get("status") in {"active", "clarifying"}]
    ctrl_row: list[InlineKeyboardButton] = []
    if len(active_or_clar) == 1 and active_or_clar[0].get("item_kind") == "pulse_log" and not awaiting:
        pulse_label = "🌙 Сон и карма" if (user is None or is_karma_enabled(user)) else "🌙 Сон и ритм"
        ctrl_row.append(InlineKeyboardButton(text=pulse_label, callback_data="pulse:hub"))
        ctrl_row.append(
            InlineKeyboardButton(
                text="📓 В дневник",
                callback_data=f"inbox:reclass:{int(active_or_clar[0]['id'])}:diary",
            )
        )
    elif len(active_or_clar) == 1 and active_or_clar[0].get("item_kind") == "recipe_add" and not awaiting:
        rec_payload = _load_payload(active_or_clar[0])
        recipe_key = str(rec_payload.get("recipe_key") or "").strip()
        if recipe_key:
            rows.append(
                [
                    InlineKeyboardButton(
                        text="📖 Открыть рецепт",
                        callback_data=f"kitchen:cook_view:{recipe_key}:2:all:0",
                    )
                ]
            )
        ctrl_row.append(InlineKeyboardButton(text="↩️ Отменить", callback_data=f"inbox:undo:{inbox_id}"))
    elif len(active_or_clar) == 1 and active_or_clar[0].get("item_kind") == "meal_log" and not awaiting:
        act_payload = _load_payload(active_or_clar[0])
        for pm in act_payload.get("pantry_matches") or []:
            if isinstance(pm, dict) and pm.get("pantry_id") and pm.get("btn_label"):
                rows.append(
                    [
                        InlineKeyboardButton(
                            text=str(pm["btn_label"]),
                            callback_data=f"kbju:pantry_deduct:{int(pm['pantry_id'])}:{float(pm.get('deduct_qty') or 1):g}",
                        )
                    ]
                )
        meal_tid = int(active_or_clar[0].get("target_id") or 0)
        if meal_tid:
            ctrl_row.append(InlineKeyboardButton(text="✏️ Уточнить", callback_data=f"kbju:refine:{meal_tid}"))
        ctrl_row.append(InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today"))
        ctrl_row.append(InlineKeyboardButton(text="↩️ Отменить", callback_data=f"inbox:undo:{inbox_id}"))
    elif active_or_clar and not (len(active_or_clar) == 1 and active_or_clar[0].get("item_kind") == "pending_meal"):
        ctrl_row.append(InlineKeyboardButton(text="✏️ Исправить", callback_data=f"inbox:edit:{inbox_id}"))
        ctrl_row.append(InlineKeyboardButton(text="↩️ Отменить всё", callback_data=f"inbox:undo:{inbox_id}"))
    if llm_error:
        ctrl_row.append(InlineKeyboardButton(text="🔁 Переразобрать", callback_data=f"inbox:retry_llm:{inbox_id}"))
    if ctrl_row:
        rows.append(ctrl_row)

    if user is not None and not is_student_mode(user):
        suggested_mod = ""
        for act in actions:
            if act.get("status") not in {"active", "clarifying", "awaiting_confirm"}:
                continue
            cand = _ITEM_KIND_TO_MODULE.get(str(act.get("item_kind") or ""))
            if cand and not is_module_enabled(user, cand):
                suggested_mod = cand
                break
        if suggested_mod and suggested_mod in MODULE_META:
            rows.append([
                InlineKeyboardButton(
                    text=f"➕ Подключить «{MODULE_META[suggested_mod][1]}»",
                    callback_data=f"settings:mod_enable:{suggested_mod}",
                )
            ])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def _voice_prefix_line(inbox_row: dict[str, Any]) -> str:
    if inbox_row.get("source") == "voice" and inbox_row.get("raw_text"):
        quote = inbox_row["raw_text"].strip()
        if len(quote) > 160:
            quote = quote[:157] + "..."
        return f"🎙 Расшифровала: «{_esc(quote)}»"
    return ""


def render_inbox_summary(
    inbox_row: dict[str, Any],
    actions: list[dict[str, Any]],
    *,
    llm_error: Optional[str] = None,
    intent: str = "capture",
    support_reply: str = "",
    user: Optional[dict[str, Any]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup]]:
    lines: list[str] = []
    raw_text = str(inbox_row.get("raw_text") or "")
    voice_line = _voice_prefix_line(inbox_row)
    if voice_line:
        lines.append(voice_line)

    active = [a for a in actions if a.get("status") == "active"]
    clarifying = [a for a in actions if a.get("status") == "clarifying"]
    awaiting = [a for a in actions if a.get("status") == "awaiting_confirm"]
    skipped = [a for a in actions if a.get("status") == "skipped"]

    if intent == "support":
        warm = _esc(support_reply.strip()) if support_reply.strip() else (
            "Я рядом. Если тревожно или тяжело уснуть, не обязательно решать всё прямо сейчас — "
            "сделай спокойный выдох и дай себе немного бережности."
        )
        lines.append(warm)
        structured_active = [a for a in active if a.get("item_kind") != "diary"]
        if structured_active:
            for act in structured_active:
                lines.append(_format_action_line(act))
    elif intent == "chat" and not active and not skipped and not clarifying and not awaiting:
        if support_reply.strip():
            lines.append(_esc(support_reply.strip()))
        else:
            lines.append("Я здесь. Как ты сегодня?")
    elif active or skipped:
        if intent == "capture" and support_reply.strip():
            lines.append(_esc(support_reply.strip()))
        elif intent == "capture" and any(
            a.get("item_kind") == "diary"
            and _DIARY_FATIGUE_RE.search(f"{a.get('source_quote') or ''} {a.get('title') or ''}")
            for a in active
        ):
            lines.append("Слышу, что вымотался — без давления, просто бережно всё зафиксировала.")
        if (
            len(active) == 1
            and active[0].get("item_kind") in {"pulse_log", "meal_log", "weight_log", "workout_log"}
            and not skipped
            and not clarifying
            and not awaiting
        ):
            lines.append(_format_action_line(active[0]))
        elif (
            len(active) == 1
            and active[0].get("item_kind") == "done"
            and not skipped
            and not clarifying
            and not awaiting
        ):
            if not (intent == "capture" and support_reply.strip()):
                lines.append("Отличная новость, молодец!")
            lines.append(_format_action_line(active[0]))
        else:
            if active:
                lines.append("Записала:")
                for act in active:
                    lines.append(_format_action_line(act))
            for act in skipped:
                lines.append(_format_action_line(act))
    elif not clarifying and not awaiting:
        lines.append("Запись сохранена, активных пунктов сейчас нет.")

    if llm_error:
        lines.append("⚠️ Модель не ответила — разобрала по простым правилам, исходный текст сохранила.")

    if is_sick_signal(raw_text) and not (user and is_student_mode(user)):
        if user and karma_service.is_sick_freeze_active(user):
            lines.append("🤒 Заморозка «Болею» уже активна — штрафы на паузе.")
        else:
            lines.append("Если нужно отключить строгие пинги и штрафы на сутки — нажми «🤒 Заморозить штрафы на 24ч» ниже.")

    if (
        inbox_row.get("source") == "voice"
        and any(
            any(
                marker in str(_load_payload(act).get("model_note") or "").casefold()
                for marker in ("возможно", "имелось в виду", "вероятно опечатка", "неточно", "неясно")
            )
            for act in active
        )
    ):
        lines.append("⚠️ Проверь формулировку (если голос распознался неточно — жми «✏️ Исправить»).")

    if clarifying:
        first_c = clarifying[0]
        first_payload = _load_payload(first_c)
        if first_c.get("item_kind") == "pending_meal":
            title = _esc(first_payload.get("title") or first_c.get("title") or "Еда")
            est_k = int(round(float(first_payload.get("kcal") or 0)))
            est_p = float(first_payload.get("protein_g") or 0)
            est_f = float(first_payload.get("fat_g") or 0)
            est_c = float(first_payload.get("carbs_g") or 0)
            question = _esc(first_payload.get("question") or "Уточни порцию или состав?")
            lines.append(
                f"❓ <b>{title}</b> (пока ~{est_k} ккал · Б{est_p:g}/Ж{est_f:g}/У{est_c:g})\n"
                f"{question}\n"
                "<i>Ответь текстом, фото этикетки или жми кнопку — если промолчишь, через 10 мин запишу примерно сама.</i>"
            )
        else:
            title = _esc(first_payload.get("title") or first_c.get("title") or "напоминание")
            question = _esc(first_payload.get("question") or "Уточни дату и время.")
            lines.append(f"❓ Напоминание «{title}»: {question}")

    if awaiting:
        for act in awaiting:
            lines.append(_format_action_line(act))

    kb = build_inbox_keyboard(
        inbox_row["id"],
        actions,
        llm_error=llm_error,
        intent=intent,
        raw_text=raw_text,
        user=user,
    )
    return clamp_telegram_text("\n".join(lines), limit=3900), (kb if kb.inline_keyboard else None)
