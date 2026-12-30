"""Сохранение задач, покупок, трат, напоминаний, календаря, дневника и диспетчер персиста."""

from __future__ import annotations

import datetime
import re
from typing import TYPE_CHECKING, Any, Callable, Optional

from services.inbox_meal_stt import _PersistBatchContext, _pre_parse_batch_meals
from services.inbox_pantry_helpers import _compute_end_hhmm
from services.inbox_parser import (
    InboxParseResult,
    ParsedInboxItem,
    compute_one_time_last_sent,
    resolve_temporal_expression,
)
from services.inbox_persist_life import (
    _persist_meal_log_item,
    _persist_pantry_add_item,
    _persist_pantry_expiry_item,
    _persist_pantry_remove_item,
    _persist_profile_update_item,
    _persist_pulse_log_item,
    _persist_pulse_slot_toggle_item,
    _persist_recipe_add_item,
    _persist_weight_log_item,
    _persist_workout_log_item,
)
from utils.profile import is_module_enabled, is_student_mode
from utils.rows import rows_to_dicts
from utils.time import format_date_display

if TYPE_CHECKING:
    from llm_client import LLMClient

_TASK_DATE_HINT_RE = re.compile(
    r"(?:завтра|послезавтра|сегодня|через\s+\d+\s*(?:дн|день|дня|дней|суток)|"
    r"понедель|вторник|сред[ау]|четверг|пятниц|суббот|воскрес|"
    r"январ|феврал|март|апрел|ма[йяе]|июн|июл|август|сентябр|октябр|ноябр|декабр|"
    r"\b\d{1,2}\.\d{1,2}(?:\.\d{4})?\b|\b\d{4}-\d{2}-\d{2}\b)",
    re.IGNORECASE,
)

_STUDENT_REMAPPED_KINDS = frozenset(
    {
        "shopping",
        "shopping_remove",
        "pantry_add",
        "pantry_remove",
        "pantry_use",
        "pantry_expiry",
        "meal_done",
        "expense",
        "meal_log",
        "weight_log",
        "workout_log",
    }
)

_REGULAR_DONE_HINT_RE = re.compile(
    r"(?iu)(?:\b(?:поменял[аи]?|сменил[аи]?|освежил[аи]?)\s+(?:постельн\w*|бель[её]|полотенц\w*)|"
    r"\bполотенц\w*\s+чист\w*|"
    r"\b(?:помыл[аи]?|вымыл[аи]?|пропылесосил[аи]?)\s+(?:пол\w*|полы|ванн\w*|раковин\w*|унитаз\w*|холодильник\w*|стол\w*)|"
    r"\bразобрал[аи]?\s+(?:аптечк\w*|хаос\w*)|"
    r"\bпрож[её]г(?:ла|ли)?\s+стиралк\w*|"
    r"\bпочистил[аи]?\s+фильтр\w*)"
)

_REGULAR_STEM_PAIRS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("постельн", "бель"), ("постельн",)),
    (("полотенц",), ("полотенц",)),
    (("пол", "полы", "пылесос"), ("полы", "пылесос")),
    (("ванн", "раковин", "унитаз"), ("ванна", "раковина", "унитаз")),
    (("генеральн", "холодильник"), ("генерально", "холодильник")),
    (("проверил", "холодильник"), ("проверить", "холодильник")),
    (("стол", "поверхност", "кухн"), ("стол", "поверхност")),
    (("прож", "стиралк"), ("прожиг", "стиралк")),
    (("фильтр",), ("фильтр",)),
    (("аптечк",), ("аптечк",)),
    (("плинтус", "ручк", "выключател"), ("плинтус", "ручк", "выключател")),
    (("хаос",), ("хаос",)),
)


def _hub():
    import services.inbox_service as _mod
    return _mod


def _resolve_task_plan_date(
    item: ParsedInboxItem,
    local_date: str,
    now_utc: datetime.datetime,
    tz_str: str,
) -> str:
    if item.schedule and getattr(item.schedule, "resolved_date", None) and item.schedule.resolved_date >= local_date:
        return str(item.schedule.resolved_date)
    d_hint = str(getattr(item, "date_hint", None) or "").strip()
    quote = str(getattr(item, "source_quote", None) or "").strip()
    if not d_hint and not _TASK_DATE_HINT_RE.search(quote):
        return local_date
    sched = resolve_temporal_expression(
        d_hint or None,
        None,
        quote or d_hint,
        now_utc,
        tz_str,
    )
    if getattr(sched, "resolved_date", None) and sched.resolved_date >= local_date:
        return str(sched.resolved_date)
    return local_date


async def _persist_task_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    h = _hub()
    task_date = _resolve_task_plan_date(item, ctx.local_date, ctx.now, ctx.tz_user)
    item_id = await h.repo.add_day_plan_item(
        ctx.db,
        ctx.user["id"],
        task_date,
        item.title,
        category="inbox",
        is_important=False,
    )
    await h.day_agent_service.invalidate_planned_day_blocks(ctx.db, ctx.user["id"], task_date)
    return await h.repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="task",
        target_table="day_plan_items",
        target_id=item_id,
        title=item.title,
        source_quote=item.source_quote,
        payload={
            "plan_date": task_date,
            "created_date": ctx.local_date,
            "model_note": item.model_note,
            "tags": item.tags,
        },
        status="active",
    )


async def _persist_shopping_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    h = _hub()
    shop_id = await h.repo.create_shopping_item(
        ctx.db,
        ctx.user["id"],
        item.title,
        qty=item.quantity,
        unit=item.unit,
        category="food",
        scope="household",
    )
    return await h.repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="shopping",
        target_table="shopping_list",
        target_id=shop_id,
        title=item.title,
        source_quote=item.source_quote,
        payload={"quantity": item.quantity, "unit": item.unit, "model_note": item.model_note},
        status="active",
    )


async def _persist_expense_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    h = _hub()
    amt = float(item.amount or 0.0)
    cat = (item.category or item.title or "другое").strip().lower()
    if amt <= 0:
        entry_id = await h.repo.create_journal_entry(
            ctx.db,
            user_id=ctx.user["id"],
            entry_type="diary",
            entry_date=ctx.local_date,
            source=ctx.source,
            user_text=item.source_quote,
            title=item.title,
            model_note=item.model_note,
            tags=item.tags,
            inbox_message_id=ctx.inbox_id,
        )
        return await h.repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="diary",
            target_table="journal_entries",
            target_id=entry_id,
            title=item.title,
            source_quote=item.source_quote,
            payload={"model_note": item.model_note, "tags": item.tags},
            status="active",
        )

    exp_id = await h.repo.add_expense(ctx.db, ctx.user["id"], amt, cat)
    limit_payload: dict[str, Any] = {}
    try:
        cats = await h.repo.list_budget_categories(ctx.db, ctx.user["id"])
        match_cat = next(
            (dict(c) for c in cats if str(c["category"] or "").strip().casefold() == cat.casefold()),
            None,
        )
        if match_cat and float(match_cat.get("limit_amount") or 0) > 0:
            cat_lim = float(match_cat["limit_amount"])
            spent_30 = float(await h.repo.category_expense_sum(ctx.db, ctx.user["id"], cat, days=30))
            if spent_30 > cat_lim:
                limit_payload = {
                    "limit_exceeded": True,
                    "cat_limit": cat_lim,
                    "spent_month": spent_30,
                }
    except Exception:
        pass
    return await h.repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="expense",
        target_table="expenses",
        target_id=exp_id,
        title=item.title or cat.capitalize(),
        source_quote=item.source_quote,
        payload={"amount": amt, "category": cat, "model_note": item.model_note, **limit_payload},
        status="active",
    )


async def _persist_shopping_remove_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    h = _hub()
    removed = await h.repo.find_and_delete_shopping_item_by_name(
        ctx.db, ctx.user["id"], item.title or item.source_quote, scope="household"
    )
    if removed:
        removed_name = str(removed.get("item_name") or item.title)
        return await h.repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="shopping_remove",
            target_table="shopping_list_removed",
            target_id=int(removed["id"]) if removed.get("id") else None,
            title=removed_name,
            source_quote=item.source_quote,
            payload={"removed_item": dict(removed), "model_note": item.model_note},
            status="active",
        )
    return await h.repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="shopping_remove",
        target_table="shopping_list_removed",
        target_id=None,
        title=item.title,
        source_quote=item.source_quote,
        payload={"not_found": True, "model_note": item.model_note},
        status="skipped",
    )


async def _persist_rollover_tasks_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    h = _hub()
    plan_items = rows_to_dicts(await h.repo.list_day_plan_items(ctx.db, ctx.user["id"], ctx.local_date))
    unfinished = [p for p in plan_items if not p.get("done")]
    to_date = (datetime.date.fromisoformat(ctx.local_date) + datetime.timedelta(days=1)).isoformat()
    return await h.repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="rollover_tasks",
        target_table="confirm_pending",
        target_id=None,
        title=f"Перенести хвосты на завтра ({len(unfinished)} шт.)",
        source_quote=item.source_quote,
        payload={
            "kind": "rollover_tasks",
            "from_date": ctx.local_date,
            "to_date": to_date,
            "pending_count": len(unfinished),
            "short_label": f"перенести {len(unfinished)}",
        },
        status="awaiting_confirm",
    )


async def _persist_shift_bedtime_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    h = _hub()
    target_hhmm = item.schedule.resolved_time if item.schedule else None
    _, _, is_weekend = h.pulse_service.get_effective_schedule(ctx.user, ctx.local_date)
    if target_hhmm:
        return await h.repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="shift_bedtime",
            target_table="confirm_pending",
            target_id=None,
            title=f"Сдвинуть отбой на {target_hhmm}",
            source_quote=item.source_quote,
            payload={
                "kind": "shift_bedtime",
                "target_hhmm": target_hhmm,
                "is_weekend": is_weekend,
                "local_date": ctx.local_date,
                "short_label": f"отбой {target_hhmm}",
            },
            status="awaiting_confirm",
        )
    return await h.repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="shift_bedtime",
        target_table="confirm_pending",
        target_id=None,
        title="Уточнить время отбоя (нужен формат HH:MM)",
        source_quote=item.source_quote,
        payload={"not_found": True},
        status="skipped",
    )


async def _persist_shift_wake_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    h = _hub()
    target_hhmm = item.schedule.resolved_time if item.schedule else None
    if target_hhmm:
        prev_wake = str(ctx.user.get("wake_up_time") or "08:00")
        await h.repo.update_user_wake(ctx.db, ctx.user["id"], target_hhmm)
        return await h.repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="shift_wake",
            target_table="user_wake_updated",
            target_id=ctx.user["id"],
            title=f"Подъём обновлён на {target_hhmm}",
            source_quote=item.source_quote,
            payload={"previous_wake": prev_wake, "new_wake": target_hhmm, "model_note": item.model_note},
            status="active",
        )
    if item.category == "no_alarm":
        target_d = (
            (datetime.date.fromisoformat(ctx.local_date) + datetime.timedelta(days=1)).isoformat()
            if "завтра" in (item.source_quote or "").lower()
            else ctx.local_date
        )
        prev_day_off = str(ctx.user.get("day_off_date") or "")
        await h.repo.set_user_day_off(ctx.db, ctx.user["id"], target_d)
        return await h.repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="shift_wake",
            target_table="user_day_off",
            target_id=ctx.user["id"],
            title=f"Без будильника на {format_date_display(target_d)}",
            source_quote=item.source_quote,
            payload={"day_off_date": target_d, "previous_day_off": prev_day_off, "model_note": item.model_note},
            status="active",
        )
    return await h.repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="shift_wake",
        target_table="confirm_pending",
        target_id=None,
        title="Режим без будильника на завтра (уточни время подъёма HH:MM, чтобы изменить расписание)",
        source_quote=item.source_quote,
        payload={"no_alarm": False, "model_note": item.model_note},
        status="skipped",
    )


async def _persist_task_delete_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    h = _hub()
    q_title = item.title or item.source_quote
    matched = await h.repo.find_open_day_plan_item_by_title(ctx.db, ctx.user["id"], q_title, ctx.local_date)
    if matched is None:
        tom_date = (datetime.date.fromisoformat(ctx.local_date) + datetime.timedelta(days=1)).isoformat()
        matched = await h.repo.find_open_day_plan_item_by_title(ctx.db, ctx.user["id"], q_title, tom_date)
        matched_date = tom_date if matched else ctx.local_date
    else:
        matched_date = str(matched.get("plan_date") or ctx.local_date)
    if matched:
        await h.repo.delete_day_plan_item(ctx.db, ctx.user["id"], int(matched["id"]))
        await h.day_agent_service.sync_removed_day_plan_item(ctx.db, ctx.user["id"], int(matched["id"]), matched_date)
        return await h.repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="task_delete",
            target_table="day_plan_removed",
            target_id=int(matched["id"]),
            title=str(matched.get("title") or item.title),
            source_quote=item.source_quote,
            payload={"removed_item": dict(matched), "plan_date": matched_date, "model_note": item.model_note},
            status="active",
        )
    return await h.repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="task_delete",
        target_table="day_plan_removed",
        target_id=None,
        title=q_title,
        source_quote=item.source_quote,
        payload={"not_found": True, "model_note": item.model_note},
        status="skipped",
    )


async def _persist_reminder_delete_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    h = _hub()
    q_title = item.title or item.source_quote
    matched_rem = await h.repo.find_custom_reminder_by_title(ctx.db, ctx.user["id"], q_title)
    if matched_rem:
        await h.repo.delete_custom_reminder(ctx.db, ctx.user["id"], int(matched_rem["id"]))
        return await h.repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="reminder_delete",
            target_table="custom_reminder_removed",
            target_id=int(matched_rem["id"]),
            title=str(matched_rem.get("title") or item.title),
            source_quote=item.source_quote,
            payload={"removed_item": dict(matched_rem), "model_note": item.model_note},
            status="active",
        )
    return await h.repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="reminder_delete",
        target_table="custom_reminder_removed",
        target_id=None,
        title=q_title,
        source_quote=item.source_quote,
        payload={"not_found": True, "model_note": item.model_note},
        status="skipped",
    )


async def _persist_reminder_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    h = _hub()
    sched = item.schedule
    if sched and not sched.is_ambiguous and sched.resolved_date and sched.resolved_time:
        rem_id = await h.repo.create_custom_reminder(
            ctx.db,
            user_id=ctx.user["id"],
            title=item.title,
            reminder_time=sched.resolved_time,
            frequency_days=9999,
            target_weekday=None,
        )
        last_sent = compute_one_time_last_sent(sched.resolved_date, ctx.local_date, 9999)
        if last_sent:
            await h.repo.set_custom_reminder_sent(ctx.db, rem_id, last_sent)
        return await h.repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="reminder",
            target_table="custom_reminders",
            target_id=rem_id,
            title=item.title,
            source_quote=item.source_quote,
            payload={
                "resolved_date": sched.resolved_date,
                "resolved_time": sched.resolved_time,
                "model_note": item.model_note,
            },
            status="active",
        )
    payload = {
        "title": item.title,
        "resolved_date": sched.resolved_date if sched else None,
        "ambiguity_reason": sched.ambiguity_reason if sched else "vague_when",
        "candidate_times": sched.candidate_times if sched else [],
        "question": sched.question if sched else "На какую дату и время поставить напоминание?",
        "model_note": item.model_note,
    }
    return await h.repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="pending_clarification",
        target_table="pending",
        target_id=None,
        title=item.title,
        source_quote=item.source_quote,
        payload=payload,
        status="clarifying",
    )


async def _persist_calendar_event_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    h = _hub()
    sched = item.schedule
    if sched and not sched.is_ambiguous and sched.resolved_date and sched.resolved_time:
        st_hhmm = sched.resolved_time
        en_hhmm = _compute_end_hhmm(st_hhmm, item.duration_minutes)
        cal_res = await h.calendar_service.create_unified_event(
            ctx.db,
            ctx.user,
            title=item.title,
            event_date=sched.resolved_date,
            start_time=st_hhmm,
            end_time=en_hhmm,
            location=item.location,
            category="inbox",
            push_to_google=True,
            now_utc=ctx.now,
        )
        ev_obj = cal_res.get("event") or {}
        ev_id = int(ev_obj["id"]) if ev_obj.get("id") else None
        return await h.repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="calendar_event",
            target_table="calendar_event_created",
            target_id=ev_id,
            title=item.title,
            source_quote=item.source_quote,
            payload={
                "storage": cal_res.get("storage") or "local",
                "google_synced": bool(cal_res.get("google_synced")),
                "google_event_id": str(cal_res.get("google_event_id") or ""),
                "external_uid": str(ev_obj.get("external_uid") or ""),
                "resolved_date": sched.resolved_date,
                "start_time": st_hhmm,
                "end_time": en_hhmm,
                "location": item.location,
                "model_note": item.model_note,
            },
            status="active",
        )
    payload = {
        "title": item.title,
        "is_calendar_event": True,
        "duration_minutes": int(item.duration_minutes or 60),
        "location": item.location,
        "resolved_date": sched.resolved_date if sched else None,
        "ambiguity_reason": sched.ambiguity_reason if sched else "vague_when",
        "candidate_times": sched.candidate_times if sched else [],
        "question": sched.question if sched else "На какую дату и время добавить событие в календарь?",
        "model_note": item.model_note,
    }
    return await h.repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="pending_clarification",
        target_table="pending",
        target_id=None,
        title=item.title,
        source_quote=item.source_quote,
        payload=payload,
        status="clarifying",
    )


def _match_regular_task_by_text(tasks: list[dict[str, Any]], text: str) -> Optional[dict[str, Any]]:
    norm = str(text or "").strip().casefold().replace("ё", "е")
    if not norm:
        return None
    best_row: Optional[dict[str, Any]] = None
    best_score = 0
    for rt in tasks:
        rt_title = str(rt.get("title") or "").casefold().replace("ё", "е")
        if not rt_title:
            continue
        score = 0
        for txt_stems, title_stems in _REGULAR_STEM_PAIRS:
            if any(st in norm for st in txt_stems) and any(ts in rt_title for ts in title_stems):
                score += 2
        if "холодильник" in norm and "холодильник" in rt_title:
            score += 2 if "помыл" in norm and "помыть" in rt_title else 1
        if "стиралк" in norm and "стиралк" in rt_title:
            score += 2 if ("фильтр" in norm) == ("фильтр" in rt_title) else 1
        if score > best_score:
            best_score = score
            best_row = rt
    return best_row if best_score >= 2 else None


async def _persist_journal_or_done_item(
    ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem, eff_kind: str
) -> int:
    h = _hub()
    entry_type = eff_kind if eff_kind in {"diary", "idea", "done"} else "diary"
    action_payload: dict[str, Any] = {
        "model_note": item.model_note,
        "tags": item.tags,
    }
    action_title = item.title
    if entry_type == "done":
        matched_task = await h.repo.find_open_day_plan_item_by_title(
            ctx.db, ctx.user["id"], item.title or item.source_quote, ctx.local_date
        )
        if matched_task is None and item.source_quote and item.source_quote != item.title:
            matched_task = await h.repo.find_open_day_plan_item_by_title(
                ctx.db, ctx.user["id"], item.source_quote, ctx.local_date
            )
        if matched_task:
            task_id = int(matched_task["id"])
            task_title = str(matched_task.get("title") or item.title)
            await h.repo.mark_day_plan_item_done(ctx.db, task_id, done=True, user_id=int(ctx.user["id"]))
            karma_res = await h.karma_service.record_karma_event(
                ctx.db,
                ctx.user,
                domain="tasks",
                event_type="task_done",
                delta=2,
                reason=f"Выполнена задача «{task_title}»",
                now_utc=ctx.now,
            )
            action_payload["completed_task_id"] = task_id
            action_payload["completed_task_title"] = task_title
            action_payload["karma_delta"] = int(karma_res.get("delta") or 0)
            action_payload["score_after"] = karma_res.get("score_after")
            if not h.repo._normalize_task_tokens(item.title)[1]:
                action_title = task_title

    reg_probe = f"{item.title} {item.source_quote}".strip()
    if (
        not is_student_mode(ctx.user)
        and is_module_enabled(ctx.user, "home")
        and (entry_type == "done" or (entry_type == "diary" and _REGULAR_DONE_HINT_RE.search(reg_probe)))
    ):
        await h.repo.ensure_regular_tasks(ctx.db, int(ctx.user["id"]), ctx.local_date)
        reg_tasks = rows_to_dicts(
            await h.repo.list_regular_tasks(ctx.db, int(ctx.user["id"]), due_only=False, local_date=ctx.local_date)
        )
        matched_reg = _match_regular_task_by_text(reg_tasks, reg_probe)
        if matched_reg and str(matched_reg.get("last_done_date") or "") != ctx.local_date:
            updated_reg = await h.repo.mark_regular_done(
                ctx.db,
                int(ctx.user["id"]),
                int(matched_reg["id"]),
                ctx.local_date,
                actor_name=str(ctx.user.get("name") or ""),
            )
            if updated_reg:
                action_payload["completed_regular_task_id"] = int(updated_reg["id"])
                action_payload["completed_regular_task_title"] = str(updated_reg.get("title") or "")
                action_payload["completed_regular_next_due"] = str(updated_reg.get("next_due_date") or "")
                if entry_type == "diary":
                    entry_type = "done"

    entry_id = await h.repo.create_journal_entry(
        ctx.db,
        user_id=ctx.user["id"],
        entry_type=entry_type,
        entry_date=ctx.local_date,
        source=ctx.source,
        user_text=item.source_quote,
        title=action_title,
        model_note=item.model_note,
        tags=item.tags,
        inbox_message_id=ctx.inbox_id,
    )
    return await h.repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind=entry_type,
        target_table="journal_entries",
        target_id=entry_id,
        title=action_title,
        source_quote=item.source_quote,
        payload=action_payload,
        status="active",
    )


_PERSIST_ITEM_HANDLERS: dict[str, Callable[..., Any]] = {
    "task": _persist_task_item,
    "shopping": _persist_shopping_item,
    "expense": _persist_expense_item,
    "shopping_remove": _persist_shopping_remove_item,
    "pantry_add": _persist_pantry_add_item,
    "pantry_remove": _persist_pantry_remove_item,
    "pantry_expiry": _persist_pantry_expiry_item,
    "profile_update": _persist_profile_update_item,
    "pulse_slot_toggle": _persist_pulse_slot_toggle_item,
    "recipe_add": _persist_recipe_add_item,
    "meal_log": _persist_meal_log_item,
    "weight_log": _persist_weight_log_item,
    "workout_log": _persist_workout_log_item,
    "pulse_log": _persist_pulse_log_item,
    "rollover_tasks": _persist_rollover_tasks_item,
    "shift_bedtime": _persist_shift_bedtime_item,
    "shift_wake": _persist_shift_wake_item,
    "task_delete": _persist_task_delete_item,
    "reminder_delete": _persist_reminder_delete_item,
    "reminder": _persist_reminder_item,
    "calendar_event": _persist_calendar_event_item,
}


async def _persist_parsed_items(
    db,
    user: dict[str, Any],
    inbox_row: dict[str, Any],
    parsed: InboxParseResult,
    local_date: str,
    now_utc: Optional[datetime.datetime] = None,
    llm_client_instance: Optional[LLMClient] = None,
    extra_items: Optional[list[ParsedInboxItem]] = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    h = _hub()
    actions: list[dict[str, Any]] = []
    clarifications: list[dict[str, Any]] = []
    now = now_utc or h.utc_now()
    all_items = list(extra_items or []) + list(parsed.items or [])
    is_single_item = len(all_items) == 1
    pre_parsed_meals = await _pre_parse_batch_meals(
        db,
        user,
        inbox_row,
        all_items,
        is_single_item=is_single_item,
        llm_client_instance=llm_client_instance,
    )
    ctx = _PersistBatchContext(
        db=db,
        user=user,
        inbox_row=inbox_row,
        inbox_id=int(inbox_row["id"]),
        source=str(inbox_row.get("source") or "text"),
        local_date=local_date,
        now=now,
        tz_user=str(user.get("timezone") or "UTC"),
        student_mode=is_student_mode(user),
        is_single_item=is_single_item,
        llm_client_instance=llm_client_instance,
        pre_parsed_meals=pre_parsed_meals,
    )

    for idx, item in enumerate(all_items):
        kind = item.kind
        if ctx.student_mode and kind in _STUDENT_REMAPPED_KINDS:
            kind = "task" if kind == "shopping" else "diary"
        handler = _PERSIST_ITEM_HANDLERS.get(kind)
        if handler is not None:
            action_id = await handler(ctx, idx, item)
        else:
            action_id = await _persist_journal_or_done_item(ctx, idx, item, kind)

        action_row = await h.repo.get_inbox_action(db, user["id"], action_id)
        if action_row:
            actions.append(action_row)
            if action_row.get("status") == "clarifying":
                clarifications.append(action_row)

    return actions, clarifications
