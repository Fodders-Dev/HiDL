"""Парсер RFC 5545 .ics, валидатор SSRF для ICS URL и развёртывание RRULE/EXDATE."""

from __future__ import annotations

import calendar as py_calendar
import datetime
import hashlib
import ipaddress
import re
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import aiohttp

from utils.time import tzinfo_from_string

_MAX_ICS_BYTES = 5 * 1024 * 1024
_MAX_RRULE_OCCURRENCES = 500
_ICS_FETCHER = Callable[[str], Awaitable[str]]

_WEEKDAY_MAP = {
    "MO": 0,
    "TU": 1,
    "WE": 2,
    "TH": 3,
    "FR": 4,
    "SA": 5,
    "SU": 6,
}

_TZ_ALIASES = {
    "russian standard time": "Europe/Moscow",
    "moscow standard time": "Europe/Moscow",
    "utc+03": "Europe/Moscow",
    "gmt+03:00": "Europe/Moscow",
    "coordinated universal time": "UTC",
}


def _naive_utc(dt: Optional[datetime.datetime] = None) -> datetime.datetime:
    if dt is None:
        return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    if dt.tzinfo is not None:
        return dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return dt


def validate_ics_url(url: str) -> Tuple[bool, str]:
    """Проверить URL .ics календаря с защитой от SSRF (только публичный HTTPS)."""
    raw = (url or "").strip()
    if not raw:
        return False, "Ссылка пустая."
    parsed = urlparse(raw)
    if parsed.scheme.lower() != "https":
        return False, "Нужна безопасная ссылка, начинающаяся с https://."
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False, "В ссылке не указан домен."
    if host in {"localhost", "localhost.localdomain"} or host.endswith((".local", ".internal", ".arpa")):
        return False, "Локальные и внутренние адреса запрещены."
    try:
        ip_obj = ipaddress.ip_address(host)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_reserved
            or ip_obj.is_multicast
            or ip_obj.is_unspecified
        ):
            return False, "Локальные и приватные IP-адреса запрещены."
    except ValueError:
        # Обычное доменное имя (не IP-литерал)
        if "." not in host:
            return False, "Укажи корректный публичный домен календаря."
    return True, ""


def _resolve_ics_tz(tzid: str, default_tz: str) -> datetime.tzinfo:
    clean = (tzid or "").strip().strip('"')
    if not clean:
        return tzinfo_from_string(default_tz)
    alias = _TZ_ALIASES.get(clean.lower())
    if alias:
        return tzinfo_from_string(alias)
    return tzinfo_from_string(clean)


def _unescape_ics_text(val: str) -> str:
    s = str(val or "")
    s = s.replace("\\n", "\n").replace("\\N", "\n")
    s = s.replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")
    return s.strip()


def _parse_ics_datetime(
    value: str,
    params: Dict[str, str],
    target_tz_str: str,
) -> Tuple[Optional[datetime.datetime], Optional[datetime.date], bool]:
    """Разобрать значение DTSTART/DTEND/UNTIL/EXDATE в осознанный datetime или date."""
    raw = (value or "").strip()
    if not raw:
        return None, None, False
    val_type = params.get("VALUE", "").upper()
    if val_type == "DATE" or (len(raw) == 8 and raw.isdigit()):
        try:
            d = datetime.datetime.strptime(raw[:8], "%Y%m%d").date()
            return None, d, True
        except ValueError:
            return None, None, False

    target_tz = tzinfo_from_string(target_tz_str)
    is_utc = raw.endswith("Z")
    core = raw[:-1] if is_utc else raw
    for fmt in ("%Y%m%dT%H%M%S", "%Y%m%dT%H%M"):
        try:
            naive = datetime.datetime.strptime(core, fmt)
            if is_utc:
                return naive.replace(tzinfo=datetime.timezone.utc), None, False
            tzid = params.get("TZID", "")
            tz = _resolve_ics_tz(tzid, target_tz_str) if tzid else target_tz
            return naive.replace(tzinfo=tz), None, False
        except ValueError:
            continue
    return None, None, False


def _parse_ics_duration(raw: str) -> datetime.timedelta:
    m = re.match(
        r"^([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$",
        (raw or "").strip().upper(),
    )
    if not m:
        return datetime.timedelta(hours=1)
    sign = -1 if m.group(1) == "-" else 1
    weeks = int(m.group(2) or 0)
    days = int(m.group(3) or 0)
    hours = int(m.group(4) or 0)
    mins = int(m.group(5) or 0)
    secs = int(m.group(6) or 0)
    return sign * datetime.timedelta(weeks=weeks, days=days, hours=hours, minutes=mins, seconds=secs)


def _unfold_ics_lines(ics_text: str) -> List[str]:
    normalized = (ics_text or "").replace("\r\n", "\n").replace("\r", "\n")
    unfolded = []
    for line in normalized.split("\n"):
        if line.startswith((" ", "\t")) and unfolded:
            unfolded[-1] += line[1:]
        else:
            unfolded.append(line)
    return unfolded


def _parse_ics_line(line: str) -> Tuple[str, Dict[str, str], str]:
    if ":" not in line:
        return "", {}, ""
    left, value = line.split(":", 1)
    parts = left.split(";")
    name = parts[0].strip().upper()
    params: Dict[str, str] = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.strip().upper()] = v.strip().strip('"')
    return name, params, value.strip()


def _expand_rrule_dates(
    start_val: Any,  # datetime.date или aware datetime.datetime
    is_all_day: bool,
    rrule_str: str,
    window_start: datetime.date,
    window_end: datetime.date,
    target_tz_str: str,
) -> List[Any]:
    parts: Dict[str, str] = {}
    for chunk in (rrule_str or "").split(";"):
        if "=" in chunk:
            k, v = chunk.split("=", 1)
            parts[k.strip().upper()] = v.strip().upper()

    freq = parts.get("FREQ", "")
    if freq not in {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}:
        return [start_val]

    try:
        interval = max(1, int(parts.get("INTERVAL", "1")))
    except ValueError:
        interval = 1

    count: Optional[int] = None
    if "COUNT" in parts:
        try:
            count = max(1, min(1000, int(parts["COUNT"])))
        except ValueError:
            count = None

    until_dt: Optional[datetime.datetime] = None
    until_date: Optional[datetime.date] = None
    if "UNTIL" in parts:
        u_dt, u_d, _ = _parse_ics_datetime(parts["UNTIL"], {}, target_tz_str)
        if u_dt is not None:
            until_dt = u_dt
            until_date = u_dt.astimezone(tzinfo_from_string(target_tz_str)).date()
        elif u_d is not None:
            until_date = u_d

    byday_list: List[int] = []
    if "BYDAY" in parts:
        for tok in parts["BYDAY"].split(","):
            code = tok.strip()[-2:]
            if code in _WEEKDAY_MAP:
                byday_list.append(_WEEKDAY_MAP[code])

    out: List[Any] = []
    produced = 0

    def _within_until(cand: Any) -> bool:
        if is_all_day:
            c_date = cand
            if until_date is not None and c_date > until_date:
                return False
            return True
        c_dt = cand
        if until_dt is not None and c_dt > until_dt:
            return False
        if until_date is not None and c_dt.date() > until_date:
            return False
        return True

    def _cand_date(cand: Any) -> datetime.date:
        if is_all_day:
            return cand
        return cand.astimezone(tzinfo_from_string(target_tz_str)).date()

    # Защита от слишком старых рядов без COUNT: перематываем быстро только для DAILY/WEEKLY без BYDAY
    step_idx = 0
    if freq == "DAILY" and count is None:
        s_date = _cand_date(start_val)
        if s_date < window_start - datetime.timedelta(days=30):
            days_diff = (window_start - datetime.timedelta(days=7) - s_date).days
            step_idx = max(0, days_diff // interval)

    if freq == "WEEKLY":
        target_days = sorted(set(byday_list)) if byday_list else [start_val.weekday()]
        # Начало недели понедельника от start_val
        s_date = start_val if is_all_day else start_val.date()
        week_anchor = s_date - datetime.timedelta(days=s_date.weekday())
        week_idx = 0
        if count is None and s_date < window_start - datetime.timedelta(days=30):
            days_diff = (window_start - datetime.timedelta(days=14) - week_anchor).days
            week_idx = max(0, days_diff // (7 * interval))
        while week_idx < _MAX_RRULE_OCCURRENCES * 4:
            cur_week_mon = week_anchor + datetime.timedelta(weeks=week_idx * interval)
            if cur_week_mon > window_end + datetime.timedelta(days=7):
                break
            for wd in target_days:
                cand_d = cur_week_mon + datetime.timedelta(days=wd)
                cand = (
                    cand_d
                    if is_all_day
                    else datetime.datetime(
                        cand_d.year,
                        cand_d.month,
                        cand_d.day,
                        start_val.hour,
                        start_val.minute,
                        start_val.second,
                        tzinfo=start_val.tzinfo,
                    )
                )
                if cand < start_val:
                    continue
                if not _within_until(cand):
                    return out
                produced += 1
                if count is not None and produced > count:
                    return out
                if _cand_date(cand) >= window_start - datetime.timedelta(days=1):
                    out.append(cand)
                if len(out) >= _MAX_RRULE_OCCURRENCES:
                    return out
            week_idx += 1
        return out

    while step_idx < _MAX_RRULE_OCCURRENCES * 4:
        if freq == "DAILY":
            cand = start_val + datetime.timedelta(days=step_idx * interval)
        elif freq == "MONTHLY":
            s_d = start_val if is_all_day else start_val.date()
            total_months = (s_d.year * 12 + (s_d.month - 1)) + step_idx * interval
            y, m0 = divmod(total_months, 12)
            m = m0 + 1
            last_day = py_calendar.monthrange(y, m)[1]
            if s_d.day > last_day:
                step_idx += 1
                continue
            cand_d = datetime.date(y, m, s_d.day)
            cand = cand_d if is_all_day else datetime.datetime.combine(cand_d, start_val.timetz())
        else:  # YEARLY
            s_d = start_val if is_all_day else start_val.date()
            y = s_d.year + step_idx * interval
            try:
                cand_d = datetime.date(y, s_d.month, s_d.day)
            except ValueError:
                step_idx += 1
                continue
            cand = cand_d if is_all_day else datetime.datetime.combine(cand_d, start_val.timetz())

        if not _within_until(cand):
            break
        produced += 1
        if count is not None and produced > count:
            break
        cd = _cand_date(cand)
        if cd > window_end + datetime.timedelta(days=2):
            break
        if cd >= window_start - datetime.timedelta(days=1):
            out.append(cand)
        if len(out) >= _MAX_RRULE_OCCURRENCES:
            break
        step_idx += 1

    return out


def parse_ics_events(
    ics_text: str,
    tz_str: str,
    window_start: datetime.date,
    window_end: datetime.date,
) -> List[Dict[str, Any]]:
    """Разобрать события RFC 5545 .ics (включая TZID, all-day, RRULE и EXDATE) в окне дат."""
    lines = _unfold_ics_lines(ics_text)
    target_tz = tzinfo_from_string(tz_str or "UTC")

    raw_events: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    in_alarm = False

    for line in lines:
        up = line.strip().upper()
        if up == "BEGIN:VEVENT":
            cur = {"exdates": []}
            in_alarm = False
            continue
        if up == "END:VEVENT":
            if cur is not None:
                raw_events.append(cur)
            cur = None
            in_alarm = False
            continue
        if cur is None:
            continue
        if up == "BEGIN:VALARM":
            in_alarm = True
            continue
        if up == "END:VALARM":
            in_alarm = False
            continue
        if in_alarm:
            continue

        name, params, val = _parse_ics_line(line)
        if not name:
            continue
        if name == "EXDATE":
            for part in val.split(","):
                cur["exdates"].append((part.strip(), params))
        elif name in {"UID", "SUMMARY", "LOCATION", "DESCRIPTION", "STATUS", "TRANSP", "RRULE", "DURATION"}:
            cur[name] = val
        elif name in {"DTSTART", "DTEND"}:
            cur[name] = (val, params)

    normalized: List[Dict[str, Any]] = []
    for ev in raw_events:
        if str(ev.get("STATUS") or "").strip().upper() == "CANCELLED":
            continue
        if "DTSTART" not in ev:
            continue

        st_val, st_params = ev["DTSTART"]
        st_dt, st_date, is_all_day = _parse_ics_datetime(st_val, st_params, tz_str or "UTC")
        if st_dt is None and st_date is None:
            continue

        duration: Optional[datetime.timedelta] = None
        en_dt: Optional[datetime.datetime] = None
        en_date: Optional[datetime.date] = None
        if "DTEND" in ev:
            ev_en_val, ev_en_params = ev["DTEND"]
            en_dt, en_date, _ = _parse_ics_datetime(ev_en_val, ev_en_params, tz_str or "UTC")
        elif "DURATION" in ev:
            duration = _parse_ics_duration(str(ev["DURATION"]))

        if is_all_day:
            assert st_date is not None
            if en_date is not None:
                span_days = max(1, (en_date - st_date).days)
            elif duration is not None:
                span_days = max(1, duration.days or 1)
            else:
                span_days = 1
        else:
            assert st_dt is not None
            if en_dt is not None and en_dt > st_dt:
                duration = en_dt - st_dt
            elif duration is None or duration.total_seconds() <= 0:
                duration = datetime.timedelta(hours=1)

        title = _unescape_ics_text(str(ev.get("SUMMARY") or "")) or "Событие"
        location = _unescape_ics_text(str(ev.get("LOCATION") or ""))
        description = _unescape_ics_text(str(ev.get("DESCRIPTION") or ""))[:500]
        transp = str(ev.get("TRANSP") or "OPAQUE").strip().upper()
        is_busy = 0 if (is_all_day or transp == "TRANSPARENT") else 1
        uid = str(ev.get("UID") or "").strip()
        if not uid:
            uid = hashlib.sha1(f"{title}|{st_val}".encode("utf-8")).hexdigest()[:16]

        # Исключённые даты/времена EXDATE
        excl_dates: set[datetime.date] = set()
        excl_ts: set[int] = set()
        for ex_val, ex_params in ev.get("exdates") or []:
            ex_dt, ex_d, ex_all = _parse_ics_datetime(ex_val, ex_params, tz_str or "UTC")
            if ex_all and ex_d is not None:
                excl_dates.add(ex_d)
            elif ex_dt is not None:
                excl_ts.add(int(ex_dt.timestamp()))
                excl_dates.add(ex_dt.astimezone(target_tz).date())

        rrule = str(ev.get("RRULE") or "").strip()
        if rrule:
            occurrences = _expand_rrule_dates(
                st_date if is_all_day else st_dt,
                is_all_day,
                rrule,
                window_start,
                window_end,
                tz_str or "UTC",
            )
        else:
            occurrences = [st_date if is_all_day else st_dt]

        for occ in occurrences:
            if is_all_day:
                occ_date: datetime.date = occ
                if occ_date in excl_dates:
                    continue
                for offset in range(span_days):
                    d_cur = occ_date + datetime.timedelta(days=offset)
                    if window_start <= d_cur <= window_end:
                        normalized.append(
                            {
                                "external_uid": uid,
                                "event_date": d_cur.isoformat(),
                                "start_time": "00:00",
                                "end_time": "23:59",
                                "is_all_day": 1,
                                "title": title,
                                "location": location,
                                "description": description,
                                "is_busy": 0,
                            }
                        )
            else:
                occ_dt: datetime.datetime = occ
                occ_local_start = occ_dt.astimezone(target_tz)
                if int(occ_dt.timestamp()) in excl_ts:
                    continue
                if occ_local_start.date() in excl_dates and int(occ_dt.timestamp()) not in excl_ts and excl_ts:
                    pass
                elif occ_local_start.date() in excl_dates and not excl_ts:
                    continue
                occ_local_end = (occ_dt + duration).astimezone(target_tz)
                d_start = occ_local_start.date()
                d_end = occ_local_end.date()
                if d_start == d_end:
                    if window_start <= d_start <= window_end:
                        normalized.append(
                            {
                                "external_uid": uid,
                                "event_date": d_start.isoformat(),
                                "start_time": occ_local_start.strftime("%H:%M"),
                                "end_time": occ_local_end.strftime("%H:%M"),
                                "is_all_day": 0,
                                "title": title,
                                "location": location,
                                "description": description,
                                "is_busy": is_busy,
                            }
                        )
                else:
                    # Событие через полночь — разбиваем на дни окна
                    alert_end_utc = (
                        (occ_dt + duration)
                        .astimezone(datetime.timezone.utc)
                        .replace(tzinfo=None)
                        .isoformat()
                    )
                    if window_start <= d_start <= window_end:
                        normalized.append(
                            {
                                "external_uid": uid,
                                "event_date": d_start.isoformat(),
                                "start_time": occ_local_start.strftime("%H:%M"),
                                "end_time": "23:59",
                                "is_all_day": 0,
                                "title": title,
                                "location": location,
                                "description": description,
                                "is_busy": is_busy,
                                "alert_end_utc": alert_end_utc,
                            }
                        )
                    if window_start <= d_end <= window_end and occ_local_end.strftime("%H:%M") != "00:00":
                        normalized.append(
                            {
                                "external_uid": uid,
                                "event_date": d_end.isoformat(),
                                "start_time": "00:00",
                                "end_time": occ_local_end.strftime("%H:%M"),
                                "is_all_day": 0,
                                "title": title,
                                "location": location,
                                "description": description,
                                "is_busy": is_busy,
                            }
                        )

    return normalized


async def _default_fetch_ics(url: str) -> str:
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url, headers={"User-Agent": "HiDL-Calendar-Sync/1.0"}) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"HTTP {resp.status}")
            raw = await resp.content.read(_MAX_ICS_BYTES + 1)
            if len(raw) > _MAX_ICS_BYTES:
                raise RuntimeError("Файл календаря больше 5 МБ")
            return raw.decode("utf-8", errors="replace")
