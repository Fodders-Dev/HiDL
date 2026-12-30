"""Обработка действий по чек-инам Пульса, отбоя, гигиены, переносов и ночного детектора."""

from __future__ import annotations

import datetime
import json
import re
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from services.pulse_cards import (
    _already_resolved_result,
    _card_ref,
    _transition_snapshot,
)
from services.pulse_copy import (
    IGNORE_PENALTY,
    SKIP_PENALTY,
    SLOT_DEFAULT_REWARDS,
    SLOT_TITLES,
    _effective_tone,
    _load_meta,
)
from services.pulse_slots import _hhmm_to_min, _naive_utc, _parse_iso_utc
from utils.profile import get_disabled_pulse_slots, is_karma_enabled, is_student_mode
from utils.time import format_time_local, local_date_str, tzinfo_from_string

if TYPE_CHECKING:
    from aiogram import Bot


def _hub():
    import services.pulse_service as _mod

    return _mod


async def _maybe_schedule_breakfast_after_wake(
    db,
    user: Dict[str, Any],
    now: datetime.datetime,
) -> Optional[str]:
    """Мягко запланировать чек-ин завтрака через 25 мин после подъёма (без штрафа при пропуске)."""
    if is_student_mode(user):
        return None
    hub = _hub()
    uid = int(user["id"])
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)

    if await hub.repo.get_pulse_checkin(db, uid, local_date, "breakfast"):
        return None
    meals_today = await hub.repo.list_meal_logs(db, uid, local_date)
    if any(str(m.get("meal_slot") or "") == "breakfast" for m in meals_today):
        return None

    wellness_row = await hub.repo.get_wellness(db, uid)
    wellness = dict(wellness_row) if wellness_row else None
    slots = hub.compute_daily_slots(user, wellness, local_date)
    lunch_slot = next((s for s in slots if s["slot_key"] == "lunch"), None)

    bf_utc = now + datetime.timedelta(minutes=25)
    if lunch_slot and bf_utc > lunch_slot["scheduled_at_utc"] - datetime.timedelta(minutes=30):
        return None

    await hub.repo.upsert_pulse_checkin(
        db,
        uid,
        local_date,
        "breakfast",
        "food",
        bf_utc.isoformat(),
        bf_utc.isoformat(),
        status="pending",
        meta_json=json.dumps({"after_wake": True, "gentle": True}, ensure_ascii=False),
    )
    return format_time_local(bf_utc, tz)


async def set_pulse_slot_enabled(
    db,
    user: Dict[str, Any],
    slot_key: str,
    enabled: bool,
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Включить или отключить конкретный слот Пульса и синхронизировать расписание на сегодня."""
    key = str(slot_key or "").strip().lower()
    if key not in SLOT_TITLES:
        return {"ok": False, "error": "Неизвестный слот пульса."}
    hub = _hub()
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    now = _naive_utc(now_utc)
    local_date = local_date_str(now, tz)

    disabled = set(get_disabled_pulse_slots(user))
    if enabled:
        disabled.discard(key)
    else:
        disabled.add(key)

    cleaned = await hub.repo.update_user_disabled_pulse_slots(db, uid, sorted(disabled))
    if not enabled:
        existing = await hub.repo.get_pulse_checkin(db, uid, local_date, key)
        if existing and str(existing.get("status") or "") in {"pending", "snoozed"}:
            await hub.repo.transition_pulse_checkin(
                db,
                int(existing["id"]),
                user_id=uid,
                allowed_statuses=("pending", "snoozed"),
                status="skipped",
                resolved_at_utc=now.isoformat(),
                card_chat_id=None,
                card_message_id=None,
            )
    try:
        await hub.repo.delete_planned_agent_blocks(db, uid, local_date)
    except Exception:
        pass
    return {
        "ok": True,
        "slot_key": key,
        "title": SLOT_TITLES.get(key, key),
        "enabled": enabled,
        "disabled_slots": cleaned,
    }


async def _resolve_ignore_refund_delta(
    db,
    user: Dict[str, Any],
    checkin: Dict[str, Any],
    title: str,
) -> int:
    """Вычислить размер возврата штрафа по фактическому событию checkin_ignored в карме."""
    if not is_karma_enabled(user):
        return 0
    hub = _hub()
    uid = int(user["id"])
    chk_date = str(checkin.get("local_date") or "").strip()
    domain = str(checkin.get("domain") or "").strip()
    slot_key = str(checkin.get("slot_key") or "").strip()
    slot_title = SLOT_TITLES.get(slot_key, title)
    events = await hub.repo.list_karma_events(db, uid, limit=30)
    ignored_events = [
        ev for ev in events
        if str(ev.get("event_type") or "") == "checkin_ignored"
    ]
    title_stem = str(slot_title or title or "").strip().lower()[:4]
    for ev in ignored_events:
        if chk_date and str(ev.get("local_date") or "") != chk_date:
            continue
        reason_l = str(ev.get("reason") or "").lower()
        if (title_stem and title_stem in reason_l) or (domain and str(ev.get("domain") or "") == domain):
            return abs(int(ev.get("delta") or 0))
    for ev in ignored_events:
        if chk_date and str(ev.get("local_date") or "") == chk_date:
            return abs(int(ev.get("delta") or 0))
    if ignored_events:
        return abs(int(ignored_events[0].get("delta") or 0))
    return abs(IGNORE_PENALTY)


async def complete_checkin(
    db,
    user: Dict[str, Any],
    checkin_id: int,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Отметить слот Пульса выполненным и начислить карму."""
    hub = _hub()
    now = _naive_utc(now_utc)
    checkin = await hub.repo.get_pulse_checkin_by_id(db, checkin_id)
    if not checkin or int(checkin["user_id"]) != int(user["id"]):
        return {"ok": False, "error": "Чек-ин не найден."}

    slot_key = str(checkin.get("slot_key") or "")
    if slot_key == "bedtime":
        return await hub.confirm_bedtime(db, user, checkin_id=checkin_id, now_utc=now)

    domain = str(checkin.get("domain") or "tasks")
    meta = _load_meta(checkin)
    delta = SLOT_DEFAULT_REWARDS.get(slot_key, 4)
    title = meta.get("title") or SLOT_TITLES.get(slot_key, slot_key)

    changed, updated = await hub.repo.transition_pulse_checkin(
        db,
        checkin_id,
        user_id=int(user["id"]),
        allowed_statuses=("pending", "snoozed"),
        status="done",
        resolved_at_utc=now.isoformat(),
    )
    if not changed:
        current_chk = updated or checkin
        cur_status = str(current_chk.get("status") or "")
        # Окно прощения: 180 мин для подъёма, 60 мин для остальных слотов.
        if cur_status == "ignored":
            resolved_at = _parse_iso_utc(current_chk.get("resolved_at_utc"))
            current_meta = _load_meta(current_chk)
            grace_window_sec = 180 * 60 if slot_key == "wake" else 3600
            within_grace = (
                resolved_at is not None
                and 0 <= (now - resolved_at).total_seconds() <= grace_window_sec
                and not current_meta.get("grace_refunded")
            )
            if within_grace:
                current_meta["grace_refunded"] = True
                current_meta["grace_refunded_at_utc"] = now.isoformat()
                grace_changed, grace_updated = await hub.repo.transition_pulse_checkin(
                    db,
                    checkin_id,
                    user_id=int(user["id"]),
                    allowed_statuses=("ignored",),
                    status="done",
                    resolved_at_utc=now.isoformat(),
                    meta_json=json.dumps(current_meta, ensure_ascii=False),
                )
                if grace_changed:
                    winning_grace = grace_updated or current_chk
                    bf_grace: Optional[str] = None
                    if slot_key == "wake":
                        await hub.repo.clear_user_sleep_confirmed(db, int(user["id"]))
                        tz = user.get("timezone") or "UTC"
                        local_d = local_date_str(now, tz)
                        await hub.repo.update_sleep_ping(db, int(user["id"]), "morning", local_d)
                        await hub.repo.sync_overdue_day_plan_items(db, int(user["id"]), local_d)
                        bf_grace = await hub._maybe_schedule_breakfast_after_wake(db, user, now)
                    refund_delta = await _resolve_ignore_refund_delta(db, user, winning_grace, str(title))
                    karma_res = await hub.karma_service.record_karma_event(
                        db,
                        user,
                        domain=domain,
                        event_type="checkin_grace_refund",
                        delta=refund_delta,
                        reason=f"Возврат штрафа: чек-ин «{title}» закрыт вовремя",
                        now_utc=now,
                        local_date_override=str(winning_grace.get("local_date") or "") or None,
                    )
                    out_grace: Dict[str, Any] = {
                        "ok": True,
                        "already_done": False,
                        "already_resolved": False,
                        "grace_refunded": True,
                        "status": "done",
                        "checkin": winning_grace,
                        "karma": karma_res,
                        "previous_card": _card_ref(current_chk),
                        "is_wake": slot_key == "wake",
                    }
                    if bf_grace:
                        out_grace["breakfast_scheduled_hhmm"] = bf_grace
                    return out_grace

        if slot_key == "wake" and cur_status in {"missed", "ignored"}:
            tz = user.get("timezone") or "UTC"
            local_d = local_date_str(now, tz)
            local_hhmm = format_time_local(now, tz)
            await hub.repo.clear_user_sleep_confirmed(db, int(user["id"]))
            await hub.repo.update_sleep_ping(db, int(user["id"]), "morning", local_d)
            await hub.repo.sync_overdue_day_plan_items(db, int(user["id"]), local_d)
            wake_items = [
                str(d.get("title") or "")
                for i in await hub.repo.list_day_plan_items(db, int(user["id"]), local_d)
                for d in (dict(i),)
                if not d.get("done") and d.get("title")
            ][:4]
            current_meta = _load_meta(current_chk)
            current_meta["late_wake_at_local"] = local_hhmm
            current_meta["late_wake_at_utc"] = now.isoformat()
            had_early = await hub.calendar_service.has_past_event_on_date(db, user, local_d, now)
            if had_early:
                current_meta["had_early_calendar_event"] = True
            await hub.repo.update_pulse_checkin(
                db,
                checkin_id,
                meta_json=json.dumps(current_meta, ensure_ascii=False),
            )
            current_chk = await hub.repo.get_pulse_checkin_by_id(db, checkin_id) or current_chk
            bf_hhmm = await hub._maybe_schedule_breakfast_after_wake(db, user, now)
            res = await _already_resolved_result(db, user, current_chk, is_wake=True)
            res["late_wake_recorded"] = True
            if had_early:
                res["had_early_calendar_event"] = True
            res["local_time"] = local_hhmm
            if wake_items:
                res["pending_tasks"] = wake_items
            if bf_hhmm:
                res["breakfast_scheduled_hhmm"] = bf_hhmm
            return res
        return await _already_resolved_result(db, user, current_chk, is_wake=slot_key == "wake")
    winning = updated or checkin
    bf_hhmm: Optional[str] = None
    wake_items: List[str] = []
    if slot_key == "wake":
        await hub.repo.clear_user_sleep_confirmed(db, int(user["id"]))
        tz = user.get("timezone") or "UTC"
        local_d = local_date_str(now, tz)
        await hub.repo.update_sleep_ping(db, int(user["id"]), "morning", local_d)
        await hub.repo.sync_overdue_day_plan_items(db, int(user["id"]), local_d)
        wake_items = [
            str(d.get("title") or "")
            for i in await hub.repo.list_day_plan_items(db, int(user["id"]), local_d)
            for d in (dict(i),)
            if not d.get("done") and d.get("title")
        ][:4]
        bf_hhmm = await hub._maybe_schedule_breakfast_after_wake(db, user, now)

    karma_state_now = await hub.repo.get_or_create_karma_state(db, int(user["id"]))
    score_now = int(karma_state_now.get("score") if karma_state_now.get("score") is not None else 70)
    eff_delta = delta + 3 if score_now < 35 else delta
    karma_res = await hub.karma_service.record_karma_event(
        db,
        user,
        domain=domain,
        event_type="checkin_done",
        delta=eff_delta,
        reason=f"Закрыт чек-ин «{title}»",
        now_utc=now,
        local_date_override=str(winning.get("local_date") or "") or None,
    )
    out: Dict[str, Any] = {
        "ok": True,
        "already_done": False,
        "checkin": winning,
        "karma": karma_res,
        "is_wake": slot_key == "wake",
        "previous_card": _card_ref(winning),
    }
    if wake_items:
        out["pending_tasks"] = wake_items
    if bf_hhmm:
        out["breakfast_scheduled_hhmm"] = bf_hhmm
    return out


async def close_open_food_pulse_slot(
    db,
    user: Dict[str, Any],
    meal_slot: str = "",
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> Optional[Dict[str, Any]]:
    """Закрыть открытый пищевой слот Пульса (breakfast/lunch/dinner), если пользователь записал еду."""
    hub = _hub()
    now = _naive_utc(now_utc)
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    user_id = int(user["id"])

    slot = str(meal_slot or "").strip().lower()
    if slot in {"breakfast", "lunch", "dinner"}:
        chk = await hub.repo.get_pulse_checkin(db, user_id, local_date, slot)
        if not chk or chk.get("status") not in {"pending", "snoozed"}:
            return None
        return await hub.complete_checkin(db, user, int(chk["id"]), now_utc=now)

    # Автоопределение открытого пищевого слота по текущему времени или активным чек-инам
    local_hhmm = format_time_local(now, tz)
    local_min = _hhmm_to_min(local_hhmm)
    preferred = (
        ["breakfast", "lunch", "dinner"]
        if local_min < 11 * 60
        else (["lunch", "breakfast", "dinner"] if local_min < 16 * 60 else ["dinner", "lunch", "breakfast"])
    )
    for cand in preferred:
        chk = await hub.repo.get_pulse_checkin(db, user_id, local_date, cand)
        if chk and chk.get("status") in {"pending", "snoozed"}:
            return await hub.complete_checkin(db, user, int(chk["id"]), now_utc=now)
    return None


async def confirm_bedtime(
    db,
    user: Dict[str, Any],
    checkin_id: Optional[int] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Подтвердить отбой («убрал мобилу, ложусь») и включить ночной контроль."""
    hub = _hub()
    now = _naive_utc(now_utc)
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    user_id = int(user["id"])

    target_date = local_date
    if checkin_id is None:
        local_hhmm = format_time_local(now, tz)
        eff_wake, _, _ = hub.get_effective_schedule(user, local_date)
        if _hhmm_to_min(local_hhmm) < min(360, _hhmm_to_min(eff_wake)):
            prev_d = (datetime.date.fromisoformat(local_date) - datetime.timedelta(days=1)).isoformat()
            prev_chk = await hub.repo.get_pulse_checkin(db, user_id, prev_d, "bedtime")
            if prev_chk is not None or _hhmm_to_min(local_hhmm) < 360:
                target_date = prev_d

    checkin = (
        await hub.repo.get_pulse_checkin_by_id(db, checkin_id)
        if checkin_id is not None
        else await hub.repo.get_pulse_checkin(db, user_id, target_date, "bedtime")
    )
    if checkin_id is not None and checkin is None:
        return {"ok": False, "error": "Чек-ин не найден."}
    if checkin is None:
        checkin = await hub.repo.upsert_pulse_checkin(
            db,
            user_id,
            target_date,
            "bedtime",
            "sleep",
            now.isoformat(),
            now.isoformat(),
            status="pending",
            meta_json=json.dumps({"manual": True}, ensure_ascii=False),
        )

    if int(checkin.get("user_id") or 0) != user_id:
        return {"ok": False, "error": "Чек-ин не найден."}

    changed, updated = await hub.repo.transition_pulse_checkin(
        db,
        int(checkin["id"]),
        user_id=user_id,
        allowed_statuses=("pending", "snoozed"),
        status="done",
        resolved_at_utc=now.isoformat(),
    )
    if not changed:
        return await _already_resolved_result(db, user, updated or checkin, is_wake=False)
    winning = updated or checkin
    await hub.repo.update_user_sleep_confirmed(db, user_id, local_date, now.isoformat())
    await hub.repo.update_sleep_ping(db, user_id, "evening", local_date)

    karma_state_now = await hub.repo.get_or_create_karma_state(db, user_id)
    score_now = int(karma_state_now.get("score") if karma_state_now.get("score") is not None else 70)
    eff_bedtime_delta = 8 if score_now < 35 else 5
    karma_res = await hub.karma_service.record_karma_event(
        db,
        user,
        domain="sleep",
        event_type="bedtime_confirmed",
        delta=eff_bedtime_delta,
        reason="Вовремя убрал телефон и лёг спать",
        now_utc=now,
        local_date_override=str(winning.get("local_date") or target_date or local_date),
    )

    return {
        "ok": True,
        "already_done": False,
        "checkin": winning,
        "karma": karma_res,
        "previous_card": _card_ref(winning),
    }


async def record_hygiene_tick(
    db,
    user: Dict[str, Any],
    checkin_id: int,
    kind: str,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Идемпотентная отметка воды/зубов внутри чек-ина."""
    hub = _hub()
    now = _naive_utc(now_utc)
    checkin = await hub.repo.get_pulse_checkin_by_id(db, checkin_id)
    if not checkin or int(checkin["user_id"]) != int(user["id"]):
        return {"ok": False, "error": "Чек-ин не найден."}

    key_map = {
        "water": ("water_done", "Выпил утренний стакан воды"),
        "teeth": ("teeth_done", "Почистил зубы"),
    }
    if kind not in key_map:
        return {"ok": False, "error": "Неизвестная отметка гигиены."}

    flag_key, reason = key_map[kind]
    meta = _load_meta(checkin)
    if meta.get(flag_key):
        state = await hub.repo.get_or_create_karma_state(db, int(user["id"]))
        return {
            "ok": True,
            "already_marked": True,
            "meta": meta,
            "score_after": int(state.get("score") or 70),
            "delta": 0,
        }

    meta[flag_key] = True
    await hub.repo.update_pulse_checkin(
        db,
        checkin_id,
        meta_json=json.dumps(meta, ensure_ascii=False),
    )
    karma_res = await hub.karma_service.record_karma_event(
        db,
        user,
        domain="hygiene",
        event_type=f"hygiene_{kind}",
        delta=2,
        reason=reason,
        now_utc=now,
    )
    return {
        "ok": True,
        "already_marked": False,
        "meta": meta,
        "score_after": karma_res["score_after"],
        "delta": karma_res["delta"],
        "reason": reason,
    }


async def snooze_checkin(
    db,
    user: Dict[str, Any],
    checkin_id: int,
    minutes: int,
    now_utc: Optional[datetime.datetime] = None,
    *,
    card_chat_id: Optional[int] = None,
    card_message_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Честный перенос чек-ина на N минут (1-й бесплатно, 2-й+ со штрафом -3)."""
    hub = _hub()
    now = _naive_utc(now_utc)
    checkin = await hub.repo.get_pulse_checkin_by_id(db, checkin_id)
    if not checkin or int(checkin["user_id"]) != int(user["id"]):
        return {"ok": False, "error": "Чек-ин не найден."}

    card_ref = _card_ref(checkin)
    callback_has_card = card_chat_id is not None and card_message_id is not None
    if callback_has_card and checkin.get("status") == "snoozed":
        return await _already_resolved_result(db, user, checkin)
    if callback_has_card and card_ref[1] is not None and card_ref != (card_chat_id, card_message_id):
        return await _already_resolved_result(db, user, checkin)

    mins = max(1, min(180, int(minutes)))
    new_snooze_count = int(checkin.get("snooze_count") or 0) + 1
    next_ping = now + datetime.timedelta(minutes=mins)
    tz = user.get("timezone") or "UTC"
    next_local_hhmm = format_time_local(next_ping, tz)
    domain = str(checkin.get("domain") or "tasks")
    meta = _load_meta(checkin)
    title = meta.get("title") or SLOT_TITLES.get(str(checkin.get("slot_key") or ""), "Чек-ин")

    expected = _transition_snapshot(checkin)
    fields = {}
    if callback_has_card:
        fields.update(card_chat_id=card_chat_id, card_message_id=card_message_id)
    changed, updated = await hub.repo.transition_pulse_checkin(
        db,
        checkin_id,
        user_id=int(user["id"]),
        allowed_statuses=("pending", "snoozed"),
        expected_fields=expected,
        status="snoozed",
        snooze_count=new_snooze_count,
        next_ping_at_utc=next_ping.isoformat(),
        resolved_at_utc=None,
        **fields,
    )
    if not changed:
        return await _already_resolved_result(db, user, updated or checkin)
    winning = updated or checkin

    if new_snooze_count >= 2:
        karma_res = await hub.karma_service.record_karma_event(
            db,
            user,
            domain=domain,
            event_type="checkin_snooze_repeat",
            delta=-3,
            reason=f"Повторный перенос «{title}» (+{mins} мин)",
            now_utc=now,
        )
    else:
        state = await hub.repo.get_or_create_karma_state(db, int(user["id"]))
        karma_res = {
            "score_after": int(state.get("score") or 70),
            "delta": 0,
            "frozen": False,
        }

    return {
        "ok": True,
        "checkin": winning,
        "minutes": mins,
        "next_local_hhmm": next_local_hhmm,
        "next_ping_at_utc": next_ping.isoformat(),
        "snooze_count": new_snooze_count,
        "karma": karma_res,
        "previous_card": _card_ref(winning),
        "is_wake": str(winning.get("slot_key") or "") == "wake",
    }


async def skip_checkin(
    db,
    user: Dict[str, Any],
    checkin_id: int,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Честный пропуск чек-ина (-2 кармы, 0 долга, мягче чем игнор)."""
    hub = _hub()
    now = _naive_utc(now_utc)
    checkin = await hub.repo.get_pulse_checkin_by_id(db, checkin_id)
    if not checkin or int(checkin["user_id"]) != int(user["id"]):
        return {"ok": False, "error": "Чек-ин не найден."}

    domain = str(checkin.get("domain") or "tasks")
    meta = _load_meta(checkin)
    title = meta.get("title") or SLOT_TITLES.get(str(checkin.get("slot_key") or ""), "Чек-ин")

    changed, updated = await hub.repo.transition_pulse_checkin(
        db,
        checkin_id,
        user_id=int(user["id"]),
        allowed_statuses=("pending", "snoozed"),
        status="skipped",
        resolved_at_utc=now.isoformat(),
    )
    if not changed:
        return await _already_resolved_result(db, user, updated or checkin)
    winning = updated or checkin
    if str(winning.get("slot_key") or "") == "breakfast" and meta.get("gentle"):
        state = await hub.repo.get_or_create_karma_state(db, int(user["id"]))
        score_now = int(state.get("score") if state.get("score") is not None else 70)
        karma_res = {
            "delta": 0,
            "score_after": score_now,
            "mode": hub.karma_service.get_karma_mode(score_now, user),
            "frozen": False,
        }
    else:
        karma_res = await hub.karma_service.record_karma_event(
            db,
            user,
            domain=domain,
            event_type="checkin_skip",
            delta=SKIP_PENALTY,
            reason=f"Пропущен чек-ин «{title}»",
            now_utc=now,
        )
    return {
        "ok": True,
        "checkin": winning,
        "karma": karma_res,
        "previous_card": _card_ref(winning),
        "is_wake": str(winning.get("slot_key") or "") == "wake",
    }


async def schedule_adhoc_snooze(
    db,
    user: Dict[str, Any],
    slot_key: str,
    domain: str,
    minutes: int,
    title: str,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Создать или сдвинуть реальный отложенный пинг в pulse_checkins (для legacy-кнопок)."""
    hub = _hub()
    now = _naive_utc(now_utc)
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    user_id = int(user["id"])
    mins = max(1, min(180, int(minutes)))
    next_ping = now + datetime.timedelta(minutes=mins)

    existing = await hub.repo.get_pulse_checkin(db, user_id, local_date, slot_key)
    meta = {"title": title}
    if existing:
        if existing.get("status") == "done":
            await hub.repo.update_pulse_checkin(
                db,
                int(existing["id"]),
                status="snoozed",
                snooze_count=int(existing.get("snooze_count") or 0) + 1,
                next_ping_at_utc=next_ping.isoformat(),
                resolved_at_utc=None,
                meta_json=json.dumps(meta, ensure_ascii=False),
            )
            return {
                "ok": True,
                "checkin_id": int(existing["id"]),
                "next_local_hhmm": format_time_local(next_ping, tz),
                "minutes": mins,
            }
        res = await hub.snooze_checkin(db, user, int(existing["id"]), mins, now_utc=now)
        return {
            "ok": res["ok"],
            "checkin_id": int(existing["id"]),
            "next_local_hhmm": res.get("next_local_hhmm") or format_time_local(next_ping, tz),
            "minutes": mins,
            "already_resolved": res.get("already_resolved", False),
        }

    created = await hub.repo.upsert_pulse_checkin(
        db,
        user_id,
        local_date,
        slot_key,
        domain,
        now.isoformat(),
        next_ping.isoformat(),
        status="snoozed",
        meta_json=json.dumps(meta, ensure_ascii=False),
    )
    await hub.repo.update_pulse_checkin(
        db,
        int(created["id"]),
        status="snoozed",
        snooze_count=1,
        next_ping_at_utc=next_ping.isoformat(),
    )
    return {
        "ok": True,
        "checkin_id": int(created["id"]),
        "next_local_hhmm": format_time_local(next_ping, tz),
        "minutes": mins,
    }


_EARLY_WAKE_RE = re.compile(
    r"(?iu)^(?:(?:я|вот|только|сейчас|уже)\s+)*(?:встал[аи]?|проснул(?:ся|ась)|доброе\s+утро)\b"
)


async def check_night_violation(
    db,
    user: Dict[str, Any],
    now_utc: Optional[datetime.datetime] = None,
    *,
    text: str = "",
) -> Optional[str]:
    """Поймать пользователя за ночным онлайном после подтверждённого отбоя."""
    if is_student_mode(user):
        return None
    if not user.get("pulse_enabled", 1):
        return None
    if text and _EARLY_WAKE_RE.search(text.strip()):
        return None
    confirmed_at = _parse_iso_utc(user.get("sleep_confirmed_at"))
    if confirmed_at is None:
        return None

    hub = _hub()
    now = _naive_utc(now_utc)
    elapsed = now - confirmed_at
    if elapsed < datetime.timedelta(minutes=5) or elapsed > datetime.timedelta(hours=10):
        return None

    next_wake = hub._next_wake_utc_after(user, confirmed_at)
    if now >= (next_wake - datetime.timedelta(minutes=30)):
        return None

    tz = user.get("timezone") or "UTC"
    tzinfo = tzinfo_from_string(tz)
    confirmed_local = confirmed_at.replace(tzinfo=datetime.timezone.utc).astimezone(tzinfo)
    now_local = now.replace(tzinfo=datetime.timezone.utc).astimezone(tzinfo)
    confirmed_date_str = confirmed_local.date().isoformat()
    conf_wake_hhmm, conf_sleep_hhmm, _ = hub.get_effective_schedule(user, confirmed_date_str)
    conf_wake_min = _hhmm_to_min(conf_wake_hhmm)
    conf_sleep_min = _hhmm_to_min(conf_sleep_hhmm)
    conf_local_min = confirmed_local.hour * 60 + confirmed_local.minute
    # Защищаемся от случайного дневного нажатия «Ложусь спать» в 14:00: ловим только в вечерне-ночное окно.
    is_night_confirm = (
        confirmed_local.hour >= 20
        or conf_local_min < conf_wake_min
        or (conf_sleep_min > conf_wake_min and conf_local_min >= conf_sleep_min - 90)
    )
    if not is_night_confirm:
        return None

    last_catch = _parse_iso_utc(user.get("night_catch_last_at"))
    if last_catch is not None and (now - last_catch) < datetime.timedelta(minutes=30):
        return None

    await hub.repo.update_user_night_catch(db, int(user["id"]), now.isoformat())
    local_hhmm = now_local.strftime("%H:%M")

    if last_catch is not None and last_catch >= confirmed_at:
        return (
            f"🌙 <b>Напоминаю: на часах {local_hhmm}</b> — ты уже подтвердил отбой.\n"
            "Повторный штраф не ставлю, но постарайся отложить телефон и поспать."
        )

    if hub.karma_service.is_sick_freeze_active(user, now):
        return (
            f"🌙 <b>Вижу тебя в сети в {local_hhmm}.</b>\n"
            "Штраф не ставлю из-за заморозки «Болею», но постарайся отложить телефон и поспать."
        )

    karma_res = await hub.karma_service.record_karma_event(
        db,
        user,
        domain="sleep",
        event_type="night_catch",
        delta=-5,
        reason=f"Ночной онлайн после отбоя ({local_hhmm})",
        now_utc=now,
    )
    score = karma_res["score_after"]
    mode_code = karma_res["mode"]["code"]
    w_row = await hub.repo.get_wellness(db, int(user["id"]))
    tone = _effective_tone(dict(w_row) if w_row else None, user)
    if mode_code == "alarm" or tone == "soft":
        return (
            f"🌙 <b>На часах {local_hhmm}.</b> Сообщение сохранила — а теперь давай всё-таки отложим телефон и поспим.\n"
            f"Карма: <b>-5</b> (теперь {score}/100)."
        )
    if tone == "pushy":
        return (
            f"🌙 <b>Поздно уже — {local_hhmm}.</b> Отбой был отмечен, так что закрывай экран и отдыхай.\n"
            f"Запись я сохранила. Карма: <b>-5</b> (теперь {score}/100)."
        )
    return (
        f"🌙 <b>На часах {local_hhmm}</b>, а отбой уже отмечен.\n"
        f"Запись сохранила — постарайся отложить телефон и поспать. Карма: <b>-5</b> (теперь {score}/100)."
    )


async def send_test_pulse_ping(
    db,
    bot: Bot,
    user: Dict[str, Any],
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Отправить живой тестовый пинг Пульса дня (включая ночной сон/тест кнопок)."""
    hub = _hub()
    now = _naive_utc(now_utc)
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    user_id = int(user["id"])

    existing = await hub.repo.get_pulse_checkin(db, user_id, local_date, "adhoc_test")
    meta = json.dumps({"title": "Пробный чек-ин Пульса"}, ensure_ascii=False)
    if existing:
        checkin = existing
    else:
        checkin = await hub.repo.upsert_pulse_checkin(
            db,
            user_id,
            local_date,
            "adhoc_test",
            "tasks",
            now.isoformat(),
            (now + datetime.timedelta(minutes=20)).isoformat(),
            # Do not let a failed first test send become a scheduled test reminder.
            status="skipped",
            meta_json=meta,
        )

    state = await hub.repo.get_or_create_karma_state(db, user_id)
    wellness_row = await hub.repo.get_wellness(db, user_id)
    text, kb = hub.build_pulse_message(
        checkin,
        state,
        level=1,
        is_snooze_reminder=False,
        user=user,
        wellness=dict(wellness_row) if wellness_row else None,
    )
    old_card = _card_ref(checkin)
    sent_msg = await hub._safe_bot_send(bot, user, local_date, text, reply_markup=kb)
    if sent_msg is None:
        return {**dict(checkin), "sent": False}
    sent_chat_id = getattr(getattr(sent_msg, "chat", None), "id", None)
    sent_message_id = getattr(sent_msg, "message_id", None)
    changed, updated = await hub.repo.transition_pulse_checkin(
        db,
        int(checkin["id"]),
        user_id=user_id,
        # adhoc_test is a separate test slot; it must never reopen a real pulse slot.
        allowed_statuses=("pending", "snoozed", "done", "skipped", "ignored"),
        expected_fields=_transition_snapshot(checkin),
        status="pending",
        ping_count=1,
        snooze_count=0,
        last_ping_at_utc=now.isoformat(),
        next_ping_at_utc=(now + datetime.timedelta(minutes=20)).isoformat(),
        resolved_at_utc=None,
        card_chat_id=sent_chat_id,
        card_message_id=sent_message_id,
    )
    if not changed:
        await hub._clear_saved_card(bot, (sent_chat_id, sent_message_id))
        return {**dict(updated or checkin), "sent": False}
    if old_card[0] is not None and old_card[1] is not None and old_card != (sent_chat_id, sent_message_id):
        await hub._clear_saved_card(bot, old_card)
    return {**dict(updated or checkin), "sent": True}
