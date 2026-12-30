"""Тикер, эскалация, детектор тишины и подача слотов Пульса дня."""

from __future__ import annotations

import datetime
import html
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from services.pulse_cards import _card_ref, _transition_snapshot
from services.pulse_copy import (
    AUTO_QUIET_DAYS,
    AUTO_QUIET_MIN_IGNORED,
    AUTO_QUIET_PAUSE_DAYS,
    DEFAULT_SLOT_MAX_AGE,
    DEFAULT_STEP_MINUTES,
    IGNORE_PENALTY,
    OVERLAP_COLLAPSE_MINUTES,
    SLOT_MAX_AGE,
    SLOT_STEP_MINUTES,
    SLOT_TITLES,
    _load_meta,
)
from services.pulse_slots import _naive_utc, _parse_iso_utc
from utils.profile import is_karma_enabled, is_student_mode
from utils.time import local_date_plus_days, local_date_str

if TYPE_CHECKING:
    from aiogram import Bot


def _hub():
    import services.pulse_service as _mod

    return _mod


async def _ensure_due_pulse_slots(
    db,
    user: Dict[str, Any],
    now: datetime.datetime,
    wellness: Optional[Dict[str, Any]],
) -> None:
    hub = _hub()
    uid = int(user["id"])
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    prev_date = (datetime.date.fromisoformat(local_date) - datetime.timedelta(days=1)).isoformat()
    prev_slots = hub.compute_daily_slots(user, wellness, prev_date)
    slots = hub.compute_daily_slots(user, wellness, local_date)
    wake_slot = next((s for s in slots if s["slot_key"] == "wake"), None)

    # Сброс подтверждённого ночного сна при наступлении нового времени подъёма.
    confirmed_at = _parse_iso_utc(user.get("sleep_confirmed_at"))
    if confirmed_at and wake_slot:
        wake_utc = wake_slot["scheduled_at_utc"]
        if wake_utc > confirmed_at and now >= wake_utc:
            await hub.repo.clear_user_sleep_confirmed(db, uid)
            user["sleep_confirmed_at"] = None
            user["sleep_confirmed_date"] = None

    sleep_locked = hub._confirmed_sleep_active(user, now)
    day_off_today = hub.is_day_off(user, local_date)
    day_off_prev = hub.is_day_off(user, prev_date)
    candidate_groups = (
        (prev_date, prev_slots, day_off_prev),
        (local_date, slots, day_off_today),
    )
    due_candidates: List[Tuple[str, Dict[str, Any], datetime.datetime]] = []
    window_delta = datetime.timedelta(minutes=120)
    for slot_date, group_slots, group_day_off in candidate_groups:
        for slot in group_slots:
            if group_day_off and slot["slot_key"] == "wake":
                continue
            if sleep_locked and slot["slot_key"] != "wake":
                continue
            sched_utc = slot["scheduled_at_utc"]
            # Окно создания 120 минут защищает от шквала просроченных утренних пингов при рестарте вечером.
            if sched_utc <= now <= sched_utc + window_delta:
                due_candidates.append((slot_date, slot, sched_utc))

    if not due_candidates:
        return

    existing_rows = await hub.repo.list_pulse_checkins_range(db, uid, prev_date, local_date)
    existing_keys = {
        (str(r.get("local_date") or ""), str(r.get("slot_key") or ""))
        for r in existing_rows
    }
    for slot_date, slot, sched_utc in due_candidates:
        key = (slot_date, str(slot["slot_key"]))
        if key in existing_keys:
            continue
        existing_keys.add(key)
        sched_iso = sched_utc.isoformat()
        await hub.repo.upsert_pulse_checkin(
            db,
            uid,
            slot_date,
            slot["slot_key"],
            slot["domain"],
            sched_iso,
            sched_iso,
        )


async def _has_imminent_next_slot(
    db,
    user: Dict[str, Any],
    checkin: Dict[str, Any],
    sched_dt: datetime.datetime,
    now: datetime.datetime,
    wellness: Optional[Dict[str, Any]] = None,
) -> bool:
    """Вернуть True, если следующий слот пульса уже наступил или наступит < 45 мин."""
    hub = _hub()
    uid = int(user["id"])
    cid = int(checkin["id"])
    horizon_dt = now + datetime.timedelta(minutes=OVERLAP_COLLAPSE_MINUTES)
    cur = await db.execute(
        """
        SELECT 1 FROM pulse_checkins
        WHERE user_id = ?
          AND id != ?
          AND status IN ('pending', 'snoozed')
          AND scheduled_at_utc > ?
          AND scheduled_at_utc <= ?
        LIMIT 1
        """,
        (uid, cid, sched_dt.isoformat(), horizon_dt.isoformat()),
    )
    if await cur.fetchone():
        return True

    chk_local_date = str(checkin.get("local_date") or "").strip()
    if not chk_local_date:
        return False
    cur_slot = str(checkin.get("slot_key") or "")
    for slot in hub.compute_daily_slots(user, wellness, chk_local_date):
        if slot["slot_key"] == cur_slot:
            continue
        other_dt = slot["scheduled_at_utc"]
        if sched_dt < other_dt <= horizon_dt:
            return True
    return False


async def _should_trigger_auto_quiet(
    db,
    uid: int,
    eff_local_date: str,
) -> bool:
    """True, если за последние 3 дня >= 4 игноров на >= 2 разных днях и 0 выполненных."""
    try:
        start_date = (
            datetime.date.fromisoformat(eff_local_date)
            - datetime.timedelta(days=AUTO_QUIET_DAYS - 1)
        ).isoformat()
    except Exception:
        return False
    cur = await db.execute(
        """
        SELECT local_date, status, COUNT(*) AS cnt
        FROM pulse_checkins
        WHERE user_id = ?
          AND local_date >= ?
          AND local_date <= ?
          AND status IN ('done', 'ignored')
        GROUP BY local_date, status
        """,
        (uid, start_date, eff_local_date),
    )
    rows = await cur.fetchall()
    ignored_total = 0
    ignored_dates: set[str] = set()
    done_total = 0
    for r in rows:
        st = str(r["status"] if hasattr(r, "keys") else r[1])
        dt = str(r["local_date"] if hasattr(r, "keys") else r[0])
        cnt = int((r["cnt"] if hasattr(r, "keys") else r[2]) or 0)
        if st == "done":
            done_total += cnt
        elif st == "ignored":
            ignored_total += cnt
            if cnt > 0:
                ignored_dates.add(dt)
    return (
        done_total == 0
        and ignored_total >= AUTO_QUIET_MIN_IGNORED
        and len(ignored_dates) >= 2
    )


async def is_user_in_pulse_silence(
    db,
    uid: int,
    local_date: str,
) -> bool:
    """True, если пользователь стабильно молчит на чек-ины (0 done и >= 4 ignored за 3 дня)."""
    return await _hub()._should_trigger_auto_quiet(db, uid, local_date)


async def _process_due_pulse_checkin(
    db,
    bot: Bot,
    checkin: Dict[str, Any],
    user_map: Dict[int, Dict[str, Any]],
    now: datetime.datetime,
    wellness_map: Optional[Dict[int, Dict[str, Any]]] = None,
) -> int:
    hub = _hub()
    uid = int(checkin["user_id"])
    user = user_map.get(uid)
    if not user:
        row = await hub.repo.get_user(db, uid)
        if not row:
            return 0
        user = dict(row)
        user_map[uid] = user

    if not user.get("pulse_enabled", 1) or user.get("quiet_mode"):
        return 0
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    if user.get("pause_until") and local_date <= str(user["pause_until"] or ""):
        return 0

    slot_key = str(checkin.get("slot_key") or "")
    chk_local_date = str(checkin.get("local_date") or "")
    sched_dt = _parse_iso_utc(checkin.get("scheduled_at_utc"))
    max_age = SLOT_MAX_AGE.get(slot_key, DEFAULT_SLOT_MAX_AGE)
    if sched_dt is not None and (now - sched_dt) > max_age:
        changed, _ = await hub.repo.transition_pulse_checkin(
            db, int(checkin["id"]), user_id=uid, allowed_statuses=("pending", "snoozed"),
            expected_fields=_transition_snapshot(checkin), status="skipped",
            resolved_at_utc=now.isoformat(), card_chat_id=None, card_message_id=None,
        )
        if changed:
            await hub._clear_saved_card(bot, _card_ref(checkin))
        return 0
    user_wellness = wellness_map.get(uid) if wellness_map is not None else None
    if user_wellness is None and wellness_map is None:
        w_row = await hub.repo.get_wellness(db, uid)
        user_wellness = dict(w_row) if w_row else None
    if sched_dt is not None and await hub._has_imminent_next_slot(
        db, user, checkin, sched_dt, now, user_wellness
    ):
        changed, _ = await hub.repo.transition_pulse_checkin(
            db, int(checkin["id"]), user_id=uid, allowed_statuses=("pending", "snoozed"),
            expected_fields=_transition_snapshot(checkin), status="skipped",
            resolved_at_utc=now.isoformat(), card_chat_id=None, card_message_id=None,
        )
        if changed:
            await hub._clear_saved_card(bot, _card_ref(checkin))
        return 0
    if is_student_mode(user) and slot_key in {"breakfast", "lunch", "dinner"}:
        changed, _ = await hub.repo.transition_pulse_checkin(
            db, int(checkin["id"]), user_id=uid, allowed_statuses=("pending", "snoozed"),
            expected_fields=_transition_snapshot(checkin), status="skipped",
            resolved_at_utc=now.isoformat(), card_chat_id=None, card_message_id=None,
        )
        if changed:
            await hub._clear_saved_card(bot, _card_ref(checkin))
        return 0
    if hub._confirmed_sleep_active(user, now) and slot_key != "wake":
        return 0

    if slot_key in {"wake", "breakfast", "lunch", "afternoon", "dinner", "winddown"}:
        busy_ev = await hub.calendar_service.get_upcoming_or_active_busy_event(
            db,
            user,
            now,
            lookahead_minutes=15 if slot_key == "wake" else 0,
        )
        if busy_ev and busy_ev.get("end_utc"):
            end_utc = busy_ev["end_utc"]
            defer_utc = end_utc + datetime.timedelta(minutes=5)
            if defer_utc > now:
                await hub.repo.transition_pulse_checkin(
                    db, int(checkin["id"]), user_id=uid, allowed_statuses=("pending", "snoozed"),
                    expected_fields=_transition_snapshot(checkin), next_ping_at_utc=defer_utc.isoformat()
                )
                return 0

    status = str(checkin.get("status") or "pending")
    ping_count = int(checkin.get("ping_count") or 0)
    if is_student_mode(user) and status == "pending" and ping_count >= 1:
        changed, _ = await hub.repo.transition_pulse_checkin(
            db, int(checkin["id"]), user_id=uid, allowed_statuses=("pending",),
            expected_fields=_transition_snapshot(checkin), status="skipped",
            resolved_at_utc=now.isoformat(), card_chat_id=None, card_message_id=None,
        )
        if changed:
            await hub._clear_saved_card(bot, _card_ref(checkin))
        return 0
    sick_active = hub.karma_service.is_sick_freeze_active(user, now)
    cid = int(checkin["id"])

    # В заморозке «Болею» эскалация мягкая: не дожимаем 2-м и 3-м уровнями и не штрафуем за игнор.
    if status == "pending" and ping_count >= 1 and sick_active:
        changed, _ = await hub.repo.transition_pulse_checkin(
            db, cid, user_id=uid, allowed_statuses=("pending",),
            expected_fields=_transition_snapshot(checkin), status="skipped",
            resolved_at_utc=now.isoformat(), card_chat_id=None, card_message_id=None,
        )
        if changed:
            await hub._clear_saved_card(bot, _card_ref(checkin))
        return 0

    # Мягкий завтрак после подъёма не дожимаем 3-м сигналом и не штрафуем по карме.
    meta_chk = _load_meta(checkin)
    if status == "pending" and slot_key == "breakfast" and meta_chk.get("gentle") and ping_count >= 2:
        changed, _ = await hub.repo.transition_pulse_checkin(
            db, cid, user_id=uid, allowed_statuses=("pending",),
            expected_fields=_transition_snapshot(checkin), status="skipped",
            resolved_at_utc=now.isoformat(), card_chat_id=None, card_message_id=None,
        )
        if changed:
            await hub._clear_saved_card(bot, _card_ref(checkin))
        return 0

    if status == "pending" and ping_count >= 3:
        domain = str(checkin.get("domain") or "tasks")
        meta = _load_meta(checkin)
        title = meta.get("title") or SLOT_TITLES.get(slot_key, slot_key)
        old_card = _card_ref(checkin)
        eff_local_date = chk_local_date or local_date
        cur_ign = await db.execute(
            "SELECT COUNT(*) FROM pulse_checkins WHERE user_id = ? AND local_date = ? AND status = 'ignored'",
            (uid, eff_local_date),
        )
        ign_row = await cur_ign.fetchone()
        ignored_today = int(ign_row[0] or 0) if ign_row else 0
        if ignored_today >= 2:
            changed, _ = await hub.repo.transition_pulse_checkin(
                db, cid, user_id=uid, allowed_statuses=("pending",),
                expected_fields=_transition_snapshot(checkin), status="skipped",
                resolved_at_utc=now.isoformat(), card_chat_id=None, card_message_id=None,
            )
            if changed:
                await hub._clear_saved_card(bot, old_card)
            return 0

        changed, _ = await hub.repo.transition_pulse_checkin(
            db, cid, user_id=uid, allowed_statuses=("pending",),
            expected_fields=_transition_snapshot(checkin), status="ignored",
            resolved_at_utc=now.isoformat(), card_chat_id=None, card_message_id=None,
        )
        if not changed:
            return 0
        await hub._clear_saved_card(bot, old_card)

        if await hub._should_trigger_auto_quiet(db, uid, eff_local_date):
            pause_until = local_date_plus_days(now, tz, AUTO_QUIET_PAUSE_DAYS)
            await hub.repo.set_user_pause(db, uid, pause_until)
            user["pause_until"] = pause_until
            from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

            resume_kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="▶️ Вернуть пульс", callback_data="pause:resume")]
                ]
            )
            quiet_msg = (
                f"🤫 Похоже, сейчас не до чек-инов — ставлю напоминания на тихую паузу "
                f"до <b>{html.escape(pause_until[8:10] + '.' + pause_until[5:7])}</b>, "
                "чтобы не мешать и не минусовать карму.\n"
                "Вернуть раньше — нажми кнопку ниже или напиши /resume."
            )
            await hub._safe_bot_send(bot, user, local_date, quiet_msg, reply_markup=resume_kb, db=db)
            return 1

        karma_res = await hub.karma_service.record_karma_event(
            db,
            user,
            domain=domain,
            event_type="checkin_ignored",
            delta=IGNORE_PENALTY,
            reason=f"Игнор чек-ина «{title}»",
            now_utc=now,
            local_date_override=eff_local_date,
        )
        quiet_midnight_bedtime = bool(
            slot_key == "bedtime" and chk_local_date and chk_local_date < local_date
        )
        if not quiet_midnight_bedtime:
            if not is_karma_enabled(user):
                return 0
            if int(karma_res["score_before"]) == 0 and int(karma_res["score_after"]) == 0:
                return 0
            msg = (
                f"⏸ <b>Чек-ин «{html.escape(str(title))}» пропущен (игнор 3/3).</b>\n"
                f"Карма: <b>{karma_res['delta']}</b> → <b>{karma_res['score_after']}/100</b>. "
                "Если этот слот сейчас мешает — его можно сдвинуть или отключить в настройках сна."
            )
            await hub._safe_bot_send(bot, user, local_date, msg, db=db)
            return 1
        return 0

    karma_state = await hub.repo.get_or_create_karma_state(db, uid)
    slot_ctx = await hub._gather_slot_context(db, user, str(checkin.get("local_date") or local_date), slot_key)
    is_snooze = status == "snoozed"
    level = min(3, max(1, ping_count + 1))

    text, kb = hub.build_pulse_message(
        checkin,
        karma_state,
        level=level,
        is_snooze_reminder=is_snooze,
        context=slot_ctx,
        user=user,
        wellness=user_wellness,
    )
    old_card = _card_ref(checkin)
    sent_msg = await hub._safe_bot_send(bot, user, local_date, text, reply_markup=kb, db=db)
    if sent_msg is None:
        return 0

    new_ping_count = max(1, ping_count + 1)
    if slot_key == "breakfast" and meta_chk.get("gentle"):
        step_min = 20
    else:
        steps = SLOT_STEP_MINUTES.get(slot_key, DEFAULT_STEP_MINUTES)
        step_min = steps[min(len(steps) - 1, max(0, new_ping_count - 1))]
    next_due = now + datetime.timedelta(minutes=step_min)
    sent_chat_id = getattr(getattr(sent_msg, "chat", None), "id", None)
    sent_message_id = getattr(sent_msg, "message_id", None)
    changed, _ = await hub.repo.transition_pulse_checkin(
        db,
        cid,
        user_id=uid,
        allowed_statuses=("pending", "snoozed"),
        expected_fields=_transition_snapshot(checkin),
        status="pending",
        ping_count=new_ping_count,
        last_ping_at_utc=now.isoformat(),
        next_ping_at_utc=next_due.isoformat(),
        card_chat_id=sent_chat_id,
        card_message_id=sent_message_id,
    )
    if not changed:
        await hub._clear_saved_card(bot, (sent_chat_id, sent_message_id))
        return 0
    if old_card[1] is not None and old_card[1] != sent_message_id:
        await hub._clear_saved_card(bot, old_card)
    return 1


async def process_pulse_tick(
    db,
    bot: Bot,
    now_utc: Optional[datetime.datetime] = None,
) -> int:
    """Главный 60-секундный тик единого Пульса дня: создание слотов, дожим и эскалация."""
    hub = _hub()
    now = _naive_utc(now_utc)
    users = await hub.repo.list_users(db)
    user_map: Dict[int, Dict[str, Any]] = {}
    sent_or_resolved = 0

    use_wellness_map = getattr(hub.repo.get_wellness, "__module__", "") == "db.repos.wellness_repo"
    wellness_map = await hub.repo.list_wellness_map(db) if (users and use_wellness_map) else None

    for user_row in users:
        user = dict(user_row)
        uid = int(user["id"])
        user_map[uid] = user
        if not user.get("pulse_enabled", 1):
            continue
        if user.get("quiet_mode"):
            continue
        tz = user.get("timezone") or "UTC"
        local_date = local_date_str(now, tz)
        if user.get("pause_until") and local_date <= str(user["pause_until"] or ""):
            continue

        if wellness_map is not None:
            wellness = wellness_map.get(uid)
        else:
            wellness_row = await hub.repo.get_wellness(db, uid)
            wellness = dict(wellness_row) if wellness_row else None

        await hub._ensure_due_pulse_slots(db, user, now, wellness)

    due_checkins = await hub.repo.list_due_pulse_checkins(db, now.isoformat())
    for checkin in due_checkins:
        sent_or_resolved += await hub._process_due_pulse_checkin(
            db, bot, checkin, user_map, now, wellness_map=wellness_map
        )

    return sent_or_resolved
