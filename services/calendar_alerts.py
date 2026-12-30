"""Тикеры синхронизации календаря, пред-событийных предупреждений и раннего подъёма."""

from __future__ import annotations

import datetime
import html
from typing import Any, Dict, List, Optional, Tuple

from services.calendar_events import _event_utc_bounds
from services.calendar_gcal import _GCAL_API_GETTER
from services.calendar_ics import _ICS_FETCHER, _naive_utc
from utils.rows import rows_to_dicts
from utils.sender import safe_delete_or_clear_markup
from utils.time import format_time_local, local_date_str, parse_hhmm


def _hub():
    import services.calendar_service as _mod

    return _mod


def _effective_user_schedule(user: Dict[str, Any], local_date: str) -> Tuple[str, str]:
    weekday = datetime.date.fromisoformat(local_date).weekday()
    is_weekend = weekday >= 5
    wake = str(user.get("wake_up_time") or "08:00")
    sleep = str(user.get("sleep_time") or "23:00")
    if is_weekend:
        w_end = str(user.get("weekend_wake_up_time") or "").strip()
        s_end = str(user.get("weekend_sleep_time") or "").strip()
        if w_end:
            wake = w_end
        if s_end:
            sleep = s_end
    return wake, sleep


def _hhmm_min(hhmm: str, default_min: int) -> int:
    t = parse_hhmm(hhmm)
    return (t.hour * 60 + t.minute) if t else default_min


def _min_hhmm(minutes: int) -> str:
    m = int(minutes) % (24 * 60)
    return f"{m // 60:02d}:{m % 60:02d}"


async def compute_early_wake_shift(
    db,
    user: Dict[str, Any],
    now_utc: Optional[datetime.datetime] = None,
) -> Optional[Dict[str, Any]]:
    """Определить, требуется ли лечь спать раньше из-за утреннего события завтра."""
    hub = _hub()
    now = _naive_utc(now_utc)
    tz = str(user.get("timezone") or "UTC")
    local_today = local_date_str(now, tz)
    tomorrow_date = (datetime.date.fromisoformat(local_today) + datetime.timedelta(days=1)).isoformat()

    events = await hub.get_unified_events_for_date(db, int(user["id"]), tomorrow_date)
    morning_timed: List[Tuple[int, Dict[str, Any]]] = []
    for ev in events:
        if ev.get("is_all_day"):
            continue
        st_m = _hhmm_min(str(ev.get("start_time") or ""), -1)
        if 5 * 60 <= st_m <= 11 * 60:
            morning_timed.append((st_m, ev))
    if not morning_timed:
        return None

    morning_timed.sort(key=lambda pair: pair[0])
    earliest_start_min, earliest_ev = morning_timed[0]

    tom_wake_hhmm, _ = _effective_user_schedule(user, tomorrow_date)
    cur_wake_hhmm, cur_sleep_hhmm = _effective_user_schedule(user, local_today)
    tom_wake_min = _hhmm_min(tom_wake_hhmm, 8 * 60)
    cur_wake_min = _hhmm_min(cur_wake_hhmm, 8 * 60)
    cur_sleep_min = _hhmm_min(cur_sleep_hhmm, 23 * 60)

    if earliest_start_min - 60 > tom_wake_min - 30:
        return None

    rec_wake_min = max(4 * 60, earliest_start_min - 60)
    rec_sleep_min = (rec_wake_min - 8 * 60) % (24 * 60)

    cur_sleep_abs = cur_sleep_min + (1440 if cur_sleep_min <= cur_wake_min else 0)
    rec_sleep_abs = rec_sleep_min + (1440 if rec_sleep_min <= 240 else 0)
    if rec_sleep_abs >= cur_sleep_abs - 15:
        return None

    return {
        "event": earliest_ev,
        "tomorrow_date": tomorrow_date,
        "recommended_wake": _min_hhmm(rec_wake_min),
        "recommended_sleep": _min_hhmm(rec_sleep_min),
        "current_sleep": cur_sleep_hhmm,
    }


async def process_calendar_sync_tick(
    db,
    now_utc: Optional[datetime.datetime] = None,
    *,
    ics_fetcher: Optional[_ICS_FETCHER] = None,
    gcal_getter: Optional[_GCAL_API_GETTER] = None,
) -> int:
    """15-минутная фоновая синхронизация всех активных календарей."""
    hub = _hub()
    now = _naive_utc(now_utc)
    conns = await hub.repo.list_all_enabled_calendar_connections(db)
    if not conns:
        return 0
    user_cache: Dict[int, Dict[str, Any]] = {}
    synced_ok = 0
    for c in conns:
        uid = int(c["user_id"])
        user = user_cache.get(uid)
        if user is None:
            row = await hub.repo.get_user(db, uid)
            if not row:
                continue
            user = dict(row)
            user_cache[uid] = user
        prov = str(c.get("provider") or "")
        if prov == "ics":
            res = await hub.sync_ics_connection(db, user, c, fetcher=ics_fetcher, now_utc=now)
        elif prov == "google_oauth":
            res = await hub.sync_google_oauth_connection(
                db, user, c, getter=gcal_getter, now_utc=now
            )
        else:
            continue
        if res.get("ok"):
            synced_ok += 1
    return synced_ok


async def process_calendar_alerts_tick(
    db,
    bot,
    now_utc: Optional[datetime.datetime] = None,
) -> int:
    """60-секундный тик пред-событийных предупреждений и вечернего предложения сдвинуть отбой."""
    hub = _hub()
    now = _naive_utc(now_utc)
    users = rows_to_dicts(await hub.repo.list_users(db))
    users_by_id = {int(user["id"]): user for user in users if user.get("id") is not None}
    sent_count = 0

    # Remove expired alert cards before quiet/pause filtering: cleanup never sends
    # a notification, and must also see events from earlier local dates.
    active_alerts = await hub.repo.list_calendar_events_with_active_alert(db)
    for raw_event in active_alerts:
        ev = dict(raw_event)
        try:
            event_id = int(ev["id"])
            uid = int(ev["user_id"])
        except (KeyError, TypeError, ValueError):
            continue
        user = users_by_id.get(uid)
        if user is None:
            row = await hub.repo.get_user(db, uid)
            if not row:
                continue
            user = dict(row)
            users_by_id[uid] = user
        bounds = _event_utc_bounds(ev, str(user.get("timezone") or "UTC"))
        alert_end_utc = bounds[1] if bounds is not None else None
        if bounds is not None and ev.get("alert_end_utc"):
            try:
                alert_end_utc = _naive_utc(
                    datetime.datetime.fromisoformat(str(ev["alert_end_utc"]))
                )
            except (TypeError, ValueError):
                pass
        if bounds is not None and alert_end_utc is not None and now < alert_end_utc:
            continue
        try:
            await safe_delete_or_clear_markup(
                bot,
                ev.get("alert_chat_id"),
                ev.get("alert_message_id"),
            )
        finally:
            # Telegram's 48-hour deletion limit and already-deleted cards should
            # not cause this alert to be retried on every scheduler tick.
            await hub.repo.clear_calendar_event_alert_message(db, event_id)

    for user in users:
        uid = int(user["id"])
        tg_id = user.get("telegram_id")
        if not tg_id:
            continue
        tz = str(user.get("timezone") or "UTC")
        local_date = local_date_str(now, tz)
        if user.get("quiet_mode"):
            continue
        if user.get("pause_until") and local_date <= str(user["pause_until"] or ""):
            continue

        # 1. Пред-событийные предупреждения (15-30м, с локацией 30-45м)
        ext_today = await hub.repo.list_calendar_events_range(db, uid, local_date, local_date)
        seen_event_keys = {
            (
                str(ev.get("event_date") or ""),
                str(ev.get("start_time") or ""),
                str(ev.get("title") or "").strip().casefold(),
            )
            for ev in ext_today
        }
        for ev in ext_today:
            if ev.get("is_all_day") or ev.get("pre_alert_sent"):
                continue
            bounds = _event_utc_bounds(ev, tz)
            if not bounds:
                continue
            st_utc, _ = bounds
            mins_left = (st_utc - now).total_seconds() / 60.0
            has_loc = bool(str(ev.get("location") or "").strip())
            low_w, high_w = (30.0, 45.0) if has_loc else (15.0, 30.0)
            if low_w <= mins_left <= high_w:
                mins_int = max(1, int(round(mins_left)))
                lines = [
                    f"🗓 <b>Через {mins_int} мин: {html.escape(str(ev.get('title') or 'Событие'))}</b> "
                    f"({html.escape(str(ev.get('start_time')))}–{html.escape(str(ev.get('end_time')))})"
                ]
                if has_loc:
                    lines.append(f"📍 {html.escape(str(ev['location']))} (с запасом на дорогу)")
                try:
                    sent_msg = await bot.send_message(chat_id=tg_id, text="\n".join(lines), parse_mode="HTML")
                    await hub.repo.mark_calendar_event_alert_sent(
                        db,
                        int(ev["id"]),
                        chat_id=getattr(getattr(sent_msg, "chat", None), "id", None),
                        message_id=getattr(sent_msg, "message_id", None),
                    )
                    sent_count += 1
                except Exception:
                    pass

        # 1b. Пред-событийные предупреждения для локальных событий расписания (schedule_events)
        loc_today = rows_to_dicts(await hub.repo.list_schedule_events(db, uid, local_date))
        for lev in loc_today:
            if lev.get("pre_alert_sent"):
                continue
            key = (
                str(lev.get("event_date") or local_date),
                str(lev.get("start_time") or ""),
                str(lev.get("title") or "").strip().casefold(),
            )
            if key in seen_event_keys:
                continue
            bounds = _event_utc_bounds(
                {
                    "event_date": lev.get("event_date") or local_date,
                    "start_time": lev.get("start_time"),
                    "end_time": lev.get("end_time"),
                    "is_all_day": 0,
                },
                tz,
            )
            if not bounds:
                continue
            st_utc, _ = bounds
            mins_left = (st_utc - now).total_seconds() / 60.0
            if 15.0 <= mins_left <= 30.0:
                mins_int = max(1, int(round(mins_left)))
                text_loc = (
                    f"🗓 <b>Через {mins_int} мин: {html.escape(str(lev.get('title') or 'Событие'))}</b> "
                    f"({html.escape(str(lev.get('start_time') or ''))}–{html.escape(str(lev.get('end_time') or ''))})"
                )
                try:
                    await bot.send_message(chat_id=tg_id, text=text_loc, parse_mode="HTML")
                    await hub.repo.mark_schedule_event_alert_sent(db, int(lev["id"]))
                    sent_count += 1
                except Exception:
                    pass

        # 2. Вечернее предупреждение о раннем событии завтра (1 раз в день)
        if str(user.get("early_wake_alert_date") or "") == local_date:
            continue
        wake_hhmm, sleep_hhmm = _effective_user_schedule(user, local_date)
        wake_m = _hhmm_min(wake_hhmm, 8 * 60)
        sleep_m = _hhmm_min(sleep_hhmm, 23 * 60)
        sleep_abs = sleep_m + (1440 if sleep_m <= wake_m else 0)
        now_hhmm = format_time_local(now, tz)
        now_m = _hhmm_min(now_hhmm, 12 * 60)
        now_abs = now_m + (1440 if now_m < wake_m and sleep_m <= wake_m else 0)

        if (sleep_abs - 150) <= now_abs <= (sleep_abs - 75):
            shift = await hub.compute_early_wake_shift(db, user, now_utc=now)
            if shift:
                ev = shift["event"]
                rec_sleep = shift["recommended_sleep"]
                rec_wake = shift["recommended_wake"]
                ev_title = html.escape(str(ev.get("title") or "дело"))
                ev_start = html.escape(str(ev.get("start_time") or ""))
                text = (
                    f"🌙 <b>Завтра раннее событие: {ev_title} в {ev_start}.</b>\n"
                    f"Чтобы успеть выспаться и не срываться с утра (подъём в <b>{rec_wake}</b>), "
                    f"предлагаю сегодня лечь в <b>{rec_sleep}</b> вместо {html.escape(str(shift['current_sleep']))}."
                )
                from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

                kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(
                                text=f"🌙 Сдвинуть отбой на {rec_sleep}",
                                callback_data=f"cal:shift_bed:{rec_sleep}",
                            )
                        ],
                        [InlineKeyboardButton(text="👍 Оставлю как есть", callback_data="cal:dismiss")],
                    ]
                )
                try:
                    await bot.send_message(chat_id=tg_id, text=text, reply_markup=kb, parse_mode="HTML")
                    await hub.repo.update_user_early_wake_alert_date(db, uid, local_date)
                    sent_count += 1
                except Exception:
                    pass

    return sent_count
