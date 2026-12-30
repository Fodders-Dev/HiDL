"""Детерминированный разбор дат, времени, интервалов и длительности для inbox_parser."""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass, field
from typing import Optional

from utils.time import format_date_display, tzinfo_from_string

WEEKDAY_STEMS = {
    "понедель": 0,
    "вторник": 1,
    "сред": 2,
    "четвер": 3,
    "пятниц": 4,
    "суббот": 5,
    "воскрес": 6,
}

SHORT_WEEKDAYS = {
    "пн": 0,
    "вт": 1,
    "ср": 2,
    "чт": 3,
    "пт": 4,
    "сб": 5,
    "вс": 6,
}

_WEEKDAY_STEM_PATTERNS: tuple[tuple[int, re.Pattern[str]], ...] = tuple(
    (wd, re.compile(rf"\b{stem}\w*\b")) for stem, wd in WEEKDAY_STEMS.items()
)

_SHORT_WEEKDAY_PATTERNS: tuple[tuple[int, re.Pattern[str]], ...] = tuple(
    (wd, re.compile(rf"\b(?:в|во|на)\s+{short_wd}\b")) for short_wd, wd in SHORT_WEEKDAYS.items()
)

_VAGUE_WHEN_RE = re.compile(
    r"(?iu)(?:\bпотом\b|\bпозже\b|\bкак-?нибудь\b|\bкогда-?нибудь\b|\bскоро\b|"
    r"\bна\s+днях\b|\bна\s+следующей\s+неделе\b|\bна\s+этой\s+неделе\b|\bна\s+неделе\b|"
    r"\bв\s+следующ\w+\s+(?:понедель|вторник|сред|четвер|пятниц|суббот|воскрес)\w*\b)"
)

_RU_MONTHS = {
    "январ": 1,
    "феврал": 2,
    "март": 3,
    "апрел": 4,
    "ма": 5,
    "июн": 6,
    "июл": 7,
    "август": 8,
    "сентябр": 9,
    "октябр": 10,
    "ноябр": 11,
    "декабр": 12,
}

_RU_MONTH_DATE_RE = re.compile(
    r"\b(\d{1,2})\s+(январ[яь]|феврал[яь]|март[а]?|апрел[яь]|ма[йя]|июн[яь]|июл[яь]|"
    r"август[а]?|сентябр[яь]|октябр[яь]|ноябр[яь]|декабр[яь])(?:\s+(\d{4}))?\b",
    re.IGNORECASE,
)

_RELATIVE_DATE_MARKER_RE = re.compile(
    r"(?iu)(?:\bсегодня\b|\bзавтра\b|\bпослезавтра\b|\bчерез\s+\d+\s*(?:дн|день|дня|дней|суток)\b|"
    r"\bпонедель|\bвторник|\bсред|\bчетвер|\bпятниц|\bсуббот|\bвоскрес|"
    r"\b\d{1,2}\s+(?:январ[яь]|феврал[яь]|март[а]?|апрел[яь]|ма[йя]|июн[яь]|июл[яь]|"
    r"август[а]?|сентябр[яь]|октябр[яь]|ноябр[яь]|декабр[яь])\b|"
    r"\b\d{1,2}\.\d{1,2}(?:\.\d{4})?\b|\b\d{4}-\d{2}-\d{2}\b)"
)

_REL_HALF_HOUR_RE = re.compile(r"\bчерез\s+полчас\w*\b")
_REL_MINUTES_RE = re.compile(r"через\s+(\d+)\s*(мин\w*|м)\b")
_REL_HOURS_RE = re.compile(r"через\s+(\d+)\s*(час\w*|ч)\b")
_REL_ONE_HOUR_RE = re.compile(r"\bчерез\s+час\b")

_DATE_IN_DAYS_RE = re.compile(r"через\s+(\d+)\s*(?:день|дня|дней|дн|суток)\b")
_DATE_ISO_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DATE_DMY_RE = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b")
_DATE_DM_RE = re.compile(r"(?<![вк]\s)\b(\d{1,2})\.(\d{1,2})\b(?!\.\d)")

_TIME_COLON_RE = re.compile(r"\b(\d{1,2}):(\d{2})\b")
_TIME_PREP_DOT_RE = re.compile(r"\b(?:в|на|к)\s*(\d{1,2})\.(\d{2})\b")
_TIME_HOURS_MIN_RE = re.compile(r"\b(\d{1,2})\s*(?:час\w*|ч)\s+(\d{1,2})(?:\s*мин\w*)?\b")
_TIME_QUALIFIER_RE = re.compile(r"(?:\b(?:в|на|к)\s*)?(\d{1,2})\s*(?:час\w*\s*)?(утра|дня|вечера|ночи)\b")
_TIME_BARE_PREP_RE = re.compile(
    r"(?<!через\s)\b(?:в|на|к)\s*(\d{1,2})(?:\s*час\w*)?(?!\s*(?:[:.]\d|\d|мин|дн|раз|шт|₽|руб))"
)
_TIME_STANDALONE_HOUR_RE = re.compile(r"^\s*(\d{1,2})\s*$")
_PART_MORNING_RE = re.compile(r"\bутр(?:ом|а)\b")
_PART_DAY_RE = re.compile(r"\bдн(?:ём|ем)\b")
_PART_EVENING_RE = re.compile(r"\bвечер(?:ом|а)\b")
_PART_NIGHT_RE = re.compile(r"\bночь(?:ю)?\b")
_EXPLICIT_CAL_DATE_RE = re.compile(r"\b\d{1,2}\.\d{1,2}(?:\.\d{4})?\b|\b\d{4}-\d{2}-\d{2}\b")

_TIME_RANGE_RE = re.compile(
    r"(?iu)(?:с\s*)?(\d{1,2})\s*[:.]\s*(\d{2})\s*(?:-|–|—|\bдо\b)\s*(\d{1,2})\s*[:.]\s*(\d{2})"
)
_DUR_15H_RE = re.compile(r"\b(?:на\s+)?полтора\s+часа\b|\b1[.,]5\s*час")
_DUR_HALF_H_RE = re.compile(r"\b(?:на\s+)?полчаса\b")
_DUR_HOURS_RE = re.compile(r"\bна\s+(\d+(?:[.,]\d+)?)\s*(?:час\w*|ч)\b")
_DUR_ONE_HOUR_RE = re.compile(r"\bна\s+(?:один\s+)?час\b")
_DUR_MIN_RE = re.compile(r"\bна\s+(\d+)\s*(?:мин\w*|м)\b")


@dataclass
class ResolvedSchedule:
    resolved_date: Optional[str]
    resolved_time: Optional[str]
    is_ambiguous: bool
    ambiguity_reason: Optional[str] = None
    candidate_times: list[str] = field(default_factory=list)
    question: Optional[str] = None


def compute_one_time_last_sent(
    target_date: Optional[str], today_date: str, freq: int = 9999
) -> Optional[str]:
    """Сместить last_sent назад на freq-delta дней для будущего одноразового напоминания."""
    if not target_date or target_date <= today_date:
        return None
    try:
        due = datetime.date.fromisoformat(target_date)
    except ValueError:
        return None
    return (due - datetime.timedelta(days=freq)).isoformat()


def _to_local_now(now_utc: datetime.datetime, tz_str: str) -> datetime.datetime:
    if now_utc.tzinfo is None:
        utc_dt = now_utc.replace(tzinfo=datetime.timezone.utc)
    else:
        utc_dt = now_utc.astimezone(datetime.timezone.utc)
    return utc_dt.astimezone(tzinfo_from_string(tz_str))


def _extract_relative_delta(src: str) -> Optional[datetime.timedelta]:
    txt = src.lower()
    if _REL_HALF_HOUR_RE.search(txt):
        return datetime.timedelta(minutes=30)
    m = _REL_MINUTES_RE.search(txt)
    if m:
        return datetime.timedelta(minutes=int(m.group(1)))
    m = _REL_HOURS_RE.search(txt)
    if m:
        return datetime.timedelta(hours=int(m.group(1)))
    if _REL_ONE_HOUR_RE.search(txt):
        return datetime.timedelta(hours=1)
    return None


def _extract_date_from_text(src: str, local_today: datetime.date) -> Optional[datetime.date]:
    txt = src.lower()
    if "послезавтра" in txt:
        return local_today + datetime.timedelta(days=2)
    if "завтра" in txt:
        return local_today + datetime.timedelta(days=1)
    if "сегодня" in txt:
        return local_today

    m_days = _DATE_IN_DAYS_RE.search(txt)
    if m_days:
        return local_today + datetime.timedelta(days=int(m_days.group(1)))

    m_iso = _DATE_ISO_RE.search(txt)
    if m_iso:
        try:
            return datetime.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except ValueError:
            pass

    m_dmy = _DATE_DMY_RE.search(txt)
    if m_dmy:
        try:
            return datetime.date(int(m_dmy.group(3)), int(m_dmy.group(2)), int(m_dmy.group(1)))
        except ValueError:
            pass

    m_ru_date = _RU_MONTH_DATE_RE.search(txt)
    if m_ru_date:
        dd = int(m_ru_date.group(1))
        m_word = m_ru_date.group(2).lower().replace("ё", "е")
        yy = int(m_ru_date.group(3)) if m_ru_date.group(3) else None
        mm = next((val for stem, val in _RU_MONTHS.items() if m_word.startswith(stem)), None)
        if mm and 1 <= dd <= 31:
            if yy is not None:
                try:
                    return datetime.date(yy, mm, dd)
                except ValueError:
                    pass
            else:
                try:
                    cand = datetime.date(local_today.year, mm, dd)
                except ValueError:
                    cand = None
                if cand is not None:
                    if cand < local_today:
                        try:
                            cand = datetime.date(local_today.year + 1, mm, dd)
                        except ValueError:
                            cand = None
                    if cand is not None:
                        return cand

    # DD.MM without year (ignore HH.MM preceded by "в"/"на")
    for m_dm in _DATE_DM_RE.finditer(txt):
        dd, mm = int(m_dm.group(1)), int(m_dm.group(2))
        if 1 <= mm <= 12 and 1 <= dd <= 31:
            try:
                cand = datetime.date(local_today.year, mm, dd)
            except ValueError:
                continue
            if cand < local_today:
                try:
                    cand = datetime.date(local_today.year + 1, mm, dd)
                except ValueError:
                    continue
            return cand

    for wd, stem_re in _WEEKDAY_STEM_PATTERNS:
        if stem_re.search(txt):
            delta = (wd - local_today.weekday()) % 7
            if delta == 0:
                delta = 7
            return local_today + datetime.timedelta(days=delta)

    for wd, short_re in _SHORT_WEEKDAY_PATTERNS:
        if short_re.search(txt):
            delta = (wd - local_today.weekday()) % 7
            if delta == 0:
                delta = 7
            return local_today + datetime.timedelta(days=delta)

    return None


def _extract_time_from_text(
    src: str,
) -> tuple[Optional[str], list[str], Optional[str]]:
    """Return (resolved_hhmm, ambiguous_candidates, part_of_day)."""
    txt = src.lower()

    # 1. Explicit HH:MM or "в/на/к HH.MM"
    m_hhmm = _TIME_COLON_RE.search(txt)
    if not m_hhmm:
        m_hhmm = _TIME_PREP_DOT_RE.search(txt)
    if m_hhmm:
        hh, mm = int(m_hhmm.group(1)), int(m_hhmm.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return f"{hh:02d}:{mm:02d}", [], None

    # 2. "12 часов 30" / "8 ч 15"
    m_hm = _TIME_HOURS_MIN_RE.search(txt)
    if m_hm:
        hh, mm = int(m_hm.group(1)), int(m_hm.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return f"{hh:02d}:{mm:02d}", [], None

    # 3. "в 8 утра / в 8 вечера / в 3 дня / в 2 ночи"
    m_qual = _TIME_QUALIFIER_RE.search(txt)
    if m_qual:
        hh = int(m_qual.group(1))
        qual = m_qual.group(2)
        if 0 <= hh <= 23:
            if qual == "дня" and 1 <= hh <= 5:
                hh += 12
            elif qual == "вечера" and 1 <= hh <= 11:
                hh += 12
            elif qual == "ночи" and hh == 12:
                hh = 0
            return f"{hh:02d}:00", [], None

    if "полдень" in txt:
        return "12:00", [], None
    if "полночь" in txt:
        return "00:00", [], None

    # 4. Bare "в 8" / "на 10" / "к 15" (excluding "в 2 раза" or "через 8")
    m_bare = _TIME_BARE_PREP_RE.search(txt)
    if m_bare:
        hh = int(m_bare.group(1))
        if hh == 0 or 12 <= hh <= 23:
            return f"{hh:02d}:00", [], None
        if 1 <= hh <= 11:
            return None, [f"{hh:02d}:00", f"{hh + 12:02d}:00"], None

    # 5. Standalone hour e.g. when user answers "14:00" or "8" in clarification
    m_only = _TIME_STANDALONE_HOUR_RE.match(txt)
    if m_only:
        hh = int(m_only.group(1))
        if hh == 0 or 12 <= hh <= 23:
            return f"{hh:02d}:00", [], None
        if 1 <= hh <= 11:
            return None, [f"{hh:02d}:00", f"{hh + 12:02d}:00"], None

    # 6. Part of day without explicit hour
    if _PART_MORNING_RE.search(txt):
        return None, [], "morning"
    if _PART_DAY_RE.search(txt):
        return None, [], "day"
    if _PART_EVENING_RE.search(txt):
        return None, [], "evening"
    if _PART_NIGHT_RE.search(txt):
        return None, [], "night"

    return None, [], None


def resolve_temporal_expression(
    date_hint: Optional[str],
    time_hint: Optional[str],
    raw_fragment: str,
    now_utc: datetime.datetime,
    tz_str: str,
) -> ResolvedSchedule:
    """Вычислить дату и время напоминания строго по часовому поясу пользователя."""
    local_now = _to_local_now(now_utc, tz_str)
    local_today = local_now.date()

    raw_lower = (raw_fragment or "").lower()
    combined_for_rel = " ".join(x for x in (raw_fragment or "", date_hint or "", time_hint or "") if x)

    # 1. Relative offset ("через 2 часа", "через 30 минут")
    rel_delta = _extract_relative_delta(combined_for_rel)
    if rel_delta is not None:
        target_dt = local_now + rel_delta
        return ResolvedSchedule(
            resolved_date=target_dt.date().isoformat(),
            resolved_time=target_dt.strftime("%H:%M"),
            is_ambiguous=False,
        )

    # 2. Vague wording check on raw fragment
    has_vague = bool(_VAGUE_WHEN_RE.search(raw_lower))
    has_explicit_cal = bool(
        _EXPLICIT_CAL_DATE_RE.search(raw_lower)
        or _RU_MONTH_DATE_RE.search(raw_lower)
    )
    if has_vague and not has_explicit_cal:
        # Preserve time if user wrote "потом в 18:00" -> still vague date
        return ResolvedSchedule(
            resolved_date=None,
            resolved_time=None,
            is_ambiguous=True,
            ambiguity_reason="vague_when",
            candidate_times=[],
            question="Не уверена в дате и времени. Напиши точнее, например: завтра в 12:00.",
        )

    # 3. Date resolution: prefer raw_fragment if it contains any date expression
    date_obj: Optional[datetime.date] = None
    if _RELATIVE_DATE_MARKER_RE.search(raw_lower):
        date_obj = _extract_date_from_text(raw_lower, local_today)
    if date_obj is None and date_hint:
        date_obj = _extract_date_from_text(date_hint, local_today)
    if date_obj is None and raw_lower:
        date_obj = _extract_date_from_text(raw_lower, local_today)

    # 4. Time resolution: check raw_fragment first, then time_hint
    hhmm, ampm_candidates, part_of_day = _extract_time_from_text(raw_lower)
    if hhmm is None and not ampm_candidates and time_hint:
        hhmm, ampm_candidates, hint_part = _extract_time_from_text(time_hint)
        part_of_day = part_of_day or hint_part

    if ampm_candidates:
        resolved_date_str = date_obj.isoformat() if date_obj else None
        date_note = f" на {format_date_display(resolved_date_str)}" if resolved_date_str else ""
        return ResolvedSchedule(
            resolved_date=resolved_date_str,
            resolved_time=None,
            is_ambiguous=True,
            ambiguity_reason="ambiguous_ampm",
            candidate_times=ampm_candidates,
            question=f"Уточни время{date_note}: {ampm_candidates[0]} или {ampm_candidates[1]}?",
        )

    if date_obj is not None and hhmm is None:
        presets = {
            "morning": ["09:00", "11:00"],
            "day": ["13:00", "15:00"],
            "evening": ["19:00", "21:00"],
            "night": ["22:00", "23:00"],
        }.get(part_of_day or "", ["10:00", "14:00", "19:00"])
        date_iso = date_obj.isoformat()
        return ResolvedSchedule(
            resolved_date=date_iso,
            resolved_time=None,
            is_ambiguous=True,
            ambiguity_reason="missing_time",
            candidate_times=presets,
            question=f"Во сколько напомнить {format_date_display(date_iso)}?",
        )

    if date_obj is None and hhmm is not None:
        parsed_t = datetime.datetime.strptime(hhmm, "%H:%M").time()
        target_d = local_today if parsed_t > local_now.time() else local_today + datetime.timedelta(days=1)
        return ResolvedSchedule(
            resolved_date=target_d.isoformat(),
            resolved_time=hhmm,
            is_ambiguous=False,
        )

    if date_obj is None and hhmm is None:
        return ResolvedSchedule(
            resolved_date=None,
            resolved_time=None,
            is_ambiguous=True,
            ambiguity_reason="vague_when",
            candidate_times=[],
            question="На какую дату и время поставить напоминание?",
        )

    return ResolvedSchedule(
        resolved_date=date_obj.isoformat(),
        resolved_time=hhmm,
        is_ambiguous=False,
    )


def _extract_time_range(raw: str) -> Optional[tuple[str, str, int]]:
    m = _TIME_RANGE_RE.search(raw or "")
    if not m:
        return None
    h1, m1, h2, m2 = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    if h1 > 23 or m1 > 59 or h2 > 23 or m2 > 59:
        return None
    s_min = h1 * 60 + m1
    e_min = h2 * 60 + m2
    if e_min <= s_min:
        return None
    return f"{h1:02d}:{m1:02d}", f"{h2:02d}:{m2:02d}", max(15, min(720, e_min - s_min))


def _extract_duration_minutes(raw: str, default: int = 60) -> int:
    rng = _extract_time_range(raw)
    if rng is not None:
        return rng[2]
    txt = (raw or "").lower()
    if _DUR_15H_RE.search(txt):
        return 90
    if _DUR_HALF_H_RE.search(txt):
        return 30
    m_hr = _DUR_HOURS_RE.search(txt)
    if m_hr:
        val = float(m_hr.group(1).replace(",", "."))
        return max(15, min(720, int(round(val * 60))))
    if _DUR_ONE_HOUR_RE.search(txt):
        return 60
    m_min = _DUR_MIN_RE.search(txt)
    if m_min:
        return max(15, min(720, int(m_min.group(1))))
    return max(15, min(720, int(default or 60)))
