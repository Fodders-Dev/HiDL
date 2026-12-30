"""Write MCP tools for HiDL (tasks, reminders, shopping, pantry, expenses, diary, calendar, partner nudge)."""

from __future__ import annotations

import html
from typing import Any

import aiosqlite

from config import MCPSettings
from mcp_server.tools_common import ToolError, _hub, _now_utc_naive, _validate_iso_date
from utils.rows import rows_to_dicts
from utils.time import local_date_str, parse_hhmm


async def _tool_add_task(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    title = str(args.get("title") or "").strip()
    if not title:
        raise ToolError("Параметр title обязателен.")
    tz = user.get("timezone") or "UTC"
    target_date = _validate_iso_date(args.get("date")) or local_date_str(_now_utc_naive(), tz)
    is_important = bool(args.get("is_important", False))
    task_id = await _hub().repo.add_day_plan_item(
        db,
        user["id"],
        target_date,
        title,
        category="mcp_chatgpt",
        is_important=is_important,
    )
    return {"ok": True, "task_id": task_id, "date": target_date, "title": title, "is_important": is_important}


async def _tool_set_task_done(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    repo = _hub().repo
    if args.get("task_id") is None:
        raise ToolError("Параметр task_id обязателен.")
    try:
        task_id = int(args["task_id"])
    except (TypeError, ValueError) as exc:
        raise ToolError("task_id должен быть целым числом.") from exc
    done = bool(args.get("done", True))
    uid = int(user["id"])
    item = await repo.get_day_plan_item(db, uid, task_id)
    if not item:
        raise ToolError(f"Задача #{task_id} не найдена у пользователя.")
    await repo.mark_day_plan_item_done(db, task_id, done=done, user_id=uid)
    return {"ok": True, "task_id": task_id, "title": item["title"], "done": done}


async def _tool_add_reminder(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    hub = _hub()
    repo = hub.repo
    title = str(args.get("title") or "").strip()
    if not title:
        raise ToolError("Параметр title обязателен.")
    raw_time = str(args.get("reminder_time") or "").strip()
    parsed_time = parse_hhmm(raw_time)
    if not parsed_time:
        raise ToolError("Параметр reminder_time обязателен в формате HH:MM (например 14:30).")
    hhmm = parsed_time.strftime("%H:%M")
    target_date = _validate_iso_date(args.get("date"))
    freq = int(args.get("frequency_days") or 9999)
    if freq < 1:
        freq = 9999

    rem_id = await repo.create_custom_reminder(
        db,
        user_id=user["id"],
        title=title,
        reminder_time=hhmm,
        frequency_days=freq,
    )
    today_str = local_date_str(_now_utc_naive(), user.get("timezone") or "UTC")
    if target_date and freq >= 9999 and target_date > today_str:
        last_sent = hub.compute_one_time_last_sent(target_date, today_str, freq)
        if last_sent:
            await repo.set_custom_reminder_sent(db, rem_id, last_sent)
    return {
        "ok": True,
        "reminder_id": rem_id,
        "title": title,
        "reminder_time": hhmm,
        "target_date": target_date or today_str,
        "frequency_days": freq,
    }


async def _tool_manage_shopping(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    repo = _hub().repo
    action = str(args.get("action") or "add").strip().lower()
    name = str(args.get("item_name") or "").strip()
    scope = str(args.get("scope") or "household").strip().lower()
    if scope not in {"household", "personal"}:
        scope = "household"
    if not name:
        raise ToolError("Параметр item_name обязателен.")

    if action == "add":
        qty = float(args.get("quantity") or 1.0)
        if qty <= 0:
            qty = 1.0
        unit = str(args.get("unit") or "шт").strip() or "шт"
        item_id = await repo.create_shopping_item(
            db, user["id"], name, qty=qty, unit=unit, category="food", scope=scope
        )
        return {"ok": True, "action": "added", "item_id": item_id, "item_name": name, "quantity": qty, "unit": unit, "scope": scope}

    if action == "remove":
        removed = await repo.find_and_delete_shopping_item_by_name(db, user["id"], name, scope=scope)
        if not removed:
            return {"ok": False, "action": "remove", "found": False, "item_name": name}
        return {"ok": True, "action": "removed", "found": True, "item_name": removed.get("item_name")}

    if action == "mark_bought":
        rows = rows_to_dicts(await repo.list_shopping_items(db, user["id"], scope=scope))
        target = next(
            (r for r in rows if repo._haystack_matches_query(str(r.get("item_name") or ""), name)),  # noqa: SLF001
            None,
        )
        if not target:
            return {"ok": False, "action": "mark_bought", "found": False, "item_name": name}
        await repo.mark_shopping_bought(db, user["id"], int(target["id"]), bought=True, scope=scope)
        return {"ok": True, "action": "marked_bought", "found": True, "item_name": target.get("item_name")}

    raise ToolError("action должен быть 'add', 'remove' или 'mark_bought'.")


async def _tool_add_pantry_item(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    name = str(args.get("name") or "").strip()
    if not name:
        raise ToolError("Параметр name обязателен.")
    amount = float(args.get("amount") or 1.0)
    unit = str(args.get("unit") or "шт").strip() or "шт"
    category = str(args.get("category") or "прочее").strip() or "прочее"
    expires_at = _validate_iso_date(args.get("expires_at"))
    item_id = await _hub().repo.create_pantry_item(
        db,
        user["id"],
        name=name,
        amount=amount,
        unit=unit,
        expires_at=expires_at,
        category=category,
    )
    return {
        "ok": True,
        "pantry_item_id": item_id,
        "name": name,
        "amount": amount,
        "unit": unit,
        "category": category,
        "expires_at": expires_at,
    }


async def _tool_add_expense(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    try:
        amount = float(args.get("amount"))
    except (TypeError, ValueError) as exc:
        raise ToolError("Параметр amount должен быть положительным числом.") from exc
    if amount <= 0:
        raise ToolError("Сумма траты должна быть больше 0.")
    category = str(args.get("category") or "другое").strip() or "другое"
    exp_id = await _hub().repo.add_expense(db, user["id"], amount, category)
    return {"ok": True, "expense_id": exp_id, "amount": amount, "category": category}


async def _tool_add_diary_entry(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    if not settings.allow_diary:
        raise ToolError("Доступ к личному дневнику отключён (MCP_ALLOW_DIARY=0).")
    entry_type = str(args.get("entry_type") or "diary").strip().lower()
    if entry_type not in {"diary", "idea", "done"}:
        raise ToolError("entry_type должен быть 'diary', 'idea' или 'done'.")
    text = str(args.get("text") or "").strip()
    if not text:
        raise ToolError("Параметр text обязателен.")
    title = str(args.get("title") or text[:60]).strip()
    model_note = str(args.get("model_note") or "").strip()
    raw_tags = args.get("tags")
    tags = [str(t).strip() for t in raw_tags if str(t).strip()][:6] if isinstance(raw_tags, list) else []
    entry_date = local_date_str(_now_utc_naive(), user.get("timezone") or "UTC")

    entry_id = await _hub().repo.create_journal_entry(
        db,
        user_id=user["id"],
        entry_type=entry_type,
        entry_date=entry_date,
        source="mcp_chatgpt",
        user_text=text,
        title=title,
        model_note=model_note,
        tags=tags,
    )
    return {
        "ok": True,
        "entry_id": entry_id,
        "entry_type": entry_type,
        "entry_date": entry_date,
        "source": "mcp_chatgpt",
        "title": title,
    }


async def _tool_add_calendar_event(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    title = str(args.get("title") or "").strip()
    if not title:
        raise ToolError("Параметр title обязателен.")
    event_date = _validate_iso_date(args.get("date"))
    if not event_date:
        raise ToolError("Параметр date (YYYY-MM-DD) обязателен.")
    st_raw = str(args.get("start_time") or "").strip()
    en_raw = str(args.get("end_time") or "").strip()
    st_t = parse_hhmm(st_raw)
    en_t = parse_hhmm(en_raw)
    if not st_t or not en_t:
        raise ToolError("Параметры start_time и end_time обязательны в формате HH:MM.")
    if en_t <= st_t:
        raise ToolError("end_time должен быть позже start_time.")

    res = await _hub().calendar_service.create_unified_event(
        db,
        user,
        title=title,
        event_date=event_date,
        start_time=st_t.strftime("%H:%M"),
        end_time=en_t.strftime("%H:%M"),
        location=str(args.get("location") or "").strip(),
        description=str(args.get("description") or "").strip(),
        category="mcp_chatgpt",
        push_to_google=True,
    )
    return res


async def _tool_nudge_partner(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
    *,
    telegram_bot: Any = None,
) -> dict[str, Any]:
    _ = settings
    hub = _hub()
    repo = hub.repo
    household_service = hub.household_service
    now_utc = _now_utc_naive()
    uid = int(user["id"])
    action = str(args.get("action") or "request").strip().lower()
    actor_name = str(user.get("name") or "Партнёр").strip()
    hid = await repo.get_or_create_household(db, uid)

    if action == "care":
        nudge_key = str(args.get("nudge_key") or "").strip().lower()
        if nudge_key not in household_service.CARE_NUDGES:
            raise ToolError(
                "nudge_key должен быть одним из: thanks, water, break, hug."
            )
        res = await household_service.send_care_nudge(
            telegram_bot, db, user, nudge_key, now_utc=now_utc
        )
        return {"action": "care", "nudge_key": nudge_key, **res}

    if action == "request":
        text = str(args.get("text") or "").strip()
        if not text:
            raise ToolError("Для action='request' обязателен непустой параметр text.")
        if len(text) > 300:
            text = text[:300]
        created = await repo.create_household_request(
            db,
            hid,
            uid,
            actor_name,
            text,
            kind="request",
            status="open",
            now_utc=now_utc,
        )
        notify = await household_service.notify_household_partners_detailed(
            telegram_bot,
            db,
            user,
            f"💌 <b>{html.escape(actor_name)}</b> просит: {html.escape(text)}",
            now_utc=now_utc,
        )
        return {
            "ok": True,
            "action": "request",
            "request_id": int(created["id"]),
            "text": text,
            **notify,
        }

    raise ToolError("action должен быть 'request' или 'care'.")
