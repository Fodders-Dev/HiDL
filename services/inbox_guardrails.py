"""Защитные правила, нормализация LLM-вывода и дедупликация для inbox_parser."""

from __future__ import annotations

import datetime
import re
from typing import Any, Optional, Sequence

from services.inbox_cleaners import (
    _DIARY_FEELING_RE,
    _EXPLICIT_OBLIGATION_RE,
    _IDEA_GUARDRAIL_RE,
    _IMMEDIATE_TASK_TIME_RE,
    _LONG_HORIZON_IDEA_RE,
    _MEAL_LOG_EXPLICIT_RE,
    _MULTISPACE_RE,
    _PULSE_LOG_RULES,
    _PULSE_NEG_RE,
    _REMINDER_DELETE_RE,
    _REMINDER_TRIGGER_RE,
    _STATUS_UPDATE_TASK_GUARD_RE,
    _TASK_TRIGGER_RE,
    _capitalize_first,
    _clean_calendar_event_title,
    _clean_idea_title,
    _clean_reminder_title,
    _clean_shopping_remove_title,
    _clean_shopping_title,
    _extract_expense_details,
    _extract_shopping_qty_unit,
    _extract_task_delete_query,
    _nominative_shopping_phrase,
)
from services.inbox_signals import (
    ParsedInboxItem,
    VALID_INTENTS,
    VALID_KINDS,
    VALID_QUERY_TYPES,
    _clean_expiry_product_title,
    _extract_bedtime_hhmm,
    _extract_pantry_expiry,
    _extract_profile_update_item,
    _extract_pulse_slot_toggle_items,
    _normalize_flexible_hhmm,
)
from services.inbox_temporal import (
    ResolvedSchedule,
    _RELATIVE_DATE_MARKER_RE,
    _extract_duration_minutes,
    _extract_time_range,
    resolve_temporal_expression,
)


def _guardrail_kind_override(item: ParsedInboxItem, quote: str, kind: str) -> str:
    """Переопределить ложные задачи/напоминания/дневник в идеи, профиль или срок годности."""
    if kind in {"diary", "task", "query"}:
        prof_hit = _extract_profile_update_item(quote)
        if prof_hit is not None:
            item.category = prof_hit.category
            item.schedule = prof_hit.schedule
            item.title = prof_hit.title
            return "profile_update"
        slot_hits = _extract_pulse_slot_toggle_items(quote)
        if slot_hits:
            item.category = slot_hits[0].category
            item.title = slot_hits[0].title
            return "pulse_slot_toggle"
    if (
        kind not in {"shopping_remove", "expense"}
        and (
            _IDEA_GUARDRAIL_RE.search(quote)
            or (
                kind == "task"
                and _LONG_HORIZON_IDEA_RE.search(quote)
                and not _IMMEDIATE_TASK_TIME_RE.search(quote)
            )
        )
        and not _REMINDER_TRIGGER_RE.search(quote)
    ):
        if not item.title or item.title == quote:
            item.title = _clean_idea_title(quote)
        return "idea"
    if (
        kind in {"task", "reminder"}
        and _DIARY_FEELING_RE.search(quote)
        and not _EXPLICIT_OBLIGATION_RE.search(quote)
    ):
        return "diary"
    if (
        kind == "task"
        and _STATUS_UPDATE_TASK_GUARD_RE.search(quote)
        and not _EXPLICIT_OBLIGATION_RE.search(quote)
        and not _TASK_TRIGGER_RE.search(quote)
    ):
        return "diary"
    return kind


def _guardrail_shopping_item(item: ParsedInboxItem, quote: str) -> None:
    qty, unit = _extract_shopping_qty_unit(quote)
    if item.quantity == 1.0 and qty != 1.0:
        item.quantity = qty
    if item.unit == "шт" and unit != "шт":
        item.unit = unit
    if any(w in (item.title or "").lower() for w in ("закончил", "кончил", "дома", "купить")):
        item.title = _clean_shopping_title(item.title or quote)
    else:
        item.title = _capitalize_first(item.title or _clean_shopping_title(quote))


def _guardrail_shopping_remove_item(item: ParsedInboxItem, quote: str) -> None:
    raw_title = item.title or quote
    if any(w in raw_title.lower() for w in ("убер", "удал", "покуп", "нашл", "нашёл", "надо", "нужно")):
        item.title = _clean_shopping_remove_title(raw_title)
    else:
        item.title = _capitalize_first(raw_title or _clean_shopping_remove_title(quote))


def _guardrail_expense_item(item: ParsedInboxItem, quote: str) -> None:
    amt, cat, exp_title = _extract_expense_details(quote)
    if item.amount <= 0 and amt > 0:
        item.amount = amt
    item.category = (item.category or cat or "другое").strip().lower()
    if not item.title or item.title.lower() == quote.lower():
        item.title = _capitalize_first(item.category) if item.category != "другое" else exp_title
    else:
        item.title = _capitalize_first(item.title)


_PULSE_SLOT_TITLES_RU: dict[str, str] = {
    "wake": "Подъём",
    "breakfast": "Завтрак",
    "lunch": "Обед",
    "dinner": "Ужин",
    "water": "Стакан воды",
    "teeth": "Чистка зубов",
    "bedtime": "Отбой",
}

_WAKE_COMPOUND_RE = re.compile(r"(?iu)\b(?:встал[аи]?|проснул(?:ся|ась))\b")

_PULSE_COMPOUND_RULES = (
    (_WAKE_COMPOUND_RE, "wake", "Подъём"),
    (re.compile(r"(?iu)\bпозавтракал[аи]?\b"), "breakfast", "Завтрак"),
    (re.compile(r"(?iu)\bпообедал[аи]?\b"), "lunch", "Обед"),
    (re.compile(r"(?iu)\bпоужинал[аи]?\b"), "dinner", "Ужин"),
    (re.compile(r"(?iu)\b(?:выпил[аи]?|попил[аи]?)\s+(?:стакан\s+)?вод\w*\b"), "water", "Стакан воды"),
    (re.compile(r"(?iu)\bпочистил[аи]?\s+зуб\w*\b"), "teeth", "Чистка зубов"),
    (re.compile(r"(?iu)\b(?:убрал[аи]?\s+(?:телефон|мобил\w*)|ложусь(?:\s+спать)?|иду\s+спать)\b"), "bedtime", "Отбой"),
)


def _guardrail_pulse_log_item(item: ParsedInboxItem, quote: str) -> str:
    is_bare_pulse = any(pat.search(quote) for pat, _, _ in _PULSE_LOG_RULES)
    if not is_bare_pulse and _MEAL_LOG_EXPLICIT_RE.search(quote):
        item.category = ""
        item.title = _capitalize_first(quote)
        return "meal_log"
    slot = (item.category or "").strip().lower()
    if slot not in {"wake", "breakfast", "lunch", "dinner", "water", "teeth", "bedtime"}:
        slot = "lunch"
        for pat, slot_key, _ in _PULSE_LOG_RULES:
            if pat.search(quote):
                slot = slot_key
                break
    if slot == "wake" and "завтрак" in f"{item.title} {quote}".lower() and not _WAKE_COMPOUND_RE.search(quote):
        slot = "breakfast"
    item.category = slot
    raw_t = (item.title or "").strip()
    low_t = raw_t.lower()
    if not raw_t or low_t in _PULSE_SLOT_TITLES_RU or low_t in {"приём пищи", "прием пищи"}:
        item.title = _PULSE_SLOT_TITLES_RU.get(slot, "Приём пищи")
    else:
        item.title = _capitalize_first(raw_t)
    return "pulse_log"


def _guardrail_single_item(
    item: ParsedInboxItem,
    *,
    now_utc: datetime.datetime,
    tz_str: str,
    date_hint: str = "",
    time_hint: str = "",
) -> ParsedInboxItem:
    quote = (item.source_quote or item.title or "").strip()
    kind = item.kind if item.kind in VALID_KINDS else "diary"
    kind = _guardrail_kind_override(item, quote, kind)

    if kind == "shopping":
        _guardrail_shopping_item(item, quote)
    elif kind == "shopping_remove":
        _guardrail_shopping_remove_item(item, quote)
    elif kind == "expense":
        _guardrail_expense_item(item, quote)
    elif kind == "reminder":
        schedule = resolve_temporal_expression(
            date_hint=date_hint,
            time_hint=time_hint,
            raw_fragment=quote,
            now_utc=now_utc,
            tz_str=tz_str,
        )
        item.schedule = schedule
        base_title = quote if (not item.title or "напомн" in item.title.lower()) else item.title
        item.title = _clean_reminder_title(base_title, schedule.resolved_time)
    elif kind == "calendar_event":
        rng = _extract_time_range(quote)
        eff_time_hint = rng[0] if rng else time_hint
        schedule = resolve_temporal_expression(
            date_hint=date_hint,
            time_hint=eff_time_hint,
            raw_fragment=quote,
            now_utc=now_utc,
            tz_str=tz_str,
        )
        item.schedule = schedule
        item.duration_minutes = _extract_duration_minutes(quote, item.duration_minutes or 60)
        raw_t = (item.title or "").strip()
        if not raw_t or "календар" in raw_t.lower() or raw_t.lower() == quote.lower():
            item.title = _clean_calendar_event_title(quote, schedule.resolved_time)
        else:
            item.title = _clean_calendar_event_title(raw_t, schedule.resolved_time)
    elif kind in {"pantry_add", "pantry_remove"}:
        item.title = _capitalize_first(_nominative_shopping_phrase(item.title or quote))
    elif kind == "pantry_expiry":
        exp_hit = _extract_pantry_expiry(quote, now_utc, tz_str)
        if exp_hit is not None:
            if not item.title or item.title == quote:
                item.title = exp_hit.title
            else:
                item.title = _capitalize_first(_nominative_shopping_phrase(item.title))
            item.schedule = exp_hit.schedule
        else:
            if date_hint:
                sched = resolve_temporal_expression(
                    date_hint=date_hint,
                    time_hint="",
                    raw_fragment=quote,
                    now_utc=now_utc,
                    tz_str=tz_str,
                )
                item.schedule = sched
            item.title = _clean_expiry_product_title(item.title or quote) or _capitalize_first(item.title or quote)
    elif kind == "profile_update":
        prof_hit = _extract_profile_update_item(quote)
        if prof_hit is not None:
            if not item.category:
                item.category = prof_hit.category
            if item.schedule is None:
                item.schedule = prof_hit.schedule
            item.title = prof_hit.title
        elif item.category.startswith("meal_time:") and not (item.schedule and item.schedule.resolved_time):
            hhmm = _normalize_flexible_hhmm(time_hint) or _normalize_flexible_hhmm(quote)
            if hhmm:
                item.schedule = ResolvedSchedule(resolved_date=None, resolved_time=hhmm, is_ambiguous=False)
    elif kind == "pulse_slot_toggle":
        slot_hits = _extract_pulse_slot_toggle_items(quote)
        if slot_hits and item.category not in {"breakfast", "lunch", "dinner"}:
            item.category = slot_hits[0].category
            item.title = slot_hits[0].title
    elif kind == "pulse_log":
        kind = _guardrail_pulse_log_item(item, quote)
    elif kind in {"shift_bedtime", "shift_wake"}:
        hhmm = _extract_bedtime_hhmm(time_hint) or _extract_bedtime_hhmm(quote)
        item.schedule = ResolvedSchedule(
            resolved_date=None,
            resolved_time=hhmm,
            is_ambiguous=(hhmm is None),
        )
        if kind == "shift_bedtime":
            item.title = f"Сдвинуть отбой на {hhmm}" if hhmm else _capitalize_first(item.title or quote)
        else:
            if "без будильник" in quote.lower():
                item.category = "no_alarm"
            item.title = f"Подъём в {hhmm}" if hhmm else _capitalize_first(item.title or quote)
    elif kind == "task_delete":
        raw_td = _extract_task_delete_query(quote) or (item.title or quote).strip(" ,.?!\"'«»")
        item.title = _capitalize_first(raw_td) or _capitalize_first(quote)
    elif kind == "reminder_delete":
        m_rd = _REMINDER_DELETE_RE.search(quote)
        raw_rd = (m_rd.group(1) if m_rd else item.title or quote).strip(" ,.?!\"'«»")
        item.title = _capitalize_first(raw_rd) or _capitalize_first(quote)
    elif kind == "task":
        item.title = _capitalize_first(item.title or quote)
        if date_hint or _RELATIVE_DATE_MARKER_RE.search(quote.lower()):
            item.schedule = resolve_temporal_expression(
                date_hint=date_hint,
                time_hint=time_hint,
                raw_fragment=quote,
                now_utc=now_utc,
                tz_str=tz_str,
            )
    else:
        item.title = _capitalize_first(item.title or quote)

    item.kind = kind
    item.source_quote = quote
    return item


def _apply_guardrails(
    item: ParsedInboxItem,
    *,
    now_utc: datetime.datetime,
    tz_str: str,
    date_hint: str = "",
    time_hint: str = "",
) -> ParsedInboxItem:
    return _guardrail_single_item(
        item,
        now_utc=now_utc,
        tz_str=tz_str,
        date_hint=date_hint,
        time_hint=time_hint,
    )


def _dedupe_items(items: list[ParsedInboxItem]) -> list[ParsedInboxItem]:
    seen: set[tuple[str, str]] = set()
    out: list[ParsedInboxItem] = []
    for it in items:
        key = (it.kind, _MULTISPACE_RE.sub(" ", (it.title or "").strip().lower()))
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out


_KIND_ALIASES = {
    "задача": "task",
    "дело": "task",
    "напоминание": "reminder",
    "календарь": "calendar_event",
    "в календарь": "calendar_event",
    "событие": "calendar_event",
    "встреча": "calendar_event",
    "google calendar": "calendar_event",
    "покупка": "shopping",
    "покупки": "shopping",
    "список покупок": "shopping",
    "убрать из покупок": "shopping_remove",
    "удалить из покупок": "shopping_remove",
    "shopping_del": "shopping_remove",
    "в холодильник": "pantry_add",
    "холодильник": "pantry_add",
    "кладовка": "pantry_add",
    "убрать из холодильника": "pantry_remove",
    "срок годности": "pantry_expiry",
    "профиль": "profile_update",
    "активность": "profile_update",
    "слот пульса": "pulse_slot_toggle",
    "рецепт": "recipe_add",
    "recipe": "recipe_add",
    "съел": "meal_log",
    "еда": "meal_log",
    "кбжу": "meal_log",
    "приём пищи": "meal_log",
    "вес": "weight_log",
    "весы": "weight_log",
    "взвешивание": "weight_log",
    "тренировка": "workout_log",
    "спорт": "workout_log",
    "пульс": "pulse_log",
    "режим": "pulse_log",
    "перенос хвостов": "rollover_tasks",
    "перенести хвосты": "rollover_tasks",
    "сдвиг отбоя": "shift_bedtime",
    "перенести отбой": "shift_bedtime",
    "трата": "expense",
    "расход": "expense",
    "дневник": "diary",
    "мысль": "diary",
    "заметка": "diary",
    "идея": "idea",
    "сделано": "done",
    "выполнено": "done",
}

_INTENT_ALIASES = {
    "capture": "capture",
    "запись": "capture",
    "сохранение": "capture",
    "save": "capture",
    "query": "query",
    "вопрос": "query",
    "поиск": "query",
    "запрос": "query",
    "search": "query",
    "chat": "chat",
    "чат": "chat",
    "приветствие": "chat",
    "разговор": "chat",
    "smalltalk": "chat",
    "support": "support",
    "поддержка": "support",
    "помощь": "support",
}

_QUERY_TYPE_ALIASES = {
    "none": "none",
    "": "none",
    "нет": "none",
    "null": "none",
    "today": "today",
    "сегодня": "today",
    "план": "today",
    "план на сегодня": "today",
    "дела": "today",
    "calendar": "calendar",
    "календарь": "calendar",
    "расписание": "calendar",
    "встречи": "calendar",
    "события": "calendar",
    "shopping": "shopping",
    "покупки": "shopping",
    "список покупок": "shopping",
    "купить": "shopping",
    "food": "food",
    "еда": "food",
    "ужин": "food",
    "обед": "food",
    "завтрак": "food",
    "рецепт": "food",
    "рецепты": "food",
    "готовка": "food",
    "diary": "diary",
    "дневник": "diary",
    "записи": "diary",
    "заметки": "diary",
    "karma": "karma",
    "карма": "karma",
    "режим": "karma",
    "pantry": "pantry",
    "холодильник": "pantry",
    "кладовка": "pantry",
    "продукты": "pantry",
    "advice": "advice",
    "совет": "advice",
    "что делать": "advice",
    "meal_check": "meal_check",
    "примерка": "meal_check",
    "стоит ли есть": "meal_check",
    "kbju": "kbju",
    "кбжу": "kbju",
    "калории": "kbju",
    "agent": "agent",
    "агент": "agent",
    "продюсер": "agent",
    "culture": "culture",
    "культура": "culture",
    "афиша": "culture",
    "досуг": "culture",
}


def _normalize_intent(raw_intent: Any) -> str:
    val = str(raw_intent or "capture").strip().lower()
    mapped = _INTENT_ALIASES.get(val, val)
    return mapped if mapped in VALID_INTENTS else "capture"


def _normalize_query_type(raw_qt: Any) -> str:
    val = str(raw_qt or "none").strip().lower()
    mapped = _QUERY_TYPE_ALIASES.get(val, val)
    return mapped if mapped in VALID_QUERY_TYPES else "none"


def validate_and_normalize_llm_items(
    raw_items: Any,
    *,
    raw_text: str,
    now_utc: datetime.datetime,
    tz_str: str,
) -> list[ParsedInboxItem]:
    if not isinstance(raw_items, list):
        return []
    out: list[ParsedInboxItem] = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("kind") or "diary").strip().lower()
        kind = _KIND_ALIASES.get(kind, kind)
        if kind not in VALID_KINDS:
            kind = "diary"
        source_quote = str(entry.get("source_quote") or entry.get("title") or raw_text).strip()
        title = str(entry.get("title") or source_quote).strip()
        model_note = str(entry.get("model_note") or "").strip()
        date_hint = str(entry.get("date_hint") or "").strip()
        time_hint = str(entry.get("time_hint") or "").strip()

        raw_tags = entry.get("tags")
        tags = (
            [str(t).strip() for t in raw_tags if str(t).strip()][:6]
            if isinstance(raw_tags, list)
            else []
        )

        try:
            qty = float(entry.get("quantity") or 1.0)
            if qty <= 0:
                qty = 1.0
        except (TypeError, ValueError):
            qty = 1.0
        unit = str(entry.get("unit") or "шт").strip() or "шт"

        try:
            amount = float(str(entry.get("amount") or 0).replace(",", "."))
            if amount < 0:
                amount = 0.0
        except (TypeError, ValueError):
            amount = 0.0
        category = str(entry.get("category") or "").strip()
        try:
            dur_min = max(15, min(720, int(entry.get("duration_minutes") or 60)))
        except (TypeError, ValueError):
            dur_min = 60
        location = str(entry.get("location") or "").strip()

        item = ParsedInboxItem(
            kind=kind,
            title=title,
            source_quote=source_quote,
            model_note=model_note,
            tags=tags,
            quantity=qty,
            unit=unit,
            amount=amount,
            category=category,
            duration_minutes=dur_min,
            location=location,
        )
        out.append(
            _apply_guardrails(
                item,
                now_utc=now_utc,
                tz_str=tz_str,
                date_hint=date_hint,
                time_hint=time_hint,
            )
        )
    if any(it.kind == "meal_log" for it in out):
        out = [
            it for it in out
            if not (
                it.kind == "pulse_log"
                and (
                    it.category in {"breakfast", "lunch", "dinner"}
                    or (it.category == "wake" and "завтрак" in f"{it.title} {it.source_quote}".lower() and not _WAKE_COMPOUND_RE.search(it.source_quote))
                )
            )
        ]
    # Если пользователь в одной фразе сказал «проснулся и позавтракал/поел/выпил воды», не теряем Подъём.
    if (
        _WAKE_COMPOUND_RE.search(raw_text)
        and not _PULSE_NEG_RE.search(raw_text)
        and any(
            it.kind == "meal_log"
            or (it.kind == "pulse_log" and it.category in {"breakfast", "lunch", "dinner", "water"})
            for it in out
        )
        and not any(it.kind == "pulse_log" and it.category == "wake" for it in out)
    ):
        out.insert(
            0,
            ParsedInboxItem(
                kind="pulse_log",
                title="Подъём",
                source_quote=raw_text,
                category="wake",
            ),
        )
    return _dedupe_items(out)


def _filter_already_applied_items(
    items: list[ParsedInboxItem],
    already_applied: Optional[Sequence[str]],
) -> list[ParsedInboxItem]:
    if not already_applied:
        return items
    applied_slots: set[str] = set()
    for token in already_applied:
        t = str(token or "").strip().lower()
        if t.startswith("pulse_slot:") and "=" in t:
            slot = t.split("pulse_slot:", 1)[1].split("=", 1)[0].strip()
            if slot:
                applied_slots.add(slot)
    if not applied_slots:
        return items
    filtered: list[ParsedInboxItem] = []
    for it in items:
        if it.kind == "pulse_slot_toggle" and str(it.category or "").strip().lower() in applied_slots:
            continue
        if it.kind == "diary" and _extract_pulse_slot_toggle_items(it.source_quote or it.title):
            continue
        filtered.append(it)
    return filtered
