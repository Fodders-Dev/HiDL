"""Расписание слотов и окна сна/пробуждения для единого «Пульса дня»."""

from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional, Tuple

from utils.profile import get_disabled_pulse_slots, is_student_mode
from utils.time import local_date_str, parse_hhmm, tzinfo_from_string


def _hub():
    import services.pulse_service as _mod

    return _mod


def _naive_utc(dt: Optional[datetime.datetime] = None) -> datetime.datetime:
    if dt is None:
        return _hub().utc_now()
    if dt.tzinfo is not None:
        return dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return dt


def _parse_iso_utc(raw: Optional[str]) -> Optional[datetime.datetime]:
    if not raw:
        return None
    try:
        return _naive_utc(datetime.datetime.fromisoformat(str(raw).strip()))
    except Exception:
        return None


def _normalize_hhmm(raw: Optional[str], fallback: str) -> str:
    parsed = parse_hhmm(str(raw or "").strip())
    if parsed is not None:
        return parsed.strftime("%H:%M")
    fb = parse_hhmm(fallback)
    return fb.strftime("%H:%M") if fb else "08:00"


def _hhmm_to_min(hhmm: str) -> int:
    parsed = parse_hhmm(str(hhmm or "").strip())
    if parsed is None:
        return 8 * 60
    return parsed.hour * 60 + parsed.minute


def _min_to_hhmm(minutes: int) -> str:
    m = int(minutes) % (24 * 60)
    return f"{m // 60:02d}:{m % 60:02d}"


def _local_minutes_to_utc(
    local_date: str, minute_offset_from_midnight: int, tz_str: str
) -> datetime.datetime:
    base_local = datetime.datetime.combine(
        datetime.date.fromisoformat(local_date), datetime.time(0, 0)
    ) + datetime.timedelta(minutes=int(minute_offset_from_midnight))
    tzinfo = tzinfo_from_string(tz_str)
    aware = base_local.replace(tzinfo=tzinfo)
    return aware.astimezone(datetime.timezone.utc).replace(tzinfo=None)


def is_day_off(user: Dict[str, Any], local_date: str) -> bool:
    """Проверить, отмечен ли на указанную дату разовый выходной / день без будильника."""
    return str(user.get("day_off_date") or "").strip() == str(local_date or "").strip()


def get_effective_schedule(
    user: Dict[str, Any], local_date: str
) -> Tuple[str, str, bool]:
    """Вернуть (wake_HHMM, sleep_HHMM, is_weekend) с учётом выходных и разовых сдвигов."""
    dt = datetime.date.fromisoformat(local_date)
    is_weekend = dt.weekday() >= 5

    wd_wake = _normalize_hhmm(user.get("wake_up_time"), "08:00")
    wd_sleep = _normalize_hhmm(user.get("sleep_time"), "23:00")

    if is_weekend:
        raw_we_wake = str(user.get("weekend_wake_up_time") or "").strip()
        raw_we_sleep = str(user.get("weekend_sleep_time") or "").strip()
        wake = _normalize_hhmm(raw_we_wake, wd_wake) if parse_hhmm(raw_we_wake) else wd_wake
        sleep = _normalize_hhmm(raw_we_sleep, wd_sleep) if parse_hhmm(raw_we_sleep) else wd_sleep
    else:
        wake, sleep = wd_wake, wd_sleep

    if str(user.get("wake_override_date") or "").strip() == local_date:
        raw_ow = str(user.get("wake_override_time") or "").strip()
        if parse_hhmm(raw_ow):
            wake = _normalize_hhmm(raw_ow, wake)
    if str(user.get("sleep_override_date") or "").strip() == local_date:
        raw_os = str(user.get("sleep_override_time") or "").strip()
        if parse_hhmm(raw_os):
            sleep = _normalize_hhmm(raw_os, sleep)

    return wake, sleep, is_weekend


def compute_daily_slots(
    user: Dict[str, Any],
    wellness: Optional[Dict[str, Any]],
    local_date: str,
) -> List[Dict[str, Any]]:
    """Рассчитать 6 слотов единого Пульса дня в UTC для локальной даты."""
    tz = user.get("timezone") or "UTC"
    wake_hhmm, sleep_hhmm, is_weekend = _hub().get_effective_schedule(user, local_date)
    wake_min = _hhmm_to_min(wake_hhmm)
    sleep_min = _hhmm_to_min(sleep_hhmm)
    # Если отбой после полуночи (например 00:30), считаем относительно текущих суток пробуждения.
    sleep_rel = sleep_min if sleep_min > wake_min else sleep_min + 24 * 60

    w = dict(wellness) if wellness else {}
    meal_parts = [p.strip() for p in str(w.get("meal_times") or "").split(",") if p.strip()]
    valid_meals = [p for p in meal_parts if parse_hhmm(p)]
    water_parts = [p.strip() for p in str(w.get("water_times") or "").split(",") if p.strip()]

    lunch_default = 13 * 60
    dinner_default = 19 * 60 + 30
    bf_rel: Optional[int] = None

    if len(valid_meals) >= 3:
        lunch_raw = _hhmm_to_min(valid_meals[1])
        lunch_rel = lunch_raw if lunch_raw > wake_min else lunch_default
        lunch_rel = max(wake_min + 90, min(sleep_rel - 240, lunch_rel))

        dinner_raw = _hhmm_to_min(valid_meals[2])
        dinner_rel = dinner_raw if dinner_raw > wake_min else dinner_raw + 24 * 60
        dinner_rel = min(sleep_rel - 90, max(lunch_rel + 180, dinner_rel))

        bf_raw = _hhmm_to_min(valid_meals[0])
        bf_cand = bf_raw if bf_raw > wake_min else wake_min + 30
        bf_rel = max(wake_min + 20, min(lunch_rel - 60, bf_cand))
    else:
        if valid_meals:
            lunch_raw = _hhmm_to_min(valid_meals[0])
            lunch_rel = lunch_raw if lunch_raw > wake_min else lunch_default
        else:
            lunch_rel = max(wake_min + 120, lunch_default)
        lunch_rel = max(wake_min + 90, min(sleep_rel - 240, lunch_rel))

        if len(valid_meals) >= 2:
            dinner_raw = _hhmm_to_min(valid_meals[1])
            dinner_rel = dinner_raw if dinner_raw > wake_min else dinner_raw + 24 * 60
        else:
            dinner_rel = dinner_default
        dinner_rel = min(sleep_rel - 90, max(lunch_rel + 180, dinner_rel))

    afternoon_default = 16 * 60
    afternoon_rel = afternoon_default
    if len(water_parts) >= 2 and parse_hhmm(water_parts[1]):
        cand = _hhmm_to_min(water_parts[1])
        if lunch_rel + 90 <= cand <= dinner_rel - 90:
            afternoon_rel = cand
    afternoon_rel = min(dinner_rel - 60, max(lunch_rel + 60, afternoon_rel))

    winddown_rel = max(dinner_rel + 15, sleep_rel - 60)
    bedtime_rel = max(winddown_rel + 15, sleep_rel - 15)

    specs = [
        ("wake", "sleep", wake_min),
        ("afternoon", "tasks", afternoon_rel),
        ("winddown", "tasks", winddown_rel),
        ("bedtime", "sleep", bedtime_rel),
    ]
    if not is_student_mode(user):
        insert_idx = 1
        if bf_rel is not None:
            specs.insert(insert_idx, ("breakfast", "food", bf_rel))
            insert_idx += 1
        specs.insert(insert_idx, ("lunch", "food", lunch_rel))
        specs.insert(insert_idx + 2, ("dinner", "food", dinner_rel))
    disabled_slots = get_disabled_pulse_slots(user)
    out: List[Dict[str, Any]] = []
    for slot_key, domain, offset_min in specs:
        if slot_key in disabled_slots:
            continue
        sched_utc = _local_minutes_to_utc(local_date, offset_min, tz)
        out.append(
            {
                "slot_key": slot_key,
                "domain": domain,
                "local_hhmm": _min_to_hhmm(offset_min),
                "scheduled_at_utc": sched_utc,
                "is_weekend": is_weekend,
            }
        )
    return out


def _next_wake_utc_after(
    user: Dict[str, Any], after_utc: datetime.datetime
) -> datetime.datetime:
    tz = user.get("timezone") or "UTC"
    base_date_str = local_date_str(after_utc, tz)
    base_date = datetime.date.fromisoformat(base_date_str)
    for add_days in (0, 1):
        d_str = (base_date + datetime.timedelta(days=add_days)).isoformat()
        wake_hhmm, _, _ = _hub().get_effective_schedule(user, d_str)
        candidate = _local_minutes_to_utc(d_str, _hhmm_to_min(wake_hhmm), tz)
        if candidate > after_utc:
            return candidate
    return after_utc + datetime.timedelta(hours=8)


def _confirmed_sleep_active(
    user: Dict[str, Any], now_utc: datetime.datetime
) -> bool:
    confirmed_at = _parse_iso_utc(user.get("sleep_confirmed_at"))
    if confirmed_at is None:
        return False
    elapsed = now_utc - confirmed_at
    if elapsed.total_seconds() < 0 or elapsed > datetime.timedelta(hours=10):
        return False
    next_wake = _next_wake_utc_after(user, confirmed_at)
    return now_utc < (next_wake - datetime.timedelta(minutes=15))
