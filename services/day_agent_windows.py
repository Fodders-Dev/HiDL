"""Константы, математика временных окон, сортировка и сбор фиксированных событий Агента дня."""

from __future__ import annotations

import datetime
import json
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from utils.time import parse_hhmm

KIND_ICONS: Dict[str, str] = {
    "event": "📌",
    "meal": "🍽",
    "workout": "🏋️",
    "task": "🎯",
    "chore": "🧹",
    "leisure": "🎨",
    "rest": "🛋",
    "culture": "🎭",
    "routine": "🌞",
}

KIND_LABELS: Dict[str, str] = {
    "event": "Встреча / Событие",
    "meal": "Приём пищи",
    "workout": "Спорт и тело",
    "task": "Дело из плана",
    "chore": "Дом и быт",
    "leisure": "Хобби и досуг",
    "rest": "Отдых и восстановление",
    "culture": "Культурное событие",
    "routine": "Рутина",
}

STATUS_ICONS: Dict[str, str] = {
    "planned": "⏳",
    "in_progress": "▶️",
    "done": "✅",
    "skipped": "⏭",
}

PACE_LABELS: Dict[str, str] = {
    "calm": "🐢 Спокойный",
    "balanced": "⚖️ Сбалансированный",
    "intense": "⚡ Плотный",
}

SCHEDULE_STYLE_LABELS: Dict[str, str] = {
    "anchors": "⚓ Якоря дня",
    "timeline": "🗓 Поминутный график",
}

MORNING_ROUTINE_MIN = 45


def hhmm_to_minutes(hhmm: str | datetime.time | None, default: int = 9 * 60) -> int:
    if isinstance(hhmm, datetime.time):
        return hhmm.hour * 60 + hhmm.minute
    parsed = parse_hhmm(str(hhmm or "").strip())
    if parsed:
        return parsed.hour * 60 + parsed.minute
    return default


_to_min = hhmm_to_minutes


def _from_min(total_min: int) -> str:
    m = max(0, int(total_min)) % (24 * 60)
    return f"{m // 60:02d}:{m % 60:02d}"


def _to_rel_min(
    hhmm: str | datetime.time | None,
    wake_min: int,
    sleep_min: int,
    default: int = 9 * 60,
) -> int:
    m = hhmm_to_minutes(hhmm, default)
    if sleep_min > 24 * 60 and m < wake_min and m <= (sleep_min - 24 * 60):
        return m + 24 * 60
    return m


def _block_end_rel_min(
    block: Dict[str, Any],
    wake_min: int,
    sleep_min: int,
) -> int:
    s_m = _to_rel_min(block.get("start_time"), wake_min, sleep_min, 0)
    e_m = _to_rel_min(block.get("end_time"), wake_min, sleep_min, 0)
    if e_m < s_m:
        e_m += 24 * 60
    return e_m


def _sort_blocks_for_day(
    blocks: Sequence[Dict[str, Any]],
    wake_min: int,
    sleep_min: int,
) -> List[Dict[str, Any]]:
    def _key(b: Dict[str, Any]) -> Tuple[int, int, int, int]:
        s_m = _to_rel_min(b.get("start_time"), wake_min, sleep_min, 0)
        e_m = _to_rel_min(b.get("end_time"), wake_min, sleep_min, 0)
        if e_m < s_m:
            e_m += 24 * 60
        return (s_m, e_m, int(b.get("sort_order") or 0), int(b.get("id") or 0))

    return sorted(blocks, key=_key)


def _now_local_min(now_utc: datetime.datetime, tz_str: str) -> int:
    from utils.time import tzinfo_from_string

    tz = tzinfo_from_string(tz_str or "UTC")
    utc_dt = now_utc if now_utc.tzinfo else now_utc.replace(tzinfo=datetime.timezone.utc)
    local_dt = utc_dt.astimezone(tz)
    return local_dt.hour * 60 + local_dt.minute


def _subtract_interval(slots: List[Tuple[int, int]], start: int, end: int) -> List[Tuple[int, int]]:
    out: List[Tuple[int, int]] = []
    for a, b in slots:
        if end <= a or start >= b:
            out.append((a, b))
            continue
        if a < start:
            out.append((a, start))
        if end < b:
            out.append((end, b))
    return [(s, e) for s, e in out if e - s >= 10]


def _free_windows(
    start_bound: int,
    end_bound: int,
    busy: Sequence[Tuple[int, int]],
) -> List[Tuple[int, int]]:
    if end_bound <= start_bound:
        return []
    slots: List[Tuple[int, int]] = [(start_bound, end_bound)]
    for b_start, b_end in sorted(busy):
        if b_end <= start_bound or b_start >= end_bound:
            continue
        slots = _subtract_interval(slots, max(start_bound, b_start), min(end_bound, b_end))
    return slots


def _allocate_window(
    slots: List[Tuple[int, int]],
    duration: int,
    *,
    preferred_start: Optional[int] = None,
    min_start: Optional[int] = None,
    max_end: Optional[int] = None,
    prefer_late: bool = False,
) -> Optional[Tuple[int, int, List[Tuple[int, int]]]]:
    """Выбрать непересекающееся окно [s, e] заданной длительности."""
    dur = max(10, int(duration))
    candidates: List[Tuple[int, Tuple[int, int]]] = []
    for a, b in slots:
        eff_a = max(a, min_start) if min_start is not None else a
        eff_b = min(b, max_end) if max_end is not None else b
        if eff_b - eff_a < dur:
            continue
        if prefer_late:
            s = eff_b - dur
        elif preferred_start is not None:
            s = max(eff_a, min(preferred_start, eff_b - dur))
        else:
            s = eff_a
        e = s + dur
        dist = abs(s - preferred_start) if preferred_start is not None else s
        candidates.append((dist, (s, e)))

    if not candidates:
        return None
    if prefer_late:
        chosen = candidates[-1][1]
    elif preferred_start is not None:
        candidates.sort(key=lambda pair: (pair[0], pair[1][0]))
        chosen = candidates[0][1]
    else:
        chosen = candidates[0][1]

    new_slots = _subtract_interval(slots, chosen[0], chosen[1])
    return chosen[0], chosen[1], new_slots


def _user_equipment(user: Dict[str, Any]) -> List[str]:
    raw = user.get("equipment_json")
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x or "").strip()]
    if raw:
        try:
            parsed = json.loads(str(raw))
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x or "").strip()]
        except Exception:
            pass
    return []


def _round_up_5(minutes: int) -> int:
    rem = int(minutes) % 5
    return int(minutes) if rem == 0 else int(minutes) + (5 - rem)


_IN_PERSON_EVENT_RE = re.compile(
    r"\b(?:очн\w*|офф?лайн\w*|выезд\w*|в\s+офис\w*|клиник\w*|поликлиник\w*|врач\w*|стоматолог\w*|универ\w*|школ\w*)\b",
    re.IGNORECASE,
)


def _collect_fixed_events_and_blocks(
    sched_blocks: Sequence[Dict[str, Any]],
    unified_events: Sequence[Dict[str, Any]],
    *,
    weekday: int,
    kept_blocks: Sequence[Dict[str, Any]],
    kept_titles_cf: set[str],
    wake_min: int = 8 * 60,
    sleep_min: int = 23 * 60,
) -> Tuple[List[Dict[str, Any]], List[Tuple[int, int]]]:
    busy_intervals: List[Tuple[int, int]] = []
    for kb in kept_blocks:
        ks = _to_rel_min(kb.get("start_time"), wake_min, sleep_min, 0)
        ke = _to_rel_min(kb.get("end_time"), wake_min, sleep_min, 0)
        if ke <= ks:
            ke += 24 * 60
        busy_intervals.append((ks, ke))
    fixed_drafts: List[Dict[str, Any]] = []
    seen_event_keys: set[tuple[str, str, str]] = set()

    for blk in sched_blocks:
        wds = {int(x) for x in str(blk.get("weekdays") or "").split(",") if str(x).strip().isdigit()}
        if wds and weekday not in wds:
            continue
        raw_s = hhmm_to_minutes(blk.get("start_time"))
        raw_e = hhmm_to_minutes(blk.get("end_time"))
        if raw_e == raw_s:
            continue
        s_t = _from_min(raw_s)
        e_t = _from_min(raw_e)
        s_m = _to_rel_min(s_t, wake_min, sleep_min, 0)
        e_m = _to_rel_min(e_t, wake_min, sleep_min, 0)
        if raw_e < raw_s and e_m <= s_m:
            e_m = raw_e + 24 * 60
        if e_m <= s_m:
            continue
        title = str(blk.get("title") or "Фиксированный блок").strip()
        busy_intervals.append((s_m, e_m))
        if _IN_PERSON_EVENT_RE.search(title):
            if s_m > 0:
                busy_intervals.append((max(0, s_m - 20), s_m))
            busy_intervals.append((e_m, e_m + 15))
        if title.casefold() in kept_titles_cf:
            continue
        key = (s_t, e_t, title.casefold())
        if key not in seen_event_keys:
            seen_event_keys.add(key)
            fixed_drafts.append(
                {
                    "start_time": s_t,
                    "end_time": e_t,
                    "duration_min": e_m - s_m,
                    "block_kind": "event",
                    "title": title,
                    "source_type": "schedule_block",
                    "source_id": str(blk.get("id") or ""),
                }
            )

    for ev in unified_events:
        if ev.get("is_all_day"):
            continue
        raw_s = hhmm_to_minutes(ev.get("start_time"))
        raw_e = hhmm_to_minutes(ev.get("end_time"))
        if raw_e == raw_s:
            continue
        s_t = _from_min(raw_s)
        e_t = _from_min(raw_e)
        s_m = _to_rel_min(s_t, wake_min, sleep_min, 0)
        e_m = _to_rel_min(e_t, wake_min, sleep_min, 0)
        if raw_e < raw_s and e_m <= s_m:
            e_m = raw_e + 24 * 60
        if e_m <= s_m:
            continue
        title = str(ev.get("title") or "Событие").strip()
        location = str(ev.get("location") or "").strip()
        in_person_haystack = f"{title} {location}".strip()
        if ev.get("is_busy", 1):
            busy_intervals.append((s_m, e_m))
            if _IN_PERSON_EVENT_RE.search(in_person_haystack):
                if s_m > 0:
                    busy_intervals.append((max(0, s_m - 20), s_m))
                busy_intervals.append((e_m, e_m + 15))
        if title.casefold() in kept_titles_cf:
            continue
        key = (s_t, e_t, title.casefold())
        if key not in seen_event_keys:
            seen_event_keys.add(key)
            fixed_drafts.append(
                {
                    "start_time": s_t,
                    "end_time": e_t,
                    "duration_min": e_m - s_m,
                    "block_kind": "event",
                    "title": title,
                    "source_type": "calendar_event",
                    "source_id": str(ev.get("external_id") or ev.get("id") or ""),
                }
            )

    return fixed_drafts, busy_intervals


_WAKE_PREFIX_RE = re.compile(r"(?iu)^(?:проснуться|встать|подъ[её]м)(?:\s+и\s+|\s*[,:—-]\s*)")
_MORNING_HINT_RE = re.compile(r"(?iu)\b(?:проснуться|с\s+утра|утром|утренн\w*)\b")
_CLEANING_TASK_RE = re.compile(
    r"(?iu)\b(?:прибра\w*|убра\w*|бардак\w*|уборк\w*|помыт\w*|пропылесос\w*|разобра\w*\s+хлам\w*)\b"
)
_ERRAND_TASK_RE = re.compile(
    r"(?iu)\b(?:почт\w*|посылк\w*|отправ\w*|сдэк\w*|озон\w*|ozon|вб|wb|wildberries|пвз|"
    r"магазин\w*|купить|зайти\s+в|аптек\w*|банк\w*|мфц|врач\w*|поликлиник\w*|позвон\w*|созвон\w*|забра\w*\s+заказ\w*)\b"
)
_REPAIR_TASK_RE = re.compile(
    r"(?iu)\b(?:починит\w*|отремонтир\w*|ремонт\w*|заменить\s+(?:кран|смеситель|сифон|прокладк|розетк|выключател|замок)|"
    r"поменять\s+(?:кран|замок|розетк|лампочк|сифон)|установит\w*\s+(?:полк|кран|фильтр|розетк))\b"
)
_QUICK_TASK_RE = re.compile(
    r"(?iu)\b(?:заказат\w*\s+продукт\w*|накалит\w*\s+орех\w*|оплатит\w*|написат\w*|записат\w*|"
    r"проверит\w*|ответит\w*|оформит\w*|перевест\w*|забронир\w*)\b"
)


def _capitalize_title(text: str) -> str:
    s = str(text or "").strip()
    if not s:
        return ""
    return s[0].upper() + s[1:]


def _task_age_days(item: Dict[str, Any], target_date: str) -> int:
    raw = str(item.get("created_at") or "")[:10]
    if not raw:
        return 0
    try:
        tgt = datetime.date.fromisoformat(str(target_date))
        created = datetime.date.fromisoformat(raw)
        return max(0, (tgt - created).days)
    except Exception:
        return 0


def _sort_and_dedup_open_tasks(
    open_tasks: Sequence[Dict[str, Any]],
    target_date: str,
    *,
    initial_has_cleaning: bool = False,
) -> List[Dict[str, Any]]:
    """Приоритизировать важные и свежие задачи, убрать дубли уборки."""
    def _sort_key(p: Dict[str, Any]) -> Tuple[int, int, int]:
        imp = bool(p.get("is_important"))
        age = _task_age_days(p, target_date)
        iid = int(p.get("id") or 0)
        if imp:
            return (0, -iid, iid)
        if age <= 2:
            return (1, -iid, iid)
        return (2, 0, iid)

    ordered = sorted(open_tasks, key=_sort_key)
    out: List[Dict[str, Any]] = []
    seen_titles: set[str] = set()
    has_cleaning = initial_has_cleaning
    for item in ordered:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        t_cf = _WAKE_PREFIX_RE.sub("", title).strip().casefold()
        if t_cf in seen_titles:
            continue
        is_clean = bool(_CLEANING_TASK_RE.search(title))
        if is_clean and has_cleaning:
            continue
        if is_clean:
            has_cleaning = True
        seen_titles.add(t_cf)
        out.append(item)
    return out


def _infer_task_plan_offline(
    item: Dict[str, Any],
    *,
    wake_min: int,
    work_floor: int,
    sleep_min: int,
    focus_dur: int,
) -> Dict[str, Any]:
    """Детерминированно оценить реалистичное окно, длительность и 1-й шаг для задачи."""
    orig_title = str(item.get("title") or "Дело из плана").strip()
    is_morning = bool(_MORNING_HINT_RE.search(orig_title))
    clean_title = _capitalize_title(_WAKE_PREFIX_RE.sub("", orig_title)) or orig_title
    is_clean = bool(_CLEANING_TASK_RE.search(orig_title))
    is_errand = bool(_ERRAND_TASK_RE.search(orig_title))
    is_repair = bool(_REPAIR_TASK_RE.search(orig_title))
    is_quick = bool(_QUICK_TASK_RE.search(orig_title))

    if is_repair:
        return {
            "title": f"{orig_title} — шаг 1: осмотр и список покупок",
            "duration_min": 15,
            "min_start": max(work_floor, 9 * 60),
            "preferred_start": max(work_floor, 10 * 60),
            "max_end": min(sleep_min - 90, 19 * 60),
            "context_note": (
                "За 10–15 мин осмотри поломку, сфоткай деталь и составь список, что купить/заказать. "
                "Саму починку ставим после покупки материалов."
            ),
            "is_cleaning": False,
        }

    if is_errand:
        low = orig_title.casefold()
        is_multi = any(w in low for w in ("собрать и", "купить и", "посылк"))
        return {
            "title": clean_title,
            "duration_min": 45 if is_multi else 35,
            "min_start": max(work_floor, 10 * 60),
            "preferred_start": max(work_floor, 11 * 60),
            "max_end": min(sleep_min - 60, 20 * 60),
            "context_note": (
                "Учтены часы работы магазинов/почты (с 10:00). Сначала проверь список и упаковку дома, "
                "затем докупи недостающее и отправь."
            ),
            "is_cleaning": False,
        }

    if is_morning:
        dur = 30 if is_clean else min(40, focus_dur)
        note = (
            "Начни сразу после утренних сборов: таймер на 25–30 мин, разбери видимый бардак в 1–2 зонах без перфекционизма."
            if is_clean
            else "Утренняя задача поставлена сразу после подъёма и умывания."
        )
        return {
            "title": clean_title,
            "duration_min": dur,
            "min_start": work_floor,
            "preferred_start": work_floor,
            "max_end": min(sleep_min - 60, max(work_floor + 90, 13 * 60)),
            "context_note": note,
            "is_cleaning": is_clean,
        }

    if is_clean:
        return {
            "title": clean_title,
            "duration_min": 30,
            "min_start": max(work_floor, 8 * 60),
            "preferred_start": max(work_floor, 9 * 60),
            "max_end": min(sleep_min - 60, 21 * 60),
            "context_note": "Короткий 30-минутный заход с таймером: поверхности, посуда, видимый беспорядок.",
            "is_cleaning": True,
        }

    if is_quick:
        return {
            "title": clean_title,
            "duration_min": 15,
            "min_start": max(work_floor, 9 * 60),
            "preferred_start": max(work_floor, 10 * 60),
            "max_end": min(sleep_min - 45, 21 * 60),
            "context_note": "Короткая 15-минутная задача — удобно закрыть одним быстрым заходом.",
            "is_cleaning": False,
        }

    return {
        "title": clean_title,
        "duration_min": focus_dur,
        "min_start": max(work_floor, 9 * 60),
        "preferred_start": max(work_floor, 10 * 60),
        "max_end": min(sleep_min - 60, 21 * 60),
        "context_note": "Выдели первые 10 минут на черновик или первый осязаемый шаг без перфекционизма.",
        "is_cleaning": False,
    }


def _parse_wellness_meal_targets(wellness: Optional[Dict[str, Any]]) -> Dict[str, int]:
    """Извлечь целевые минуты завтрака/обеда/ужина из wellness_settings.meal_times."""
    raw = str((dict(wellness) if wellness else {}).get("meal_times") or "").strip()
    if not raw:
        return {}
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    parsed = [parse_hhmm(p) for p in parts]
    valid = [t.hour * 60 + t.minute for t in parsed if t is not None]
    if not valid:
        return {}
    if len(valid) >= 3:
        return {"breakfast": valid[0], "lunch": valid[1], "dinner": valid[2]}
    if len(valid) == 2:
        return {"lunch": valid[0], "dinner": valid[1]}
    m0 = valid[0]
    return {"dinner": m0} if m0 >= 16 * 60 else {"lunch": m0}
