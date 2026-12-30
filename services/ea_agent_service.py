"""Ограниченный безопасный tool-calling агент личного ассистента (EA) HiDL.

Отвечает за многошаговые поручения (поиск и перенос/удаление встреч,
перекройка недели, черновики сообщений, поиск по дневнику и вебу).
Простые быстрые логи («съел яблоко», «встал!», «купить молоко») остаются
на лёгком fast-path в inbox_service.
"""

from __future__ import annotations

import asyncio
import datetime
import html
import json
import re
from typing import Any, Optional

from db import repositories as repo
from llm_client import LLMClient, ToolCall, client as default_llm_client
from services import calendar_service, context_builder, kitchen_ai
from services.ea_agent_schemas import (  # noqa: F401
    EA_CONFIRM_KINDS,
    MAX_STEPS,
    TOTAL_TIMEOUT_SEC,
    _EA_FOOD_SLOTS,
    _EA_PREF_FIELDS,
    _EA_SIGNAL_PATTERNS,
    _EA_SYSTEM_PROMPT,
    _FAST_SIMPLE_LOG_RE,
    _MEAL_PROFILE_LABELS,
    _MULTISTEP_SPLIT_RE,
    _assistant_tool_message,
    _build_tool_schemas,
    _format_utc_in_tz,
    _load_json_dict,
    _parse_bounded_int,
    _parse_iso_to_utc,
    _valid_iso_date,
    _validate_pref_proposal,
    should_use_ea_agent,
)
from services.inbox_parser import compute_one_time_last_sent
from utils.profile import TOGGLEABLE_PULSE_SLOTS, is_module_enabled, is_student_mode
from utils.rows import rows_to_dicts
from utils.time import format_date_display, local_date_str, parse_hhmm, tzinfo_from_string, utc_now
from utils.tone import tone_label


async def _record_ea_action(
    db,
    *,
    uid: int,
    inbox_id: int,
    item_kind: str,
    target_table: str,
    target_id: Optional[int],
    title: str,
    source_quote: str,
    payload: dict[str, Any],
    status: str,
    actions_created: list[dict[str, Any]],
) -> int:
    aid = await repo.create_inbox_action(
        db,
        user_id=uid,
        inbox_message_id=inbox_id,
        item_kind=item_kind,
        target_table=target_table,
        target_id=target_id,
        title=title,
        source_quote=source_quote,
        payload=payload,
        status=status,
    )
    row = await repo.get_inbox_action(db, uid, aid)
    if row:
        actions_created.append(row)
    return aid


async def _mark_action_executed(
    db,
    *,
    uid: int,
    inbox_id: int,
    action_id: int,
    title: str,
    payload: dict[str, Any],
) -> None:
    payload["executed"] = True
    await repo.update_inbox_action(
        db,
        uid,
        action_id,
        status="active",
        title=title,
        payload_json=json.dumps(payload, ensure_ascii=False),
    )
    await _sync_parent_inbox_status_safe(db, uid, inbox_id)


async def _find_owned_event(
    db, uid: int, event_id: int
) -> tuple[Optional[dict[str, Any]], str]:
    cal_ev = await repo.get_calendar_event(db, uid, int(event_id))
    if cal_ev:
        storage = "google_oauth" if str(cal_ev.get("source") or "") == "google_oauth" else "ics"
        return cal_ev, storage
    sch_ev = await repo.get_schedule_event(db, uid, int(event_id))
    if sch_ev:
        return sch_ev, "local"
    return None, ""


async def _list_owner_tasks_window(
    db,
    user: dict[str, Any],
    *,
    local_today: str,
    scope: str,
    query: str,
) -> dict[str, Any]:
    uid = int(user["id"])
    student = is_student_mode(user)
    start_d = (datetime.date.fromisoformat(local_today) - datetime.timedelta(days=3)).isoformat()
    end_d = (datetime.date.fromisoformat(local_today) + datetime.timedelta(days=14)).isoformat()
    needle = (query or "").strip().casefold()

    cur = await db.execute(
        """
        SELECT dpi.id, dpi.title, dpi.done, dpi.is_important, dpi.category, dp.plan_date
        FROM day_plan_items dpi
        JOIN day_plans dp ON dp.id = dpi.plan_id
        WHERE dp.user_id = ? AND dp.plan_date >= ? AND dp.plan_date <= ?
        ORDER BY dp.plan_date ASC, dpi.is_important DESC, dpi.id ASC
        LIMIT 80
        """,
        (uid, start_d, end_d),
    )
    dp_rows = rows_to_dicts(await cur.fetchall())
    tasks: list[dict[str, Any]] = []
    for r in dp_rows:
        if scope == "open" and r.get("done"):
            continue
        title = str(r.get("title") or "")
        if needle and needle not in title.casefold():
            continue
        tasks.append(
            {
                "task_kind": "day_plan_item",
                "task_id": int(r["id"]),
                "title": title,
                "plan_date": str(r.get("plan_date") or ""),
                "done": bool(r.get("done")),
                "important": bool(r.get("is_important")),
            }
        )

    regulars: list[dict[str, Any]] = []
    if not student and is_module_enabled(user, "home"):
        reg_rows = rows_to_dicts(
            await repo.list_regular_tasks(db, uid, due_only=False, local_date=local_today)
        )
        for r in reg_rows:
            title = str(r.get("title") or "")
            if needle and needle not in title.casefold():
                continue
            regulars.append(
                {
                    "task_kind": "regular_task",
                    "task_id": int(r["id"]),
                    "title": title,
                    "next_due_date": str(r.get("next_due_date") or ""),
                    "frequency_days": int(r.get("frequency_days") or 7),
                }
            )
    return {"day_plan_tasks": tasks[:40], "regular_tasks": regulars[:25]}


async def _search_owner_journal(
    db,
    uid: int,
    *,
    query: str,
    days: int,
    limit: int,
    local_today: str,
) -> list[dict[str, Any]]:
    eff_days = max(1, min(365, int(days or 30)))
    eff_limit = max(1, min(15, int(limit or 8)))
    cutoff = (datetime.date.fromisoformat(local_today) - datetime.timedelta(days=eff_days)).isoformat()
    q_clean = (query or "").strip()
    rows = (
        await repo.search_journal_entries(db, uid, q_clean, limit=eff_limit * 2)
        if q_clean
        else await repo.list_journal_entries(db, uid, limit=eff_limit * 2)
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        e_date = str(r.get("entry_date") or "")[:10]
        if e_date and e_date < cutoff:
            continue
        txt = re.sub(r"\s+", " ", str(r.get("user_text") or r.get("title") or "").strip())
        out.append(
            {
                "id": int(r["id"]),
                "date": e_date,
                "type": str(r.get("entry_type") or "diary"),
                "title": str(r.get("title") or "")[:120],
                "text": txt[:260] + ("…" if len(txt) > 260 else ""),
            }
        )
        if len(out) >= eff_limit:
            break
    return out


async def _execute_tool(
    db,
    user: dict[str, Any],
    call: ToolCall,
    *,
    inbox_id: int,
    now_utc: datetime.datetime,
    llm_client_instance: LLMClient,
    actions_created: list[dict[str, Any]],
) -> dict[str, Any]:
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    today = local_date_str(now_utc, tz)
    student = is_student_mode(user)
    args = call.arguments if isinstance(call.arguments, dict) else {}
    name = call.name

    if name == "get_today_snapshot":
        snap = await context_builder.build_user_day_snapshot(db, user, now_utc=now_utc)
        return {
            "ok": True,
            "local_date": snap["local_date"],
            "local_time": snap["local_time"],
            "timezone": tz,
            "open_thread": snap.get("open_thread") or "",
            "context_text": context_builder.format_context_for_llm(snap)[:2500],
        }

    if name == "search_calendar_events":
        query = str(args.get("query") or "").strip()
        d_from = _parse_bounded_int(args.get("days_from"), 0, min_val=-30, max_val=90)
        d_to = _parse_bounded_int(args.get("days_to"), 14, min_val=d_from, max_val=120)
        base_d = datetime.date.fromisoformat(today)
        tzinfo = tzinfo_from_string(tz)
        st_utc = datetime.datetime.combine(
            base_d + datetime.timedelta(days=d_from), datetime.time(0, 0), tzinfo
        ).astimezone(datetime.timezone.utc)
        en_utc = datetime.datetime.combine(
            base_d + datetime.timedelta(days=d_to), datetime.time(23, 59, 59), tzinfo
        ).astimezone(datetime.timezone.utc)
        events = await calendar_service.search_events(
            db, user, query=query, start_utc=st_utc, end_utc=en_utc, limit=15
        )
        return {"ok": True, "events": events, "count": len(events)}

    if name == "list_tasks":
        scope = str(args.get("scope") or "open").strip().lower()
        if scope not in {"open", "all"}:
            scope = "open"
        data = await _list_owner_tasks_window(
            db, user, local_today=today, scope=scope, query=str(args.get("query") or "")
        )
        return {"ok": True, **data}

    if name == "search_journal":
        days = _parse_bounded_int(args.get("days"), 30)
        limit = _parse_bounded_int(args.get("limit"), 8)
        entries = await _search_owner_journal(
            db, uid, query=str(args.get("query") or ""), days=days, limit=limit, local_today=today
        )
        return {"ok": True, "entries": entries, "count": len(entries)}

    if name == "search_pantry_and_recipes":
        if student:
            return {"ok": False, "error": "Недоступно в режиме ученика."}
        needle = str(args.get("query") or "").strip().casefold()
        pantry = rows_to_dicts(await repo.list_pantry_items(db, uid))
        recipes = await repo.list_user_recipes(db, uid, limit=60)
        p_out = [
            {"id": int(p["id"]), "name": str(p.get("name") or ""), "qty": p.get("quantity"), "unit": p.get("unit")}
            for p in pantry
            if not needle or needle in str(p.get("name") or "").casefold()
        ][:20]
        r_out = [
            {"key": str(r.get("recipe_key") or r.get("id") or ""), "title": str(r.get("title") or "")}
            for r in recipes
            if not needle or needle in str(r.get("title") or "").casefold()
        ][:15]
        return {"ok": True, "pantry": p_out, "recipes": r_out}

    if name == "web_search":
        q = str(args.get("query") or "").strip()
        if not q:
            return {"ok": False, "error": "Пустой поисковый запрос."}
        web_res = await llm_client_instance.search_web_json(
            'Ответь кратко и по фактам строго JSON: {"answer":"...","sources":[{"title":"...","url":"..."}]}',
            q,
            max_tokens=500,
            timeout_sec=10.0,
        )
        if not web_res.ok or not isinstance(web_res.data, dict):
            return {"ok": False, "error": web_res.error or "web_search_unavailable"}
        return {
            "ok": True,
            "answer": str(web_res.data.get("answer") or "")[:900],
            "sources": list(web_res.data.get("sources") or [])[:5],
        }

    if name == "create_reminder":
        title = str(args.get("title") or "").strip()
        d_str = _valid_iso_date(str(args.get("date") or "")) or today
        t_obj = parse_hhmm(str(args.get("time") or ""))
        if not title or t_obj is None:
            return {"ok": False, "error": "Нужны title, date (YYYY-MM-DD) и time (HH:MM)."}
        t_str = t_obj.strftime("%H:%M")
        rem_id = await repo.create_custom_reminder(
            db, user_id=uid, title=title, reminder_time=t_str, frequency_days=9999
        )
        shift_ls = compute_one_time_last_sent(d_str, today, freq=9999)
        if shift_ls:
            await repo.set_custom_reminder_sent(db, rem_id, shift_ls)
        await _record_ea_action(
            db,
            uid=uid,
            inbox_id=inbox_id,
            item_kind="reminder",
            target_table="custom_reminders",
            target_id=rem_id,
            title=title,
            source_quote=title,
            payload={"resolved_date": d_str, "resolved_time": t_str},
            status="active",
            actions_created=actions_created,
        )
        return {"ok": True, "reminder_id": rem_id, "title": title, "date": d_str, "time": t_str}

    if name == "create_task":
        title = str(args.get("title") or "").strip()
        if not title:
            return {"ok": False, "error": "Пустое название задачи."}
        p_date = _valid_iso_date(str(args.get("plan_date") or "")) or today
        task_id = await repo.add_day_plan_item(db, uid, p_date, title)
        await _record_ea_action(
            db,
            uid=uid,
            inbox_id=inbox_id,
            item_kind="task",
            target_table="day_plan_items",
            target_id=task_id,
            title=title,
            source_quote=title,
            payload={"plan_date": p_date, "created_date": today},
            status="active",
            actions_created=actions_created,
        )
        return {"ok": True, "task_id": task_id, "title": title, "plan_date": p_date}

    if name == "create_calendar_event":
        title = str(args.get("title") or "").strip()
        st_utc = _parse_iso_to_utc(str(args.get("start_iso") or ""), tz)
        if not title or st_utc is None:
            return {"ok": False, "error": "Нужны title и валидный start_iso."}
        dur_min = _parse_bounded_int(args.get("duration_min"), 60, min_val=15, max_val=720)
        tzinfo = tzinfo_from_string(tz)
        st_loc = st_utc.astimezone(tzinfo)
        en_loc = (st_utc + datetime.timedelta(minutes=dur_min)).astimezone(tzinfo)
        loc = str(args.get("location") or "").strip()
        ev_res = await calendar_service.create_unified_event(
            db,
            user,
            title=title,
            event_date=st_loc.date().isoformat(),
            start_time=st_loc.strftime("%H:%M"),
            end_time=en_loc.strftime("%H:%M"),
            location=loc,
            now_utc=now_utc,
        )
        ev = ev_res.get("event") or {}
        ev_id = int(ev.get("id") or 0) or None
        storage = str(ev_res.get("storage") or "local")
        target_table = "calendar_events" if storage == "google_oauth" else "schedule_events"
        payload = {
            "resolved_date": st_loc.date().isoformat(),
            "start_time": st_loc.strftime("%H:%M"),
            "end_time": en_loc.strftime("%H:%M"),
            "storage": storage,
            "google_synced": bool(ev_res.get("google_synced")),
            "google_event_id": str(ev_res.get("google_event_id") or ""),
            "location": loc,
        }
        await _record_ea_action(
            db,
            uid=uid,
            inbox_id=inbox_id,
            item_kind="calendar_event",
            target_table=target_table,
            target_id=ev_id,
            title=title,
            source_quote=title,
            payload=payload,
            status="active",
            actions_created=actions_created,
        )
        return {"ok": True, "event": ev, "google_synced": bool(ev_res.get("google_synced"))}

    if name == "draft_message":
        recipient = str(args.get("recipient_name") or "").strip() or "получатель"
        draft_text = str(args.get("draft_text") or "").strip()
        channel = str(args.get("channel") or "telegram").strip() or "telegram"
        if not draft_text:
            return {"ok": False, "error": "Пустой текст черновика."}
        matched_contact: Optional[dict[str, str]] = None
        try:
            mem = await repo.get_or_create_profile_memory(db, uid)
            r_low = recipient.casefold()
            for item in context_builder.list_user_contacts_and_facts(str(mem.get("portrait_text") or "")):
                if item.get("kind") == "contact" and (
                    r_low in item["key"].casefold() or item["key"].casefold() in r_low
                ):
                    matched_contact = item
                    break
        except Exception:
            matched_contact = None
        out: dict[str, Any] = {
            "ok": True,
            "sent": False,
            "recipient_name": recipient,
            "channel": channel,
            "draft_text": draft_text,
            "note": "Черновик готов, НЕ отправлен — отправь вручную.",
        }
        if matched_contact:
            out["saved_contact"] = matched_contact["value"]
            out["contact_key"] = matched_contact["key"]
        return out

    if name == "find_free_slots":
        d_str = _valid_iso_date(str(args.get("date") or "")) or today
        dur = _parse_bounded_int(args.get("duration_min"), 60, min_val=15, max_val=480)
        after_t = str(args.get("after_time") or args.get("after_hhmm") or "").strip()
        before_t = str(args.get("before_time") or args.get("before_hhmm") or "").strip()
        slots = await calendar_service.find_free_slots(
            db,
            user,
            d_str,
            duration_min=dur,
            after_hhmm=after_t,
            before_hhmm=before_t,
            limit=6,
        )
        return {"ok": True, "date": d_str, "duration_min": dur, "slots": slots, "count": len(slots)}

    if name == "compare_shopping_prices":
        if student:
            return {"ok": False, "error": "Недоступно в режиме ученика."}
        q_items = str(args.get("query") or "").strip()
        use_plan = bool(args.get("use_meal_plan")) or not q_items
        missing_names: list[str] = []
        if use_plan:
            try:
                end_plan = (datetime.date.fromisoformat(today) + datetime.timedelta(days=2)).isoformat()
                plan_rows = rows_to_dicts(await repo.list_meal_plans_range(db, uid, today, end_plan))
                if plan_rows:
                    missing = await kitchen_ai.compute_meal_plan_missing_shopping(
                        db, user, plan_rows, local_today=today
                    )
                    missing_names = [
                        f"{m.get('name') or m.get('item_name') or ''}".strip()
                        for m in missing[:12]
                        if (m.get("name") or m.get("item_name"))
                    ]
            except Exception:
                missing_names = []
        if not q_items and missing_names:
            q_items = ", ".join(missing_names)
        if not q_items:
            return {
                "ok": False,
                "error": "Укажи продукты для сравнения цен (план питания на ближайшие дни пуст).",
            }
        city = str(args.get("city") or "").strip()
        if not city:
            try:
                prof = await repo.get_or_create_agent_profile(db, uid)
                city = str((prof or {}).get("city") or "").strip()
            except Exception:
                city = ""
        if not city:
            city = "Москва"
        web_prompt = (
            f"Город: {city}. Сравни ориентировочные цены и сервисы доставки продуктов на список: {q_items}. "
            "Не выдумывай несуществующие заказы."
        )
        web_res = await llm_client_instance.search_web_json(
            'Ответь строго JSON: {"summary":"...","options":[{"store":"...","approx_total":"...","delivery_note":"...","url":"..."}],"sources":[{"title":"...","url":"..."}]}',
            web_prompt,
            max_tokens=600,
            timeout_sec=11.0,
        )
        if not web_res.ok or not isinstance(web_res.data, dict):
            return {"ok": False, "error": web_res.error or "web_search_unavailable"}
        return {
            "ok": True,
            "ordered": False,
            "city": city,
            "items_compared": q_items,
            "summary": str(web_res.data.get("summary") or "")[:700],
            "options": list(web_res.data.get("options") or [])[:5],
            "sources": list(web_res.data.get("sources") or [])[:5],
            "note": "Это только сравнение цен — заказ НЕ оформлен, оформляется вручную.",
        }

    if name == "remember_contact_or_fact":
        kind_val = str(args.get("kind") or "fact").strip().lower()
        key_val = str(args.get("key") or "").strip()
        val_val = str(args.get("value") or "").strip()
        return await context_builder.save_user_contact_or_fact(db, uid, kind_val, key_val, val_val)

    if name == "propose_update_preference":
        field = str(args.get("field") or "").strip().lower()
        reason = str(args.get("reason") or "").strip()
        ok, normalized_val, display_label, err = _validate_pref_proposal(
            field, args.get("value"), student=student, toggleable_slots=TOGGLEABLE_PULSE_SLOTS
        )
        if not ok:
            return {"ok": False, "error": err}
        payload = {
            "kind": "ea_update_pref",
            "field": field,
            "value": normalized_val,
            "reason": reason,
            "short_label": display_label[:24],
        }
        aid = await _record_ea_action(
            db,
            uid=uid,
            inbox_id=inbox_id,
            item_kind="ea_update_pref",
            target_table="users" if field in {"disabled_pulse_slots", "pause_days", "goal"} else "wellness_settings",
            target_id=uid,
            title=display_label,
            source_quote=display_label,
            payload=payload,
            status="awaiting_confirm",
            actions_created=actions_created,
        )
        return {
            "ok": True,
            "status": "awaiting_confirm",
            "action_id": aid,
            "field": field,
            "value": normalized_val,
            "label": display_label,
        }

    if name == "propose_reschedule_event":
        event_id = _parse_bounded_int(args.get("event_id"), 0)
        if event_id <= 0:
            return {"ok": False, "error": "Нужен корректный event_id."}
        ev, storage = await _find_owned_event(db, uid, event_id)
        if ev is None:
            return {"ok": False, "error": "Событие не найдено или не принадлежит пользователю."}
        new_st_utc = _parse_iso_to_utc(str(args.get("new_start_iso") or ""), tz)
        if new_st_utc is None:
            return {"ok": False, "error": "Некорректный new_start_iso."}
        raw_end = str(args.get("new_end_iso") or "").strip()
        new_en_utc = _parse_iso_to_utc(raw_end, tz) if raw_end else None
        ev_title = str(ev.get("title") or "Событие")
        new_when = _format_utc_in_tz(new_st_utc, tz)
        payload = {
            "kind": "ea_reschedule_event",
            "event_id": event_id,
            "storage": storage,
            "title": ev_title,
            "new_start_iso": new_st_utc.isoformat(),
            "new_end_iso": new_en_utc.isoformat() if new_en_utc else "",
            "new_when_display": new_when,
            "reason": str(args.get("reason") or "").strip(),
            "short_label": f"Перенос: {ev_title[:16]}",
        }
        aid = await _record_ea_action(
            db,
            uid=uid,
            inbox_id=inbox_id,
            item_kind="ea_reschedule_event",
            target_table="calendar_events" if storage != "local" else "schedule_events",
            target_id=event_id,
            title=f"Перенести «{ev_title}» на {new_when}",
            source_quote=ev_title,
            payload=payload,
            status="awaiting_confirm",
            actions_created=actions_created,
        )
        return {
            "ok": True,
            "status": "awaiting_confirm",
            "action_id": aid,
            "event_id": event_id,
            "title": ev_title,
            "new_when": new_when,
        }

    if name == "propose_delete_event":
        event_id = _parse_bounded_int(args.get("event_id"), 0)
        if event_id <= 0:
            return {"ok": False, "error": "Нужен корректный event_id."}
        ev, storage = await _find_owned_event(db, uid, event_id)
        if ev is None:
            return {"ok": False, "error": "Событие не найдено или не принадлежит пользователю."}
        ev_title = str(ev.get("title") or "Событие")
        payload = {
            "kind": "ea_delete_event",
            "event_id": event_id,
            "storage": storage,
            "google_event_id": str(ev.get("external_uid") or "") if storage == "google_oauth" else "",
            "external_uid": str(ev.get("external_uid") or ""),
            "event_date": str(ev.get("event_date") or ""),
            "start_time": str(ev.get("start_time") or ""),
            "title": ev_title,
            "reason": str(args.get("reason") or "").strip(),
            "short_label": f"Удалить: {ev_title[:16]}",
        }
        aid = await _record_ea_action(
            db,
            uid=uid,
            inbox_id=inbox_id,
            item_kind="ea_delete_event",
            target_table="calendar_events" if storage != "local" else "schedule_events",
            target_id=event_id,
            title=f"Удалить встречу «{ev_title}»",
            source_quote=ev_title,
            payload=payload,
            status="awaiting_confirm",
            actions_created=actions_created,
        )
        return {"ok": True, "status": "awaiting_confirm", "action_id": aid, "title": ev_title}

    if name == "propose_replan_week":
        summary = str(args.get("summary") or "").strip() or "Перераспределить задачи по неделе"
        raw_shifts = args.get("shifts") or []
        if not isinstance(raw_shifts, list) or not raw_shifts:
            return {"ok": False, "error": "Нужен непустой список shifts."}
        valid_shifts: list[dict[str, Any]] = []
        for s in raw_shifts[:15]:
            if not isinstance(s, dict):
                continue
            t_kind = str(s.get("task_kind") or "").strip()
            if t_kind not in {"day_plan_item", "regular_task"}:
                continue
            t_id = _parse_bounded_int(s.get("task_id"), 0)
            new_date = _valid_iso_date(str(s.get("new_date") or ""))
            if t_id <= 0 or not new_date:
                continue
            if t_kind == "day_plan_item":
                row_item = await repo.get_day_plan_item(db, uid, t_id)
                if not row_item:
                    continue
                t_title = str(row_item.get("title") or "")
            else:
                if student or not is_module_enabled(user, "home"):
                    continue
                cur = await db.execute(
                    "SELECT id, title FROM regular_tasks WHERE id = ? AND user_id = ? AND is_active = 1",
                    (t_id, uid),
                )
                r_item = await cur.fetchone()
                if not r_item:
                    continue
                t_title = str(r_item["title"] or "")
            valid_shifts.append(
                {"task_kind": t_kind, "task_id": t_id, "new_date": new_date, "title": t_title}
            )
        if not valid_shifts:
            return {"ok": False, "error": "Не нашлось ни одной твоей задачи для переноса."}
        payload = {
            "kind": "ea_replan_week",
            "summary": summary,
            "shifts": valid_shifts,
            "short_label": f"План ({len(valid_shifts)} дел)",
        }
        aid = await _record_ea_action(
            db,
            uid=uid,
            inbox_id=inbox_id,
            item_kind="ea_replan_week",
            target_table="day_plan_items",
            target_id=None,
            title=f"{summary} ({len(valid_shifts)} перен.)",
            source_quote=summary,
            payload=payload,
            status="awaiting_confirm",
            actions_created=actions_created,
        )
        return {
            "ok": True,
            "status": "awaiting_confirm",
            "action_id": aid,
            "shifts_count": len(valid_shifts),
            "shifts": valid_shifts,
        }

    return {"ok": False, "error": f"Неизвестный инструмент: {name}"}


async def execute_confirmed_ea_action(
    db,
    user: dict[str, Any],
    action_row: dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> tuple[bool, str]:
    """Исполнить подтверждённое EA-действие (строго по user_id владельца)."""
    now = now_utc or utc_now()
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    action_id = int(action_row["id"])
    inbox_id = int(action_row["inbox_message_id"])
    payload = _load_json_dict(action_row.get("payload_json"))
    kind = str(payload.get("kind") or action_row.get("item_kind") or "")

    if kind == "ea_reschedule_event":
        event_id = int(payload.get("event_id") or action_row.get("target_id") or 0)
        storage = str(payload.get("storage") or "") or None
        new_st_utc = _parse_iso_to_utc(str(payload.get("new_start_iso") or ""), tz)
        raw_end = str(payload.get("new_end_iso") or "").strip()
        new_en_utc = _parse_iso_to_utc(raw_end, tz) if raw_end else None
        if event_id <= 0 or new_st_utc is None:
            return False, "Недостаточно данных для переноса встречи."
        res = await calendar_service.reschedule_unified_event(
            db,
            user,
            event_id,
            new_start_utc=new_st_utc,
            new_end_utc=new_en_utc,
            storage=storage,
            now_utc=now,
        )
        if not res.get("ok"):
            return False, html.escape(str(res.get("error") or "Не удалось перенести встречу."))
        ev = res.get("event") or {}
        title = html.escape(str(ev.get("title") or payload.get("title") or "Событие"))
        when_disp = _format_utc_in_tz(new_st_utc, tz)
        g_note = (
            " (обновлено в Google Calendar)"
            if res.get("gcal_synced")
            else (
                f" (локально; Google: {html.escape(str(res['gcal_error']))})"
                if res.get("gcal_error")
                else ""
            )
        )
        payload["gcal_synced"] = bool(res.get("gcal_synced"))
        await _mark_action_executed(
            db,
            uid=uid,
            inbox_id=inbox_id,
            action_id=action_id,
            title=f"Перенесена «{ev.get('title') or payload.get('title') or 'Событие'}» → {when_disp}",
            payload=payload,
        )
        return True, f"📅 Перенесла <b>«{title}»</b> на <b>{when_disp}</b>{g_note}."

    if kind == "ea_delete_event":
        event_id = int(payload.get("event_id") or action_row.get("target_id") or 0)
        storage = str(payload.get("storage") or "local")
        ev, _found_st = await _find_owned_event(db, uid, event_id)
        if ev is None:
            return False, "Встреча не найдена или уже удалена."
        await calendar_service.delete_unified_event(
            db,
            user,
            storage=storage,
            event_id=event_id,
            google_event_id=str(payload.get("google_event_id") or ""),
            external_uid=str(payload.get("external_uid") or ""),
            event_date=str(payload.get("event_date") or ""),
            start_time=str(payload.get("start_time") or ""),
            now_utc=now,
        )
        title = html.escape(str(payload.get("title") or ev.get("title") or "Событие"))
        await _mark_action_executed(
            db,
            uid=uid,
            inbox_id=inbox_id,
            action_id=action_id,
            title=f"Удалена встреча «{payload.get('title') or ev.get('title') or 'Событие'}»",
            payload=payload,
        )
        return True, f"🗑 Удалила встречу <b>«{title}»</b>."

    if kind == "ea_replan_week":
        shifts = payload.get("shifts") or []
        moved = 0
        moved_lines: list[str] = []
        now_str = utc_now().isoformat()
        for s in shifts:
            if not isinstance(s, dict):
                continue
            t_kind = str(s.get("task_kind") or "")
            t_id = int(s.get("task_id") or 0)
            new_date = _valid_iso_date(str(s.get("new_date") or ""))
            if t_id <= 0 or not new_date:
                continue
            if t_kind == "day_plan_item":
                item = await repo.get_day_plan_item(db, uid, t_id)
                if not item:
                    continue
                target_plan = await repo.get_day_plan(db, uid, new_date)
                if target_plan:
                    target_plan_id = int(target_plan["id"])
                else:
                    await db.execute(
                        "INSERT OR IGNORE INTO day_plans (user_id, plan_date, created_at, updated_at) VALUES (?, ?, ?, ?)",
                        (uid, new_date, now_str, now_str),
                    )
                    pr = await (
                        await db.execute(
                            "SELECT id FROM day_plans WHERE user_id = ? AND plan_date = ?",
                            (uid, new_date),
                        )
                    ).fetchone()
                    target_plan_id = int(pr["id"])
                cur = await db.execute(
                    "UPDATE day_plan_items SET plan_id = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                    (target_plan_id, now_str, t_id, uid),
                )
                if cur.rowcount:
                    moved += 1
                    moved_lines.append(
                        f"• {html.escape(str(item.get('title') or ''))} → {format_date_display(new_date)}"
                    )
            elif t_kind == "regular_task":
                cur = await db.execute(
                    "UPDATE regular_tasks SET next_due_date = ?, updated_at = ? WHERE id = ? AND user_id = ? AND is_active = 1",
                    (new_date, now_str, t_id, uid),
                )
                if cur.rowcount:
                    moved += 1
                    moved_lines.append(
                        f"• {html.escape(str(s.get('title') or 'Регулярка'))} → {format_date_display(new_date)}"
                    )
        await db.commit()
        payload["moved"] = moved
        await _mark_action_executed(
            db,
            uid=uid,
            inbox_id=inbox_id,
            action_id=action_id,
            title=f"Неделя перекроена ({moved} перен.)",
            payload=payload,
        )
        if moved == 0:
            return True, "Переносить было нечего — выбранные задачи не найдены или уже закрыты."
        return True, f"🗓 Перенесла дел: <b>{moved}</b>\n" + "\n".join(moved_lines[:10])

    if kind == "ea_update_pref":
        if int(action_row.get("user_id") or 0) != uid:
            return False, "Нет доступа к этому действию."
        field = str(payload.get("field") or "").strip().lower()
        val = payload.get("value")
        student = is_student_mode(user)
        today = local_date_str(now, tz)

        if field == "tone":
            if val not in {"soft", "neutral", "pushy"}:
                return False, "Некорректное значение тона."
            await repo.upsert_wellness(db, uid, tone=val)
            reply_msg = f"⚙️ Тон общения изменён на <b>{html.escape(tone_label(val))}</b>."
        elif field == "meal_profile":
            if student:
                return False, "Недоступно в режиме ученика."
            if val not in _MEAL_PROFILE_LABELS:
                return False, "Некорректный профиль питания."
            await repo.upsert_wellness(db, uid, meal_profile=val)
            reply_msg = f"🍽 Профиль питания изменён на <b>{_MEAL_PROFILE_LABELS[val]}</b>."
        elif field == "disabled_pulse_slots":
            if not isinstance(val, list):
                return False, "Некорректный список слотов."
            cleaned = sorted({str(s).strip().lower() for s in val if str(s).strip().lower() in TOGGLEABLE_PULSE_SLOTS})
            if student and any(s in _EA_FOOD_SLOTS for s in cleaned):
                return False, "Пищевые слоты недоступны в режиме ученика."
            await repo.update_user_disabled_pulse_slots(db, uid, cleaned)
            reply_msg = (
                f"🔕 Отключены слоты Пульса: <b>{html.escape(', '.join(cleaned))}</b>."
                if cleaned
                else "🔔 Все слоты Пульса снова включены."
            )
        elif field == "pause_days":
            try:
                days_n = int(val)
            except (TypeError, ValueError):
                return False, "Некорректный срок паузы."
            if days_n < 0 or days_n > 14:
                return False, "Срок паузы должен быть 0..14 дней."
            if days_n == 0:
                await repo.clear_user_pause(db, uid)
                reply_msg = "☀️ Пауза снята — я снова на связи в обычном ритме."
            else:
                until = (datetime.date.fromisoformat(today) + datetime.timedelta(days=days_n)).isoformat()
                await repo.set_user_pause(db, uid, until)
                reply_msg = f"🧘 Пауза поставлена на <b>{days_n} дн.</b> (до {format_date_display(until)})."
        elif field == "goal":
            g_str = re.sub(r"\s+", " ", str(val or "").strip())[:200]
            if not g_str:
                return False, "Пустая цель."
            await repo.update_user_goals(db, uid, g_str)
            reply_msg = f"🎯 Цель обновлена: <b>{html.escape(g_str)}</b>."
        else:
            return False, "Неизвестная настройка."

        await _mark_action_executed(
            db,
            uid=uid,
            inbox_id=inbox_id,
            action_id=action_id,
            title=str(action_row.get("title") or field),
            payload=payload,
        )
        return True, reply_msg

    return False, "Неизвестное EA-действие."


async def reject_ea_action(db, user: dict[str, Any], action_row: dict[str, Any]) -> bool:
    """Отменить ожидающее подтверждения EA-действие (проверка владельца)."""
    uid = int(user["id"])
    action_id = int(action_row["id"])
    if int(action_row.get("user_id") or 0) != uid:
        return False
    await repo.update_inbox_action(db, uid, action_id, status="undone")
    await _sync_parent_inbox_status_safe(db, uid, int(action_row["inbox_message_id"]))
    return True


async def _sync_parent_inbox_status_safe(db, user_id: int, inbox_id: int) -> None:
    actions = await repo.list_inbox_actions(db, user_id, inbox_id, include_undone=False)
    if not actions:
        await repo.update_inbox_message(db, inbox_id, status="undone")
    elif any(a.get("status") == "clarifying" for a in actions):
        await repo.update_inbox_message(db, inbox_id, status="needs_clarification")
    else:
        await repo.update_inbox_message(db, inbox_id, status="processed")


async def run_ea_agent(
    db,
    user: dict[str, Any],
    raw_text: str,
    *,
    inbox_id: int,
    dialog_history: Optional[list[dict[str, Any]]] = None,
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> tuple[str, list[dict[str, Any]], str]:
    """Запустить ограниченный multi-step цикл инструментов EA.

    Возвращает (reply_text, actions_list, error).
    """
    client = llm_client_instance or default_llm_client
    if not client.is_configured():
        return "", [], "llm_not_configured"

    now = now_utc or utc_now()
    tz = str(user.get("timezone") or "UTC")
    local_dt = (
        now.astimezone(tzinfo_from_string(tz))
        if now.tzinfo
        else now.replace(tzinfo=datetime.timezone.utc).astimezone(tzinfo_from_string(tz))
    )
    student = is_student_mode(user)

    snapshot = await context_builder.build_user_day_snapshot(db, user, now_utc=now)
    ctx_block = context_builder.format_context_for_llm(snapshot)

    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                f"{_EA_SYSTEM_PROMPT}\n\n"
                f"Сейчас у пользователя: {local_dt.strftime('%Y-%m-%d %H:%M (%A)')} ({tz}).\n"
                f"{ctx_block[:1800]}"
            ),
        }
    ]
    if dialog_history:
        for turn in dialog_history[-6:]:
            role = str(turn.get("role") or "")
            if role not in {"user", "assistant"}:
                continue
            txt = str(turn.get("text") or "").strip()
            if txt:
                messages.append({"role": role, "content": txt[:350]})
    messages.append({"role": "user", "content": raw_text})

    tools = _build_tool_schemas(student=student)
    actions_created: list[dict[str, Any]] = []
    tg_uid = user.get("telegram_id")

    async def _loop() -> tuple[str, list[dict[str, Any]], str]:
        final_text = ""
        for step in range(MAX_STEPS):
            # На последнем шаге просим итоговый текстовый ответ
            choice = "none" if step == MAX_STEPS - 1 else "auto"
            res = await client.complete_with_tools(
                messages,
                tools,
                tool_choice=choice,
                temperature=0.25,
                max_tokens=850,
                timeout_sec=12.0,
                user_id=int(tg_uid) if tg_uid else None,
            )
            if res.error and not res.tool_calls and not res.text.strip():
                return "", actions_created, res.error

            if not res.tool_calls:
                final_text = res.text.strip()
                break

            messages.append(_assistant_tool_message(res.raw_message, res.tool_calls, res.text))
            for tc in res.tool_calls[:6]:
                try:
                    tool_out = await _execute_tool(
                        db,
                        user,
                        tc,
                        inbox_id=inbox_id,
                        now_utc=now,
                        llm_client_instance=client,
                        actions_created=actions_created,
                    )
                except Exception as exc:  # noqa: BLE001
                    tool_out = {"ok": False, "error": f"{exc.__class__.__name__}: {exc}"}
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": json.dumps(tool_out, ensure_ascii=False)[:2400],
                    }
                )
        if not final_text and actions_created:
            final_text = "Подготовила всё по твоему запросу — проверь ниже и подтверди, если подходит."
        return final_text, actions_created, "" if final_text else "ea_empty_reply"

    try:
        return await asyncio.wait_for(_loop(), timeout=TOTAL_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        return "", actions_created, "ea_timeout"
    except Exception as exc:  # noqa: BLE001
        return "", actions_created, f"{exc.__class__.__name__}: {exc}"
