"""Read-only MCP tools for HiDL (today, tasks, shopping, kitchen, finance, diary, search/fetch, karma, portrait, calendar)."""

from __future__ import annotations

import datetime
import json
from typing import Any

import aiosqlite

from config import MCPSettings
from mcp_server.tools_common import (
    _DIET_TAGS,
    ToolError,
    _hub,
    _item_url,
    _now_utc_naive,
    _recipe_allowed,
    _scale_recipe,
    _validate_iso_date,
)
from utils.rows import row_to_dict, rows_to_dicts
from utils.time import format_time_local, local_date_str


async def _tool_get_today(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    hub = _hub()
    repo = hub.repo
    now_utc = _now_utc_naive()
    tz = user.get("timezone") or "UTC"
    local_date = _validate_iso_date(args.get("date")) or local_date_str(now_utc, tz)
    local_hhmm = format_time_local(now_utc, tz)

    await repo.ensure_user_tasks_for_date(db, user["id"], local_date)
    await repo.ensure_regular_tasks(db, user["id"], local_date)

    routines = rows_to_dicts(await repo.list_user_routines(db, user["id"]))
    routine_tasks = rows_to_dicts(await repo.get_tasks_for_day(db, user["id"], local_date))
    status_by_rid = {t.get("routine_id"): t.get("status") for t in routine_tasks}

    plan_items = rows_to_dicts(await repo.list_day_plan_items(db, user["id"], local_date))
    custom_reminders = rows_to_dicts(await repo.list_custom_reminders(db, user["id"]))
    custom_statuses = await repo.custom_statuses_for_date(db, user["id"], local_date)
    reg_due = rows_to_dicts(
        await repo.list_regular_tasks(db, user["id"], due_only=True, local_date=local_date, due_in_days=1)
    )
    wellness = await repo.get_wellness(db, user["id"])
    window_days = int((wellness or {}).get("expiring_window_days", 3))
    soon_pantry, expired_pantry = await repo.pantry_expiring(db, user["id"], local_date, window_days=window_days)
    karma_state = await repo.get_or_create_karma_state(db, user["id"])
    karma_score = int(karma_state.get("score") if karma_state.get("score") is not None else 70)
    karma_mode = hub.karma_service.get_karma_mode(karma_score)
    cal_events_today = await hub.calendar_service.get_unified_events_for_date(db, user["id"], local_date)
    raw_meal_plan_today = await repo.get_meal_plan_for_date(db, user["id"], local_date)
    meal_plan_today = await hub.kitchen_ai.filter_meal_plan_rows_for_user(
        db, int(user["id"]), raw_meal_plan_today
    )

    payload: dict[str, Any] = {
        "local_date": local_date,
        "local_time": local_hhmm,
        "timezone": tz,
        "wake_up_time": user.get("wake_up_time"),
        "sleep_time": user.get("sleep_time"),
        "karma": {
            "score": karma_score,
            "mode": karma_mode["code"],
            "label": karma_mode["label"],
            "debts": {
                "sleep": int(karma_state.get("sleep_debt") or 0),
                "food": int(karma_state.get("food_debt") or 0),
                "tasks": int(karma_state.get("tasks_debt") or 0),
                "hygiene": int(karma_state.get("hygiene_debt") or 0),
            },
            "sick_freeze_active": hub.karma_service.is_sick_freeze_active(user, now_utc),
        },
        "calendar_events": [
            {
                "event_date": e.get("event_date"),
                "start_time": e.get("start_time"),
                "end_time": e.get("end_time"),
                "is_all_day": bool(e.get("is_all_day")),
                "title": e.get("title"),
                "location": e.get("location") or "",
                "source": e.get("source"),
                "is_busy": bool(e.get("is_busy", 1)),
            }
            for e in cal_events_today
        ],
        "meal_plan_today": [
            {
                "meal_slot": m.get("meal_slot"),
                "title": m.get("title"),
                "recipe_id": m.get("recipe_id") or "",
                "time_minutes": int(m.get("time_minutes") or 20),
                "status": m.get("status") or "planned",
            }
            for m in meal_plan_today
        ],
        "routines": [
            {
                "routine_id": r.get("routine_id"),
                "title": r.get("title"),
                "reminder_time": r.get("reminder_time"),
                "status": status_by_rid.get(r.get("routine_id"), "pending"),
            }
            for r in routines
        ],
        "day_plan_tasks": [
            {
                "id": p.get("id"),
                "title": p.get("title"),
                "is_important": bool(p.get("is_important")),
                "done": bool(p.get("done")),
            }
            for p in plan_items
        ],
        "custom_reminders": [
            {
                "id": c.get("id"),
                "title": c.get("title"),
                "reminder_time": c.get("reminder_time"),
                "frequency_days": c.get("frequency_days"),
                "last_sent_date": c.get("last_sent_date"),
                "today_status": custom_statuses.get(c.get("id"), "pending"),
            }
            for c in custom_reminders
        ],
        "home_tasks_due": [
            {
                "id": t.get("id"),
                "title": t.get("title"),
                "zone": t.get("zone"),
                "next_due_date": t.get("next_due_date"),
            }
            for t in reg_due[:10]
        ],
        "pantry_alerts": {
            "expiring_soon": [
                {"id": row["id"], "name": row["name"], "expires_at": row["expires_at"]}
                for row in soon_pantry
            ],
            "expired": [
                {"id": row["id"], "name": row["name"], "expires_at": row["expires_at"]}
                for row in expired_pantry
            ],
        },
        "diary_enabled": settings.allow_diary,
    }
    if settings.allow_diary:
        recent_diary = await repo.list_journal_entries(db, user["id"], limit=5)
        payload["recent_diary"] = [
            {
                "id": e["id"],
                "entry_date": e["entry_date"],
                "entry_type": e["entry_type"],
                "source": e["source"],
                "title": e["title"],
                "user_text": e["user_text"],
                "model_note": e.get("model_note") or "",
            }
            for e in recent_diary
        ]
    return payload


async def _tool_list_tasks(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    repo = _hub().repo
    now_utc = _now_utc_naive()
    tz = user.get("timezone") or "UTC"
    target_date = _validate_iso_date(args.get("date")) or local_date_str(now_utc, tz)
    plan_items = rows_to_dicts(await repo.list_day_plan_items(db, user["id"], target_date))
    reminders = rows_to_dicts(await repo.list_custom_reminders(db, user["id"]))
    return {
        "date": target_date,
        "day_plan_tasks": [
            {
                "id": p.get("id"),
                "title": p.get("title"),
                "category": p.get("category"),
                "is_important": bool(p.get("is_important")),
                "done": bool(p.get("done")),
            }
            for p in plan_items
        ],
        "custom_reminders": [
            {
                "id": c.get("id"),
                "title": c.get("title"),
                "reminder_time": c.get("reminder_time"),
                "frequency_days": c.get("frequency_days"),
                "target_weekday": c.get("target_weekday"),
                "last_sent_date": c.get("last_sent_date"),
            }
            for c in reminders
        ],
    }


async def _tool_list_shopping(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    repo = _hub().repo
    scope = str(args.get("scope") or "all").strip().lower()
    if scope not in {"household", "personal", "all"}:
        raise ToolError("scope должен быть 'household', 'personal' или 'all'.")
    out: dict[str, Any] = {"scope": scope}
    scopes = ("household", "personal") if scope == "all" else (scope,)
    for sc in scopes:
        rows = rows_to_dicts(await repo.list_shopping_items(db, user["id"], scope=sc))
        out[sc] = [
            {
                "id": r.get("id"),
                "item_name": r.get("item_name"),
                "quantity": r.get("quantity"),
                "unit": r.get("unit"),
                "category": r.get("category"),
                "is_bought": bool(r.get("is_bought")),
            }
            for r in rows
        ]
    return out


async def _tool_get_kitchen(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    hub = _hub()
    repo = hub.repo
    pantry = rows_to_dicts(await repo.list_pantry_items(db, user["id"]))
    wellness = await repo.get_wellness(db, user["id"])
    profile = (wellness or {}).get("meal_profile", "omnivore")
    if profile not in _DIET_TAGS:
        profile = "omnivore"

    servings = max(1, min(12, int(args.get("servings") or 2)))
    max_minutes = int(args["max_minutes"]) if args.get("max_minutes") is not None else None
    category = str(args.get("category") or "").strip().lower()

    all_recipes = await hub.kitchen_ai.load_recipes_for_user(db, user["id"])
    recipes_out = []
    for r in all_recipes:
        if not _recipe_allowed(r, profile):
            continue
        t_min = int(r.get("time_minutes") or 0)
        if max_minutes is not None and t_min > max_minutes:
            continue
        tags = set(r.get("tags") or [])
        if category and category != "all" and category not in tags:
            continue
        recipes_out.append(_scale_recipe(r, servings))

    advice = await hub.fitness_nutrition.get_daily_nutrition_advice(
        db, user, now_utc=_now_utc_naive()
    )
    return {
        "meal_profile": profile,
        "daily_nutrition": {
            "local_date": advice["local_date"],
            "targets": advice["targets"],
            "eaten": advice["eaten"],
            "remaining": advice["remaining"],
            "eat_more": advice["eat_more"],
            "go_easy_on": advice["go_easy_on"],
        },
        "pantry_items": [
            {
                "id": p.get("id"),
                "name": p.get("name"),
                "amount": p.get("amount"),
                "unit": p.get("unit"),
                "category": p.get("category"),
                "expires_at": p.get("expires_at"),
            }
            for p in pantry
        ],
        "recipes": recipes_out[:10],
    }


async def _tool_get_finance(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    repo = _hub().repo
    days = max(1, min(90, int(args.get("days") or 7)))
    recent = rows_to_dicts(await repo.expenses_last_days(db, user["id"], days=days))
    month_total = float(await repo.monthly_expense_sum(db, user["id"]) or 0.0)
    budget = await repo.get_budget(db, user["id"])
    by_category: dict[str, float] = {}
    window_total = 0.0
    for e in recent:
        amt = float(e.get("amount") or 0.0)
        cat = str(e.get("category") or "другое")
        by_category[cat] = round(by_category.get(cat, 0.0) + amt, 2)
        window_total += amt
    return {
        "window_days": days,
        "window_total": round(window_total, 2),
        "month_total": round(month_total, 2),
        "monthly_limit": float(budget["monthly_limit"]) if budget and budget["monthly_limit"] else None,
        "by_category": by_category,
        "recent_expenses": [
            {
                "id": e.get("id"),
                "amount": e.get("amount"),
                "category": e.get("category"),
                "created_at": e.get("created_at"),
            }
            for e in recent[:20]
        ],
    }


async def _tool_get_diary(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    if not settings.allow_diary:
        raise ToolError("Доступ к личному дневнику отключён (MCP_ALLOW_DIARY=0).")
    raw_type = str(args.get("entry_type") or "all").strip().lower()
    entry_type = raw_type if raw_type in {"diary", "idea", "done"} else None
    limit = max(1, min(30, int(args.get("limit") or 10)))
    rows = await _hub().repo.list_journal_entries(db, user["id"], entry_type=entry_type, limit=limit)
    return {
        "entries": [
            {
                "id": r.get("id"),
                "entry_date": r.get("entry_date"),
                "entry_type": r.get("entry_type"),
                "source": r.get("source"),
                "title": r.get("title"),
                "user_text": r.get("user_text"),
                "model_note": r.get("model_note") or "",
            }
            for r in rows
        ]
    }


async def _tool_search_diary(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    if not settings.allow_diary:
        raise ToolError("Доступ к личному дневнику отключён (MCP_ALLOW_DIARY=0).")
    query = str(args.get("query") or "").strip()
    limit = max(1, min(30, int(args.get("limit") or 10)))
    matches = await _hub().repo.search_user_notes(db, user["id"], query, limit=limit)
    return {"query": query, "results": matches}


async def _tool_search(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    repo = _hub().repo
    query = str(args.get("query") or "").strip()
    now_utc = _now_utc_naive()
    today = local_date_str(now_utc, user.get("timezone") or "UTC")
    results: list[dict[str, Any]] = []

    def _matches(txt: str) -> bool:
        if not query:
            return True
        return repo._haystack_matches_query(txt, query)  # noqa: SLF001

    for t in rows_to_dicts(await repo.list_day_plan_items(db, user["id"], today)):
        title = str(t.get("title") or "")
        if _matches(title):
            results.append(
                {
                    "id": f"task:{t['id']}",
                    "title": f"Задача ({today}): {title}",
                    "url": _item_url(settings, "task", t["id"]),
                    "text": f"Статус: {'выполнена' if t.get('done') else 'открыта'}",
                }
            )

    for r in rows_to_dicts(await repo.list_custom_reminders(db, user["id"])):
        title = str(r.get("title") or "")
        if _matches(title):
            results.append(
                {
                    "id": f"reminder:{r['id']}",
                    "title": f"Напоминание: {title} ({r.get('reminder_time')})",
                    "url": _item_url(settings, "reminder", r["id"]),
                    "text": f"Время: {r.get('reminder_time')}, повтор: {r.get('frequency_days')} дн.",
                }
            )

    for sc in ("household", "personal"):
        for s in rows_to_dicts(await repo.list_shopping_items(db, user["id"], scope=sc)):
            name = str(s.get("item_name") or "")
            if _matches(name):
                results.append(
                    {
                        "id": f"shopping:{s['id']}",
                        "title": f"Покупка ({sc}): {name}",
                        "url": _item_url(settings, "shopping", s["id"]),
                        "text": f"Количество: {s.get('quantity')} {s.get('unit')}, куплено={bool(s.get('is_bought'))}",
                    }
                )

    for p in rows_to_dicts(await repo.list_pantry_items(db, user["id"])):
        name = str(p.get("name") or "")
        if _matches(name):
            results.append(
                {
                    "id": f"pantry:{p['id']}",
                    "title": f"Холодильник: {name}",
                    "url": _item_url(settings, "pantry", p["id"]),
                    "text": f"{p.get('amount')} {p.get('unit')}, категория: {p.get('category')}",
                }
            )

    if settings.allow_diary:
        diary_rows = await repo.search_journal_entries(db, user["id"], query, limit=8)
        for d in diary_rows:
            results.append(
                {
                    "id": f"diary:{d['id']}",
                    "title": f"Дневник ({d.get('entry_date')}): {d.get('title')}",
                    "url": _item_url(settings, "diary", d["id"]),
                    "text": str(d.get("user_text") or ""),
                }
            )

    return {"results": results[:20]}


async def _tool_fetch(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    repo = _hub().repo
    raw_id = str(args.get("id") or "").strip()
    if ":" not in raw_id:
        raise ToolError("Некорректный id: ожидался формат <type>:<numeric_id>.")
    kind, id_part = raw_id.split(":", 1)
    try:
        item_id = int(id_part)
    except ValueError as exc:
        raise ToolError(f"Некорректный числовой id: {raw_id!r}") from exc

    uid = int(user["id"])
    if kind == "task":
        row = await repo.get_day_plan_item(db, uid, item_id)
        if not row:
            raise ToolError(f"Задача {raw_id} не найдена.")
        d = row_to_dict(row)
        return {
            "id": raw_id,
            "title": d.get("title"),
            "text": f"Задача на план дня: {d.get('title')} (выполнена={bool(d.get('done'))})",
            "url": _item_url(settings, "task", item_id),
            "metadata": d,
        }
    if kind == "reminder":
        row = await repo.get_custom_reminder(db, uid, item_id)
        if not row:
            raise ToolError(f"Напоминание {raw_id} не найдено.")
        d = row_to_dict(row)
        return {
            "id": raw_id,
            "title": d.get("title"),
            "text": f"Напоминание на {d.get('reminder_time')}: {d.get('title')}",
            "url": _item_url(settings, "reminder", item_id),
            "metadata": d,
        }
    if kind == "shopping":
        cur = await db.execute("SELECT * FROM shopping_list WHERE id = ?", (item_id,))
        row = await cur.fetchone()
        if not row:
            raise ToolError(f"Позиция покупок {raw_id} не найдена.")
        d = row_to_dict(row)
        hh_id = await repo.get_or_create_household(db, uid)
        if d.get("user_id") != uid and d.get("household_id") != hh_id:
            raise ToolError(f"Нет доступа к {raw_id}.")
        return {
            "id": raw_id,
            "title": d.get("item_name"),
            "text": f"{d.get('item_name')} — {d.get('quantity')} {d.get('unit')}",
            "url": _item_url(settings, "shopping", item_id),
            "metadata": d,
        }
    if kind == "pantry":
        hh_id = await repo.get_or_create_household(db, uid)
        cur = await db.execute(
            "SELECT * FROM pantry_items WHERE id = ? AND household_id = ?",
            (item_id, hh_id),
        )
        row = await cur.fetchone()
        if not row:
            raise ToolError(f"Продукт {raw_id} не найден.")
        d = row_to_dict(row)
        return {
            "id": raw_id,
            "title": d.get("name"),
            "text": f"{d.get('name')} — {d.get('amount')} {d.get('unit')}",
            "url": _item_url(settings, "pantry", item_id),
            "metadata": d,
        }
    if kind in {"diary", "inbox"}:
        if not settings.allow_diary:
            raise ToolError("Доступ к личному дневнику отключён (MCP_ALLOW_DIARY=0).")
        d = await repo.get_journal_entry(db, uid, item_id)
        if not d:
            raise ToolError(f"Запись {raw_id} не найдена.")
        return {
            "id": raw_id,
            "title": d.get("title"),
            "text": d.get("user_text"),
            "url": _item_url(settings, "diary", item_id),
            "metadata": d,
        }
    raise ToolError(f"Неизвестный тип объекта: {kind!r}")


async def _tool_get_karma(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    hub = _hub()
    repo = hub.repo
    now_utc = _now_utc_naive()
    tz = user.get("timezone") or "UTC"
    local_date = _validate_iso_date(args.get("date")) or local_date_str(now_utc, tz)
    uid = int(user["id"])
    state = await repo.get_or_create_karma_state(db, uid)
    score = int(state.get("score") if state.get("score") is not None else 70)
    mode = hub.karma_service.get_karma_mode(score)
    events = await repo.list_karma_events(db, uid, limit=10)
    checkins = await repo.list_pulse_checkins_for_date(db, uid, local_date)
    return {
        "local_date": local_date,
        "score": score,
        "mode": mode["code"],
        "label": mode["label"],
        "sick_freeze_active": hub.karma_service.is_sick_freeze_active(user, now_utc),
        "sick_until_utc": user.get("sick_until_utc"),
        "debts": {
            "sleep": int(state.get("sleep_debt") or 0),
            "food": int(state.get("food_debt") or 0),
            "tasks": int(state.get("tasks_debt") or 0),
            "hygiene": int(state.get("hygiene_debt") or 0),
        },
        "streaks": {
            "sleep": int(state.get("sleep_streak") or 0),
            "food": int(state.get("food_streak") or 0),
            "tasks": int(state.get("tasks_streak") or 0),
            "hygiene": int(state.get("hygiene_streak") or 0),
        },
        "pulse_checkins": [
            {
                "slot_key": c.get("slot_key"),
                "domain": c.get("domain"),
                "status": c.get("status"),
                "snooze_count": int(c.get("snooze_count") or 0),
            }
            for c in checkins
        ],
        "recent_events": [
            {
                "local_date": e.get("local_date"),
                "domain": e.get("domain"),
                "event_type": e.get("event_type"),
                "delta": int(e.get("delta") or 0),
                "score_after": int(e.get("score_after") or 0),
                "reason": e.get("reason") or "",
            }
            for e in events
        ],
    }


async def _tool_get_portrait(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    hub = _hub()
    repo = hub.repo
    now_utc = _now_utc_naive()
    uid = int(user["id"])
    memory = await hub.context_builder.refresh_user_portrait_if_needed(db, user, now_utc=now_utc)
    karma_state = await repo.get_or_create_karma_state(db, uid)
    wellness = await repo.get_wellness(db, uid)
    meal_profile = str((dict(wellness) if wellness else {}).get("meal_profile") or "omnivore")
    try:
        patterns = json.loads(memory.get("patterns_json") or "[]")
        if not isinstance(patterns, list):
            patterns = []
    except Exception:
        patterns = []
    score = int(karma_state.get("score") if karma_state.get("score") is not None else 70)
    return {
        "karma_score": score,
        "karma_mode": hub.karma_service.get_karma_mode(score)["code"],
        "meal_profile": meal_profile,
        "schedule": {
            "weekday_wake": user.get("wake_up_time") or "08:00",
            "weekday_sleep": user.get("sleep_time") or "23:00",
            "weekend_wake": user.get("weekend_wake_up_time") or user.get("wake_up_time") or "08:00",
            "weekend_sleep": user.get("weekend_sleep_time") or user.get("sleep_time") or "23:00",
        },
        "patterns": patterns,
        "portrait_text": memory.get("portrait_text") or "",
        "last_refreshed_at": memory.get("last_refreshed_at"),
    }


async def _tool_get_calendar(
    db: aiosqlite.Connection,
    user: dict[str, Any],
    settings: MCPSettings,
    args: dict[str, Any],
) -> dict[str, Any]:
    hub = _hub()
    repo = hub.repo
    now_utc = _now_utc_naive()
    tz = user.get("timezone") or "UTC"
    start_date = _validate_iso_date(args.get("date")) or local_date_str(now_utc, tz)
    days = max(1, min(14, int(args.get("days") or 3)))
    end_date = (datetime.date.fromisoformat(start_date) + datetime.timedelta(days=days - 1)).isoformat()

    conns = await repo.list_user_calendar_connections(db, int(user["id"]), enabled_only=False)
    events = await hub.calendar_service.get_unified_events_range(db, int(user["id"]), start_date, end_date)
    return {
        "start_date": start_date,
        "end_date": end_date,
        "days": days,
        "connections": [
            {
                "provider": c.get("provider"),
                "label": c.get("label"),
                "enabled": bool(c.get("enabled")),
                "last_sync_at": c.get("last_sync_at"),
                "last_error": c.get("last_error") or "",
            }
            for c in conns
        ],
        "events": [
            {
                "event_date": e.get("event_date"),
                "start_time": e.get("start_time"),
                "end_time": e.get("end_time"),
                "is_all_day": bool(e.get("is_all_day")),
                "title": e.get("title"),
                "location": e.get("location") or "",
                "source": e.get("source"),
                "is_busy": bool(e.get("is_busy", 1)),
            }
            for e in events
        ],
    }
