"""Сервис «Личный Агент / Продюсер дня»: тайм-блоки, плейбуки выполнения и культурный досуг."""

from __future__ import annotations

import datetime
import html
import json
import re
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from db import repositories as repo
from llm_client import LLMClient, client as default_llm_client
from services import antiparalysis_service, calendar_service, fitness_nutrition, kitchen_ai, pulse_service
from utils.profile import is_student_mode
from utils.rows import rows_to_dicts
from utils.time import format_date_display, format_time_local, local_date_str, parse_hhmm, utc_now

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


def hhmm_to_minutes(hhmm: str | datetime.time | None, default: int = 9 * 60) -> int:
    if isinstance(hhmm, datetime.time):
        return hhmm.hour * 60 + hhmm.minute
    parsed = parse_hhmm(str(hhmm or "").strip())
    if parsed:
        return parsed.hour * 60 + parsed.minute
    return default


_to_min = hhmm_to_minutes


def _from_min(total_min: int) -> str:
    m = max(0, min(24 * 60 - 1, int(total_min)))
    return f"{m // 60:02d}:{m % 60:02d}"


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
    prefer_late: bool = False,
) -> Optional[Tuple[int, int, List[Tuple[int, int]]]]:
    """Выбрать непересекающееся окно [s, e] заданной длительности."""
    dur = max(10, int(duration))
    candidates: List[Tuple[int, Tuple[int, int]]] = []
    for a, b in slots:
        eff_a = max(a, min_start) if min_start is not None else a
        if b - eff_a < dur:
            continue
        if prefer_late:
            s = b - dur
        elif preferred_start is not None:
            s = max(eff_a, min(preferred_start, b - dur))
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


def _collect_fixed_events_and_blocks(
    sched_blocks: Sequence[Dict[str, Any]],
    unified_events: Sequence[Dict[str, Any]],
    *,
    weekday: int,
    kept_blocks: Sequence[Dict[str, Any]],
    kept_titles_cf: set[str],
) -> Tuple[List[Dict[str, Any]], List[Tuple[int, int]]]:
    busy_intervals: List[Tuple[int, int]] = [
        (hhmm_to_minutes(kb["start_time"]), hhmm_to_minutes(kb["end_time"]))
        for kb in kept_blocks
    ]
    fixed_drafts: List[Dict[str, Any]] = []
    seen_event_keys: set[tuple[str, str, str]] = set()

    for blk in sched_blocks:
        wds = {int(x) for x in str(blk.get("weekdays") or "").split(",") if str(x).strip().isdigit()}
        if wds and weekday not in wds:
            continue
        s_t = _from_min(hhmm_to_minutes(blk.get("start_time")))
        e_t = _from_min(hhmm_to_minutes(blk.get("end_time")))
        s_m, e_m = hhmm_to_minutes(s_t), hhmm_to_minutes(e_t)
        if e_m <= s_m:
            continue
        title = str(blk.get("title") or "Фиксированный блок").strip()
        busy_intervals.append((s_m, e_m))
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
        s_t = _from_min(hhmm_to_minutes(ev.get("start_time")))
        e_t = _from_min(hhmm_to_minutes(ev.get("end_time")))
        s_m, e_m = hhmm_to_minutes(s_t), hhmm_to_minutes(e_t)
        if e_m <= s_m:
            continue
        title = str(ev.get("title") or "Событие").strip()
        if ev.get("is_busy", 1):
            busy_intervals.append((s_m, e_m))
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


async def _allocate_meal_blocks(
    db,
    uid: int,
    target_date: str,
    *,
    wake_min: int,
    sleep_min: int,
    active_floor: int,
    kept_source_keys: set[tuple[str, str]],
    kept_titles_cf: set[str],
    slots: List[Tuple[int, int]],
    planned_drafts: List[Dict[str, Any]],
) -> List[Tuple[int, int]]:
    meal_rows = rows_to_dicts(await repo.list_meal_plans_range(db, uid, target_date, target_date))
    meals_by_slot = {str(r.get("meal_slot") or ""): r for r in meal_rows}
    meal_specs = [
        ("breakfast", "Завтрак", max(wake_min + 20, 8 * 60 + 30), 25),
        ("lunch", "Обед", 13 * 60 + 30, 35),
        ("dinner", "Ужин", min(sleep_min - 90, 19 * 60 + 30), 40),
    ]
    for slot_key, default_name, pref_m, dur in meal_specs:
        if pref_m + 30 < active_floor:
            continue
        m_row = meals_by_slot.get(slot_key)
        if m_row and m_row.get("status") == "cooked":
            continue
        rec_id = str((m_row or {}).get("recipe_id") or "").strip()
        if ("meal_plan", rec_id) in kept_source_keys:
            continue
        dish_title = str((m_row or {}).get("title") or "").strip()
        block_title = f"{default_name}: {dish_title}" if dish_title else f"{default_name} (подбор под холодильник)"
        if block_title.casefold() in kept_titles_cf:
            continue
        alloc = _allocate_window(slots, dur, preferred_start=pref_m, min_start=active_floor)
        if alloc:
            s_m, e_m, slots = alloc
            planned_drafts.append(
                {
                    "start_time": _from_min(s_m),
                    "end_time": _from_min(e_m),
                    "duration_min": e_m - s_m,
                    "block_kind": "meal",
                    "title": block_title,
                    "source_type": "meal_plan" if rec_id else "kitchen_quick",
                    "source_id": rec_id,
                }
            )
    return slots


async def _allocate_wellness_and_hobby_blocks(
    db,
    uid: int,
    target_date: str,
    *,
    profile: Dict[str, Any],
    sleep_min: int,
    active_floor: int,
    kept_blocks: Sequence[Dict[str, Any]],
    slots: List[Tuple[int, int]],
    planned_drafts: List[Dict[str, Any]],
) -> List[Tuple[int, int]]:
    kept_kinds = {str(b.get("block_kind")) for b in kept_blocks}

    # Вечерний отдых / восстановление (гарантируем перед сном)
    rest_dur = min(30, int(profile.get("rest_block_min") or 20))
    if "rest" not in kept_kinds:
        alloc_rest = _allocate_window(slots, rest_dur, preferred_start=sleep_min - rest_dur - 15, prefer_late=True)
        if alloc_rest:
            s_m, e_m, slots = alloc_rest
            planned_drafts.append(
                {
                    "start_time": _from_min(s_m),
                    "end_time": _from_min(e_m),
                    "duration_min": e_m - s_m,
                    "block_kind": "rest",
                    "title": "Вечерний отдых и переключение без экранов",
                    "source_type": "agent_rest",
                    "source_id": "",
                }
            )

    # Спорт и движение (если сегодня ещё не было тренировки)
    workouts_today = await repo.list_workout_logs(db, uid, limit=5, since_date=target_date)
    if not workouts_today and "workout" not in kept_kinds:
        pace = str(profile.get("pace") or "balanced")
        w_dur = 20 if pace == "calm" else 30
        w_title = "Короткая разминка 15м" if pace == "calm" else "Домашняя тренировка / прогулка 30м"
        alloc_w = _allocate_window(slots, w_dur, preferred_start=min(sleep_min - 150, max(active_floor, 17 * 60 + 30)))
        if not alloc_w:
            alloc_w = _allocate_window(slots, 15, min_start=active_floor)
        if alloc_w:
            s_m, e_m, slots = alloc_w
            planned_drafts.append(
                {
                    "start_time": _from_min(s_m),
                    "end_time": _from_min(e_m),
                    "duration_min": e_m - s_m,
                    "block_kind": "workout",
                    "title": w_title,
                    "source_type": "fitness",
                    "source_id": "",
                }
            )

    # Хобби и досуг (гарантируем время на себя каждый день)
    hobbies = list(profile.get("hobbies") or ["чтение", "прогулка", "музыка"])
    hobby_idx = datetime.date.fromisoformat(target_date).toordinal() % len(hobbies)
    hobby_name = hobbies[hobby_idx]
    if "leisure" not in kept_kinds:
        leisure_dur = 45 if str(profile.get("pace")) != "intense" else 30
        alloc_l = _allocate_window(slots, leisure_dur, preferred_start=min(sleep_min - 90, 20 * 60 + 15))
        if not alloc_l:
            alloc_l = _allocate_window(slots, 25, prefer_late=True)
        if alloc_l:
            s_m, e_m, slots = alloc_l
            planned_drafts.append(
                {
                    "start_time": _from_min(s_m),
                    "end_time": _from_min(e_m),
                    "duration_min": e_m - s_m,
                    "block_kind": "leisure",
                    "title": f"Время на увлечение: {hobby_name}",
                    "source_type": "hobby",
                    "source_id": hobby_name,
                }
            )
    return slots


async def _allocate_plan_and_chore_blocks(
    db,
    uid: int,
    target_date: str,
    *,
    student: bool,
    profile: Dict[str, Any],
    active_floor: int,
    kept_blocks: Sequence[Dict[str, Any]],
    kept_source_keys: set[tuple[str, str]],
    slots: List[Tuple[int, int]],
    planned_drafts: List[Dict[str, Any]],
) -> List[Tuple[int, int]]:
    # Главные задачи дня (day_plan_items, важные первыми)
    await repo.sync_overdue_day_plan_items(db, uid, target_date)
    plan_items = rows_to_dicts(await repo.list_day_plan_items(db, uid, target_date))
    open_tasks = [p for p in plan_items if not p.get("done")]
    open_tasks.sort(key=lambda p: (0 if p.get("is_important") else 1, int(p.get("id") or 0)))

    pace = str(profile.get("pace") or "balanced")
    focus_dur = 40 if pace == "calm" else (60 if pace == "intense" else int(profile.get("focus_block_min") or 50))
    task_limit = 2 if pace == "calm" else (4 if pace == "intense" else 3)

    placed_tasks = 0
    for item in open_tasks:
        if placed_tasks >= task_limit:
            break
        iid = str(item.get("id") or "")
        if ("day_plan_item", iid) in kept_source_keys:
            continue
        alloc_t = _allocate_window(slots, focus_dur, min_start=active_floor)
        if not alloc_t:
            alloc_t = _allocate_window(slots, 25, min_start=active_floor)
        if not alloc_t:
            break
        s_m, e_m, slots = alloc_t
        planned_drafts.append(
            {
                "start_time": _from_min(s_m),
                "end_time": _from_min(e_m),
                "duration_min": e_m - s_m,
                "block_kind": "task",
                "title": str(item.get("title") or "Дело из плана"),
                "source_type": "day_plan_item",
                "source_id": iid,
            }
        )
        placed_tasks += 1

    # Если открытых дел нет, добавим один фокус-слот (учёба для student или главный шаг дня)
    if placed_tasks == 0 and not any(b.get("block_kind") == "task" for b in kept_blocks):
        alloc_f = _allocate_window(slots, min(45, focus_dur), min_start=active_floor)
        if alloc_f:
            s_m, e_m, slots = alloc_f
            planned_drafts.append(
                {
                    "start_time": _from_min(s_m),
                    "end_time": _from_min(e_m),
                    "duration_min": e_m - s_m,
                    "block_kind": "task",
                    "title": "Фокус-сессия: учёба и задания Desk" if student else "Фокус-блок: 1 главное дело дня",
                    "source_type": "desk" if student else "focus_prompt",
                    "source_id": "",
                }
            )

    # Бытовое регулярное дело (1 короткий слот для взрослого профиля)
    if not student and not any(b.get("block_kind") == "chore" for b in kept_blocks):
        await repo.ensure_regular_tasks(db, uid, target_date)
        reg_due = await repo.list_regular_tasks(db, uid, due_only=True, local_date=target_date, due_in_days=1)
        for rt in reg_due[:1]:
            rid = str(rt.get("id") or "")
            if ("regular_task", rid) in kept_source_keys:
                continue
            alloc_c = _allocate_window(slots, 20, min_start=active_floor)
            if alloc_c:
                s_m, e_m, slots = alloc_c
                planned_drafts.append(
                    {
                        "start_time": _from_min(s_m),
                        "end_time": _from_min(e_m),
                        "duration_min": e_m - s_m,
                        "block_kind": "chore",
                        "title": str(rt.get("title") or "Бытовое дело"),
                        "source_type": "regular_task",
                        "source_id": rid,
                    }
                )
    return slots


async def build_day_schedule(
    db,
    user: Dict[str, Any],
    *,
    local_date: Optional[str] = None,
    now_utc: Optional[datetime.datetime] = None,
    force_rebuild: bool = False,
    preserve_done: bool = True,
) -> Dict[str, Any]:
    """Собрать или вернуть актуальный тайм-блокированный график дня пользователя."""
    user = dict(user)
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    now = now_utc or utc_now()
    today_str = local_date_str(now, tz)
    target_date = str(local_date or today_str)
    student = str(user.get("profile_mode") or "adult").lower() == "student"

    profile = await repo.get_or_create_agent_profile(db, uid)
    existing = await repo.list_agent_blocks(db, uid, target_date)
    if existing and not force_rebuild:
        return {
            "plan_date": target_date,
            "profile": profile,
            "blocks": existing,
            "rebuilt": False,
        }

    wake_str, sleep_str, _ = pulse_service.get_effective_schedule(user, target_date)
    wake_min = hhmm_to_minutes(wake_str, 8 * 60)
    sleep_min = hhmm_to_minutes(sleep_str, 23 * 60)
    if sleep_min <= wake_min:
        sleep_min = 23 * 60

    now_min = _now_local_min(now, tz) if target_date == today_str else wake_min
    active_floor = max(wake_min, _round_up_5(now_min)) if (force_rebuild and preserve_done and target_date == today_str) else wake_min
    if sleep_min - active_floor < 45:
        active_floor = max(wake_min, sleep_min - 90)

    kept_blocks: List[Dict[str, Any]] = []
    if preserve_done:
        kept_blocks = [b for b in existing if b.get("status") in {"done", "in_progress"}]

    kept_source_keys = {
        (str(b.get("source_type") or ""), str(b.get("source_id") or ""))
        for b in kept_blocks
        if b.get("source_type") or b.get("source_id")
    }
    kept_titles_cf = {str(b.get("title") or "").strip().casefold() for b in kept_blocks}

    unified_events = await calendar_service.get_unified_events_for_date(db, uid, target_date)
    sched_blocks = rows_to_dicts(await repo.list_schedule_blocks(db, uid))
    weekday = datetime.date.fromisoformat(target_date).weekday()

    fixed_drafts, busy_intervals = _collect_fixed_events_and_blocks(
        sched_blocks,
        unified_events,
        weekday=weekday,
        kept_blocks=kept_blocks,
        kept_titles_cf=kept_titles_cf,
    )

    slots = _free_windows(active_floor, sleep_min, busy_intervals)
    planned_drafts: List[Dict[str, Any]] = list(fixed_drafts)

    if not student:
        slots = await _allocate_meal_blocks(
            db,
            uid,
            target_date,
            wake_min=wake_min,
            sleep_min=sleep_min,
            active_floor=active_floor,
            kept_source_keys=kept_source_keys,
            kept_titles_cf=kept_titles_cf,
            slots=slots,
            planned_drafts=planned_drafts,
        )

    slots = await _allocate_wellness_and_hobby_blocks(
        db,
        uid,
        target_date,
        profile=profile,
        sleep_min=sleep_min,
        active_floor=active_floor,
        kept_blocks=kept_blocks,
        slots=slots,
        planned_drafts=planned_drafts,
    )

    await _allocate_plan_and_chore_blocks(
        db,
        uid,
        target_date,
        student=student,
        profile=profile,
        active_floor=active_floor,
        kept_blocks=kept_blocks,
        kept_source_keys=kept_source_keys,
        slots=slots,
        planned_drafts=planned_drafts,
    )

    planned_drafts.sort(key=lambda b: (b["start_time"], b["end_time"]))
    for idx, d in enumerate(planned_drafts):
        d["sort_order"] = idx

    all_blocks = await repo.replace_planned_agent_blocks(db, uid, target_date, planned_drafts)
    return {
        "plan_date": target_date,
        "profile": profile,
        "blocks": all_blocks,
        "rebuilt": True,
    }


def get_current_and_next_block(
    blocks: Sequence[Dict[str, Any]],
    now_local_hhmm: str,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], int]:
    """Определить текущий/следующий активный блок и сколько минут до его конца/старта."""
    if not blocks:
        return None, None, 0
    now_m = _to_min(now_local_hhmm, 12 * 60)
    ordered = sorted(blocks, key=lambda b: (str(b.get("start_time") or ""), int(b.get("sort_order") or 0)))

    in_prog = next((b for b in ordered if b.get("status") == "in_progress"), None)
    if in_prog:
        nxt = next((b for b in ordered if int(b["id"]) != int(in_prog["id"]) and b.get("status") == "planned"), None)
        mins_left = max(0, _to_min(in_prog["end_time"]) - now_m)
        return in_prog, nxt, mins_left

    active_planned = None
    upcoming = None
    for b in ordered:
        if b.get("status") != "planned":
            continue
        s_m = _to_min(b["start_time"])
        e_m = _to_min(b["end_time"])
        if s_m <= now_m < e_m:
            active_planned = b
            break
        if s_m > now_m and upcoming is None:
            upcoming = b

    if active_planned:
        s_m = _to_min(active_planned["start_time"])
        nxt = next(
            (b for b in ordered if b.get("status") == "planned" and int(b["id"]) != int(active_planned["id"]) and _to_min(b["start_time"]) >= s_m),
            None,
        )
        return active_planned, nxt, max(0, _to_min(active_planned["end_time"]) - now_m)

    if upcoming:
        nxt = next(
            (b for b in ordered if b.get("status") == "planned" and int(b["id"]) != int(upcoming["id"]) and _to_min(b["start_time"]) >= _to_min(upcoming["start_time"])),
            None,
        )
        return upcoming, nxt, max(0, _to_min(upcoming["start_time"]) - now_m)

    return None, None, 0


def _build_offline_playbook(
    user: Dict[str, Any],
    block: Dict[str, Any],
    *,
    recipe: Optional[Dict[str, Any]] = None,
    pantry_names: Sequence[str] = (),
) -> Dict[str, Any]:
    kind = str(block.get("block_kind") or "task").lower()
    title = str(block.get("title") or "Дело")
    dur = int(block.get("duration_min") or 30)
    src_id = str(block.get("source_id") or "")

    if kind == "meal":
        if recipe:
            ings = [str(i.get("name") or "") for i in (recipe.get("ingredients") or []) if i.get("name")]
            steps_raw = [str(s).strip() for s in (recipe.get("steps") or []) if str(s or "").strip()]
            first_ing = ", ".join(ings[:4]) if ings else "базовые продукты из холодильника"
            return {
                "start_step": f"Поставь воду/сковороду и выложи на стол: {first_ing}.",
                "steps": steps_raw[:4] or [
                    f"Отмерь ингредиенты ({first_ing}).",
                    "Приготовь по шагам карточки без параллельной уборки.",
                    "Положи порцию на тарелку и зафиксируй приём пищи в КБЖУ.",
                ],
                "watch_out": "Не отвлекайся на телефон во время готовки и не забудь отметить порцию после еды.",
                "done_criteria": "Блюдо готово и съедено спокойно, КБЖУ и списание продуктов отмечены.",
                "action_hint": f"Рецепт на ~{int(recipe.get('time_minutes') or dur)} мин готов к запуску.",
                "cta_type": "recipe",
                "cta_payload": str(recipe.get("id") or src_id),
            }
        sample = ", ".join(pantry_names[:4]) if pantry_names else "быстрые продукты из холодильника"
        return {
            "start_step": f"Открой холодильник и посмотри на 2 мин: {sample}.",
            "steps": [
                "Выбери один быстрый вариант через «Открыть рецепт / Что приготовить» (без сложной готовки).",
                "Собери на столе все нужные продукты до включения плиты.",
                "Спокойно поешь без экрана или запиши порцию в КБЖУ.",
            ],
            "watch_out": "Не затягивай выбор дольше 3 минут — на голодную голову легко сорваться на лишние перекусы.",
            "done_criteria": "Организм получил нормальную еду и воду, пищевой слот закрыт.",
            "action_hint": "Подберём быстрое блюдо из того, что уже есть дома.",
            "cta_type": "recipe",
            "cta_payload": src_id,
        }

    if kind == "workout":
        equip = _user_equipment(user)
        plan = fitness_nutrition._build_offline_workout(equip, duration_min=min(30, max(10, dur)))  # noqa: SLF001
        exercises = list(plan.get("exercises") or [])[:4]
        steps = [
            f"{ex.get('name')} — {ex.get('sets_reps')} (отдых ~{ex.get('rest_sec', 45)}с)"
            for ex in exercises
        ] or [
            "Суставная разминка шеи, плеч и спины — 2 минуты.",
            "Основной комплекс в комфортном темпе 10–20 минут.",
            "Плавная растяжка и стакан воды в конце.",
        ]
        return {
            "start_step": "Надень удобную одежду, налей стакан воды и включи 2-минутную разминку.",
            "steps": steps,
            "watch_out": "Темп вторичен: дыши ровно и останавливайся сразу при резком дискомфорте в суставах.",
            "done_criteria": "Кровь разогнана, выполнена хотя бы базовая программа или прогулка — отмечай ✅.",
            "action_hint": f"Набор адаптирован под твоё оборудование: {', '.join(equip) if equip else 'без инвентаря'}.",
            "cta_type": "workout",
            "cta_payload": "home10" if dur <= 15 else "home20",
        }

    if kind == "chore":
        steps = antiparalysis_service.suggest_unstick_steps(title)
        return {
            "start_step": "Поставь таймер ровно на 15–20 минут и забери только эту одну зону.",
            "steps": steps,
            "watch_out": "Не начинай генеральную уборку всей квартиры — делаем строго заявленный блок до звонка таймера.",
            "done_criteria": "Таймер закончился или базовая чистота в этой точке наведена.",
            "action_hint": "Можно запустить короткую фокус-сессию на время уборки.",
            "cta_type": "focus",
            "cta_payload": "",
        }

    if kind == "leisure":
        return {
            "start_step": f"Отложи рабочие чаты на {dur} мин и открой всё нужное для: {title}.",
            "steps": [
                "Выдели 2 минуты на переключение: поставь телефон в беззвучный режим или «Не беспокоить».",
                f"Погрузись в «{title}» без цели показать результат или быть «продуктивным».",
                "За 5 минут до конца мягко заверши главу/сессию и зафиксируй приятный момент.",
            ],
            "watch_out": "Не подменяй настоящее увлечение бесконечным скроллингом ленты.",
            "done_criteria": f"Честно посвятил себе {dur} мин и перезагрузил голову.",
            "action_hint": "Если хочется выйти в город — загляни в подборку культуры и досуга.",
            "cta_type": "culture",
            "cta_payload": "",
        }

    if kind == "rest":
        return {
            "start_step": "Убери яркий экран, приглуши свет и налей тёплый чай/воду.",
            "steps": [
                "Выпиши любые тревожные мысли на завтра в План дня, чтобы не крутить их в голове.",
                "Сделай 5 глубоких выдохов (вдох 4с — выдох 6с), сними напряжение с плеч.",
                "Подготовь воду и спокойный переход ко сну.",
            ],
            "watch_out": "Не открывай рабочие задачи и новости перед самым сном.",
            "done_criteria": "Голова разгружена, вечер плавно завершён.",
            "action_hint": "Можно настроить цели по сну в Пульсе.",
            "cta_type": "none",
            "cta_payload": "",
        }

    if kind == "culture":
        return {
            "start_step": "Проверь за 2 минуты адрес, вход/билет и удобный маршрут туда.",
            "steps": [
                "Сверь точное время начала/сеанса на сайте площадки или в Афише.",
                "Выходи с запасом 15–20 минут, взяв воду и зарядку/наушники по дороге.",
                "После выхода оставь в дневнике 1 короткое впечатление.",
            ],
            "watch_out": "Уточни актуальное расписание площадки до выхода, чтобы не упереться в закрытые двери.",
            "done_criteria": "Событие посещено или перенесено в конкретный день досуга.",
            "action_hint": "Подборка всегда под рукой в разделе «Культура и досуг».",
            "cta_type": "culture",
            "cta_payload": "",
        }

    if kind == "event":
        return {
            "start_step": "За 5 минут до начала открой заметки/ссылку встречи и выпиши 1 главный вопрос.",
            "steps": [
                "Проверь звук, связь или дорогу, чтобы зайти без спешки.",
                "Веди короткие 3-строчные тезисы по ходу встречи: решение -> кто делает -> срок.",
                "Сразу после конца закинь возникшие дела в чат HiDL, чтобы ничего не потерять.",
            ],
            "watch_out": "Не переходи в следующий блок без 3-минутной выгрузки договорённостей.",
            "done_criteria": "Событие прошло, ключевые итоги зафиксированы.",
            "action_hint": "На время встречи можно открыть фокус-поддержку.",
            "cta_type": "focus",
            "cta_payload": "",
        }

    # Default: task (дело из плана / фокус-работа / учёба)
    steps = antiparalysis_service.suggest_unstick_steps(title)
    return {
        "start_step": steps[0],
        "steps": [
            steps[0],
            f"Работай одним куском {min(dur, 45)} минут без переключения на мессенджеры и почту.",
            steps[1] if len(steps) > 1 else "Закрой один проверяемый результат (черновик, отправку, фиксацию).",
            "Сделай короткую самопроверку и перенеси остаток (если он остался) на следующий слот.",
        ],
        "watch_out": "Главная ловушка — перфекционизм и 5 открытых вкладок. Сначала рабочий черновик, потом полировка.",
        "done_criteria": f"По задаче «{title[:48]}» есть конкретный завершённый артефакт или отправленный результат.",
        "action_hint": "Включи таймер «Кафе фокуса» — так проще не слиться на середине.",
        "cta_type": "focus",
        "cta_payload": "",
    }


async def get_or_build_playbook(
    db,
    user: Dict[str, Any],
    block: Dict[str, Any],
    *,
    llm_client_instance: Optional[LLMClient] = None,
    refresh: bool = False,
) -> Dict[str, Any]:
    """Получить (или сгенерировать и закешировать) пошаговый плейбук блока."""
    uid = int(user["id"])
    existing_pb = dict(block.get("playbook") or {})
    if existing_pb.get("start_step") and existing_pb.get("steps") and not refresh:
        return existing_pb

    kind = str(block.get("block_kind") or "task").lower()
    recipe = None
    pantry_names: List[str] = []
    if kind == "meal":
        src_id = str(block.get("source_id") or "")
        all_recipes = await kitchen_ai.load_recipes_for_user(db, uid)
        if src_id:
            recipe = next((r for r in all_recipes if str(r.get("id") or "") == src_id), None)
        pantry_rows = rows_to_dicts(await repo.list_pantry_items(db, uid))
        pantry_names = [str(p.get("name") or "") for p in pantry_rows if p.get("name")]

    pb = _build_offline_playbook(user, block, recipe=recipe, pantry_names=pantry_names)

    client = llm_client_instance or default_llm_client
    should_enrich = kind in {"task", "chore", "leisure", "culture"}
    if should_enrich and client.is_configured():
        prompt = (
            f"Блок расписания: {block.get('start_time')}–{block.get('end_time')} ({block.get('duration_min')} мин)\n"
            f"Тип: {KIND_LABELS.get(kind, kind)}\n"
            f"Название: {block.get('title')}\n"
            f"Составь конкретный план как персональный продюсер: с чего вкатиться за 2 минуты, "
            f"3–4 точных шага до 100% результата, на что обратить внимание и критерий готово."
        )
        sys_prompt = (
            "Ты персональный продюсер дня. Верни СТРОГО JSON:\n"
            '{"start_step":"...", "steps":["...","...","..."], "watch_out":"...", "done_criteria":"..."}'
        )
        res = await client.complete_json(sys_prompt, prompt, temperature=0.25, max_tokens=450)
        if res.ok and isinstance(res.data, dict):
            d = res.data
            if str(d.get("start_step") or "").strip():
                pb["start_step"] = str(d["start_step"]).strip()[:220]
            if isinstance(d.get("steps"), list):
                cleaned_steps = [str(x).strip() for x in d["steps"] if str(x or "").strip()][:5]
                if cleaned_steps:
                    pb["steps"] = cleaned_steps
            if str(d.get("watch_out") or "").strip():
                pb["watch_out"] = str(d["watch_out"]).strip()[:220]
            if str(d.get("done_criteria") or "").strip():
                pb["done_criteria"] = str(d["done_criteria"]).strip()[:220]

    await repo.update_agent_block(db, uid, int(block["id"]), playbook=pb)
    return pb


_MD_PAREN_CITATION_RE = re.compile(r"\s*\(\s*\[[^\]]*\]\(https?://[^)\s]*(?:\)|$)\s*\)?")
_MD_DOMAIN_LINK_RE = re.compile(r"\s*\[[^\]\s]+\.[a-z]{2,}\]\(https?://[^)\s]*(?:\)|$)", re.IGNORECASE)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(https?://[^)\s]*(?:\)|$)")
_BARE_URL_RE = re.compile(r"\s*\(?https?://\S+\)?")
_EMPTY_PARENS_RE = re.compile(r"\s*\(\s*\)")
_WS_COLLAPSE_RE = re.compile(r"\s+")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([.,;:!?])")


def _clean_culture_text(value: Any, max_len: int) -> str:
    """Убирает markdown-цитаты/URL веб-поиска и обрезает текст по границе слова."""
    text = str(value or "").strip()
    if not text:
        return ""
    text = _MD_PAREN_CITATION_RE.sub("", text)
    text = _MD_DOMAIN_LINK_RE.sub("", text)
    text = _MD_LINK_RE.sub(r"\1", text)
    text = _BARE_URL_RE.sub("", text)
    text = _EMPTY_PARENS_RE.sub("", text)
    text = _WS_COLLAPSE_RE.sub(" ", text)
    text = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", text).strip()
    if len(text) > max_len:
        cut = text[: max(1, max_len - 1)]
        last_sp = cut.rfind(" ")
        if last_sp >= max_len // 2:
            cut = cut[:last_sp]
        cut = cut.rstrip(" ,;:-—([")
        text = f"{cut}…"
    return text


def _clean_culture_picks(raw_items: Any, slot_hint: str) -> List[Dict[str, Any]]:
    picks: List[Dict[str, Any]] = []
    if not isinstance(raw_items, list):
        return picks
    for raw_it in raw_items[:3]:
        if not isinstance(raw_it, dict) or not _clean_culture_text(raw_it.get("title"), 140):
            continue
        picks.append(
            {
                "title": _clean_culture_text(raw_it.get("title"), 140),
                "category": _clean_culture_text(raw_it.get("category") or "культура", 45) or "культура",
                "duration_min": max(30, min(240, int(raw_it.get("duration_min") or 90))),
                "suggested_slot": _clean_culture_text(raw_it.get("suggested_slot") or slot_hint, 100) or slot_hint,
                "why": _clean_culture_text(raw_it.get("why"), 240),
                "how_to_go": _clean_culture_text(raw_it.get("how_to_go"), 240),
                "check_note": _clean_culture_text(
                    raw_it.get("check_note") or "Сверь точное время на сайте площадки.", 160
                ),
            }
        )
    return picks


async def suggest_cultural_events(
    db,
    user: Dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
    exclude_titles: Optional[Sequence[str]] = None,
    user_request: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    web_search_fn: Optional[Callable[[str, str], Awaitable[Any]]] = None,
    use_web: bool = True,
) -> Dict[str, Any]:
    """Подобрать 3 культурные и досуговые идеи под город, интересы и свободные окна пользователя."""
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    now = now_utc or utc_now()
    local_date = local_date_str(now, tz)
    profile = await repo.get_or_create_agent_profile(db, uid)
    city = str(profile.get("city") or "Москва")
    interests = list(profile.get("culture_interests") or ["выставки", "кино", "театр", "концерты", "лекции"])
    hobbies = list(profile.get("hobbies") or [])
    excluded = {str(x).strip().casefold() for x in (exclude_titles or []) if str(x or "").strip()}
    req_low = str(user_request or "").casefold()
    wants_weekend = any(w in req_low for w in ("выходн", "суббот", "воскрес", "уикенд"))
    wants_unusual = any(w in req_low for w in ("необыч", "оригиналь", "редк", "иммерсив", "секрет", "атмосфер"))

    # Учитываем ВСЕ занятые слоты дня (включая workout, meal, chore, leisure), чтобы не наслаиваться на спорт/ужин
    blocks = await repo.list_agent_blocks(db, uid, local_date)
    busy = [
        (_to_min(b["start_time"]), _to_min(b["end_time"]))
        for b in blocks
        if b.get("block_kind") != "rest"
    ]
    wake_str, sleep_str, _ = pulse_service.get_effective_schedule(user, local_date)
    now_m = _now_local_min(now, tz)
    min_start_today = max(_to_min(wake_str), 14 * 60, _round_up_5(now_m) + 15)
    if min_start_today >= _to_min(sleep_str, 23 * 60) - 60:
        min_start_today = max(_to_min(wake_str), 14 * 60)
    free_today = _free_windows(min_start_today, _to_min(sleep_str, 23 * 60), busy)
    big_free = [w for w in free_today if (w[1] - w[0]) >= 60]
    if big_free:
        w0 = big_free[0]
        slot_hint = f"сегодня {_from_min(w0[0])}–{_from_min(min(w0[0] + 120, w0[1]))}"
    else:
        slot_hint = "воскресенье 16:00–18:00" if wants_weekend else "ближайший свободный вечер 19:00–21:00"

    couple_wishes = await repo.list_life_vault_items(db, uid, kind="couple_wish", status="active")
    wish_hint = ", ".join(str(w.get("title") or "") for w in couple_wishes[:3] if w.get("title"))

    catalog = [
        {
            "title": f"Вечерняя выставка или иммерсивная галерея ({city})",
            "category": "выставки",
            "duration_min": 90,
            "suggested_slot": slot_hint,
            "why": "Даёт визуальную перезагрузку без спешки и экранов.",
            "how_to_go": "Выбери одну постоянную или текущую экспозицию в центре — достаточно 1.5 часов и аудиогида.",
            "check_note": "Точные часы работы и билеты лучше перепроверить на сайте площадки или Афише.",
        },
        {
            "title": f"Авторское кино / ретроспектива в уютном зале ({city})",
            "category": "кино",
            "duration_min": 120,
            "suggested_slot": "воскресенье 18:00–20:00" if wants_weekend else slot_hint,
            "why": "Готовый сценарий переключения вечером, если хочется отдохнуть головой.",
            "how_to_go": "Возьми вечерний сеанс после основного ужина и отключи уведомления на 2 часа.",
            "check_note": "Проверь расписание сеансов на сегодня перед выходом.",
        },
        {
            "title": f"Виниловый бар, джаз-клуб или ночной планетарий ({city})",
            "category": "концерты/лекции",
            "duration_min": 90,
            "suggested_slot": "суббота 20:00–21:30" if wants_weekend else "выходные 18:00–19:30",
            "why": "Необычный камерный формат с живой атмосферой вместо стандартного кино.",
            "how_to_go": "Выбери один формат под настроение: джаз/квартет, вечерний лекторий или ночной сеанс под куполом.",
            "check_note": "Уточни наличие мест и время входа на странице площадки.",
        },
        {
            "title": f"Иммерсивный спектакль или лабораторная сцена ({city})",
            "category": "театр",
            "duration_min": 110,
            "suggested_slot": "воскресенье 19:00–20:50" if wants_weekend else "пятница/суббота 19:30",
            "why": "Живые эмоции и чёткая смена обстановки после рабочей недели.",
            "how_to_go": "Для камерных сцен и малых залов обычно хватает билетов за 1–2 дня.",
            "check_note": "Сверь точный адрес сцены и время начала спектакля.",
        },
        {
            "title": f"Вечерняя архитектурная экскурсия по дворам/крышам ({city})",
            "category": "прогулка",
            "duration_min": 90,
            "suggested_slot": "суббота 15:00–16:30" if wants_weekend else "суббота 15:00–16:15",
            "why": "Нестандартный маршрут с историями города вместо обычной прогулки.",
            "how_to_go": "Возьми горячий напиток с собой и подбери тёплую одежду в /wardrobe.",
            "check_note": "Уточни точку сбора группы перед выходом.",
        },
    ]

    interest_cf = {i.casefold() for i in interests}
    filtered = [c for c in catalog if c["title"].casefold() not in excluded]
    filtered.sort(
        key=lambda c: (
            0 if (wants_unusual and c["category"] in {"концерты/лекции", "театр", "прогулка"}) else 1,
            0 if c["category"].casefold() in interest_cf else 1,
        )
    )
    picks = filtered[:3] if filtered else catalog[:3]

    client = llm_client_instance or default_llm_client
    live_afisha = False
    if use_web and (web_search_fn is not None or client.is_configured()):
        web_sys = (
            "Ты культурный консьерж HiDL с доступом к свежему веб-поиску афиши города. "
            "Найди 3 реальных актуальных культурных/досуговых события (выставки, театр, концерты, кинопоказы, лекции, экскурсии). "
            "Верни СТРОГО JSON без Markdown: "
            '{"items":[{"title":"Название (Площадка)","category":"...","duration_min":90,"suggested_slot":"...","why":"...","how_to_go":"...","check_note":"Сверь билеты и точное время на сайте площадки."}]}'
        )
        web_prompt = (
            f"Город: {city}. Дата/ориентир: {local_date}. "
            f"Запрос: {user_request or 'актуальная афиша и интересные события'}. "
            f"Интересы: {', '.join(interests)}. Свободное окно: {slot_hint}. "
            + (f"Не предлагай: {', '.join(sorted(excluded))}. " if excluded else "")
            + ("Сделай акцент на необычных/камерных форматах. " if wants_unusual else "")
            + ("Распредели варианты на выходные (суббота/воскресенье). " if wants_weekend else "")
            + "НЕ вставляй URL-ссылки, пиши реальные названия выставок/спектаклей/концертов и напоминай сверить расписание."
        )
        try:
            if web_search_fn is not None:
                web_res = await web_search_fn(web_sys, web_prompt)
                raw_list = (
                    web_res.get("items")
                    if isinstance(web_res, dict)
                    else getattr(web_res, "data", {}).get("items")
                    if isinstance(getattr(web_res, "data", None), dict)
                    else web_res
                )
                web_picks = _clean_culture_picks(raw_list, slot_hint)
            else:
                web_res = await client.search_web_json(web_sys, web_prompt, max_tokens=650, timeout_sec=12.0)
                web_picks = (
                    _clean_culture_picks(web_res.data.get("items"), slot_hint)
                    if web_res.ok and isinstance(web_res.data, dict)
                    else []
                )
            if web_picks:
                picks = web_picks
                live_afisha = True
        except Exception:
            live_afisha = False

    if not live_afisha and client.is_configured():
        prompt = (
            f"Город: {city}\n"
            f"Запрос пользователя: {user_request or 'подборка досуга и культуры'}\n"
            f"Культурные интересы: {', '.join(interests)}\n"
            f"Хобби: {', '.join(hobbies)}\n"
            f"Свободное окно сегодня (без наложения на спорт и дела): {slot_hint}\n"
            f"Идеи пользователя из Досуга пары: {wish_hint or 'нет'}\n"
            f"Исключить названия: {', '.join(sorted(excluded)) or 'нет'}\n"
            "Предложи 3 конкретных, реалистичных культурных/досуговых формата в этом городе. "
            + ("Обязательно предложи НЕОБЫЧНЫЕ, камерные или нетипичные форматы (не банальные музеи/крупные кинотеатры, а иммерсив, джаз/винил, ночной планетарий, инди-лаборатория, прогулка по скрытым дворам). " if wants_unusual else "")
            + ("Распредели варианты на оба выходных дня (суббота и воскресенье) в разные окна. " if wants_weekend else "")
            + "НЕ выдумывай URL-ссылки, конкретные цены и несуществующие названия текущих выставок; честно укажи совет сверить расписание площадки."
        )
        sys_prompt = (
            "Ты культурный консьерж HiDL. Верни СТРОГО JSON:\n"
            '{"items":[{"title":"...", "category":"...", "duration_min":90, "suggested_slot":"...", "why":"...", "how_to_go":"...", "check_note":"..."}]}'
        )
        res = await client.complete_json(sys_prompt, prompt, temperature=0.4, max_tokens=600)
        if res.ok and isinstance(res.data, dict):
            llm_picks = _clean_culture_picks(res.data.get("items"), slot_hint)
            if llm_picks:
                picks = llm_picks

    return {
        "city": city,
        "slot_hint": slot_hint,
        "interests": interests,
        "live_afisha": live_afisha,
        "items": picks,
    }


async def complete_agent_block(
    db,
    user: Dict[str, Any],
    block_id: int,
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> Optional[Dict[str, Any]]:
    """Закрыть блок Агента дня, начислить баллы (1 раз) и синхронизировать связанную сущность."""
    uid = int(user["id"])
    now = now_utc or utc_now()
    tz = str(user.get("timezone") or "UTC")
    existing = await repo.get_agent_block(db, uid, block_id)
    if not existing:
        return None
    was_done = existing.get("status") == "done"
    updated = await repo.set_agent_block_status(db, uid, block_id, "done")
    if not updated:
        return None

    local_d = str(updated.get("plan_date") or local_date_str(now, tz))
    points_awarded = 0
    if not was_done:
        points_awarded = 5
        await repo.add_points(db, uid, points_awarded, local_date=local_d)

    src_type = str(updated.get("source_type") or "")
    src_id = str(updated.get("source_id") or "")
    synced_target = ""
    if src_type == "day_plan_item" and src_id.isdigit():
        dp_item = await repo.get_day_plan_item(db, uid, int(src_id))
        if dp_item and not dp_item.get("done"):
            await repo.mark_day_plan_item_done(db, int(src_id), done=True)
            synced_target = "План на день"
    elif src_type == "regular_task" and src_id.isdigit():
        res_reg = await repo.mark_regular_done(
            db, uid, int(src_id), local_d, actor_name=str(user.get("name") or "")
        )
        if res_reg:
            synced_target = "Регулярка по дому"

    return {
        "block": updated,
        "points_awarded": points_awarded,
        "synced_target": synced_target,
    }


async def shift_agent_block(
    db,
    user_id: int,
    block_id: int,
    delta_min: int = 15,
) -> Optional[Dict[str, Any]]:
    """Сдвинуть блок вперёд на delta_min минут."""
    uid = int(user_id)
    existing = await repo.get_agent_block(db, uid, block_id)
    if not existing:
        return None
    s_m = _to_min(existing["start_time"])
    dur = max(10, int(existing.get("duration_min") or 30))
    new_s = min(23 * 60 + 45 - dur, max(0, s_m + int(delta_min)))
    new_e = min(23 * 60 + 55, new_s + dur)
    return await repo.update_agent_block(
        db,
        uid,
        block_id,
        start_time=_from_min(new_s),
        end_time=_from_min(new_e),
        duration_min=new_e - new_s,
    )


_SHIFT_CHAT_RE = re.compile(
    r"(?iu)(?:сдвин\w*|перенес\w*)\s+(?:всё|все|график|блоки|расписан\w*|остаток\w*)?"
    r"(?:\s*(?:после|начиная\s+с|от)\s+(\d{1,2}[:.]\d{2}))?.*?"
    r"(?:\bна\s+(?:(полчаса|час|\d+)\s*(мин\w*|час\w*|ч\b)?))",
)
_NO_BLOCK_REST_RE = re.compile(
    r"(?iu)(?:\bсегодня\s+без\s+(трениров\w*|спорт\w*|уборк\w*|готовк\w*)\b|"
    r"(?:замен\w*|убер\w*|выкин\w*|отмен\w*|пропуст\w*)\s+(трениров\w*|спорт\w*|уборк\w*|хобби|досуг\w*|[\w\s]{2,40}?)(?:\s+на\s+(отдых\w*|прогулк\w*))?$)"
)
_ADD_BLOCK_CHAT_RE = re.compile(
    r"(?iu)(?:постав[иь]|добав[иь]|встав[иь])\s+(?:в\s+(?:график|расписан\w*|агент\w*)\s+)?(.+?)\s+"
    r"(?:в|на)\s+(\d{1,2}[:.]\d{2})(?:\s+на\s+(\d+)\s*(мин\w*|час\w*|ч\b))?",
)


def parse_agent_adjustment(raw_text: str) -> Optional[Dict[str, Any]]:
    """Распознать разговорную команду правки Агента дня (сдвиг, замена на отдых, быстрая вставка)."""
    txt = str(raw_text or "").strip()
    if not txt:
        return None

    m_shift = _SHIFT_CHAT_RE.search(txt)
    if m_shift:
        from_raw = (m_shift.group(1) or "").replace(".", ":")
        val_raw = (m_shift.group(2) or "").lower()
        unit_raw = (m_shift.group(3) or "").lower()
        if val_raw == "полчаса":
            delta = 30
        elif val_raw == "час":
            delta = 60
        else:
            num = int(val_raw or 15)
            delta = num * 60 if unit_raw.startswith("ч") else num
        if any(w in txt.casefold() for w in ("раньше", "назад", "вперёд не", "минус")):
            delta = -abs(delta)
        delta = max(-180, min(240, delta))
        from_hhmm = None
        if from_raw and parse_hhmm(from_raw):
            t = parse_hhmm(from_raw)
            from_hhmm = f"{t.hour:02d}:{t.minute:02d}"
        return {"op": "shift", "delta_minutes": delta, "from_hhmm": from_hhmm}

    m_rep = _NO_BLOCK_REST_RE.search(txt)
    if m_rep:
        raw_target = (m_rep.group(1) or m_rep.group(2) or "").strip()
        target_low = raw_target.casefold()
        t_kind: Optional[str] = None
        if any(w in target_low for w in ("тренир", "спорт", "зарядк")):
            t_kind = "workout"
        elif any(w in target_low for w in ("убор", "быт")):
            t_kind = "chore"
        elif any(w in target_low for w in ("хобб", "досуг")):
            t_kind = "leisure"
        elif "ед" in target_low or "ужин" in target_low or "обед" in target_low:
            t_kind = "meal"
        rep_rest = bool(m_rep.group(1) or m_rep.group(3) or "отдых" in txt.casefold())
        return {
            "op": "replace",
            "target_kind": t_kind,
            "query": raw_target,
            "replace_with_rest": rep_rest,
        }

    m_add = _ADD_BLOCK_CHAT_RE.search(txt)
    if m_add:
        title = re.sub(r"^(?:блок|слот|задачу|дело)\s+", "", m_add.group(1).strip(), flags=re.IGNORECASE).strip()
        hhmm_raw = m_add.group(2).replace(".", ":")
        t = parse_hhmm(hhmm_raw)
        if title and t:
            dur = 60
            if m_add.group(3):
                n = int(m_add.group(3))
                u = (m_add.group(4) or "").lower()
                dur = n * 60 if u.startswith("ч") else n
            dur = max(15, min(240, dur))
            b_kind = "event" if any(w in title.casefold() for w in ("созвон", "встреч", "митинг")) else "task"
            return {
                "op": "add",
                "title": title[:100],
                "start_hhmm": f"{t.hour:02d}:{t.minute:02d}",
                "duration_min": dur,
                "block_kind": b_kind,
            }
    return None


async def shift_blocks_from(
    db,
    user: Dict[str, Any],
    *,
    delta_minutes: int,
    from_hhmm: Optional[str] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Сдвинуть открытые блоки Агента дня начиная с from_hhmm (или с текущего времени)."""
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    now = now_utc or utc_now()
    local_d = local_date_str(now, tz)
    await build_day_schedule(db, user, local_date=local_d, now_utc=now, force_rebuild=False)
    blocks = await repo.list_agent_blocks(db, uid, local_d)
    now_m = _now_local_min(now, tz)
    cutoff_m = _to_min(from_hhmm, now_m) if from_hhmm else max(0, now_m - 10)

    shifted: List[Dict[str, Any]] = []
    for b in blocks:
        if b.get("status") not in {"planned", "in_progress"}:
            continue
        s_m = _to_min(b["start_time"])
        if s_m < cutoff_m:
            continue
        dur = max(10, int(b.get("duration_min") or 30))
        new_s = max(0, min(23 * 60 + 55 - dur, s_m + int(delta_minutes)))
        new_e = min(23 * 60 + 55, new_s + dur)
        upd = await repo.update_agent_block(
            db,
            uid,
            int(b["id"]),
            start_time=_from_min(new_s),
            end_time=_from_min(new_e),
            duration_min=new_e - new_s,
        )
        if upd:
            shifted.append(upd)
    return {"plan_date": local_d, "shifted_count": len(shifted), "blocks": shifted, "delta_minutes": delta_minutes}


async def skip_or_replace_block_by_query(
    db,
    user: Dict[str, Any],
    *,
    target_kind: Optional[str] = None,
    query: str = "",
    replace_with_rest: bool = False,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Пропустить или заменить на отдых подходящий открытый блок расписания."""
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    now = now_utc or utc_now()
    local_d = local_date_str(now, tz)
    await build_day_schedule(db, user, local_date=local_d, now_utc=now, force_rebuild=False)
    blocks = await repo.list_agent_blocks(db, uid, local_d)
    q_low = str(query or "").strip().casefold()

    target: Optional[Dict[str, Any]] = None
    for b in blocks:
        if b.get("status") not in {"planned", "in_progress"}:
            continue
        if target_kind and str(b.get("block_kind") or "") == target_kind:
            target = b
            break
    if target is None and q_low:
        stem = q_low[:5] if len(q_low) >= 5 else q_low
        for b in blocks:
            if b.get("status") not in {"planned", "in_progress"}:
                continue
            if stem and stem in str(b.get("title") or "").casefold():
                target = b
                break
    if not target:
        return {"ok": False, "plan_date": local_d}

    bid = int(target["id"])
    old_title = str(target.get("title") or "Блок")
    if replace_with_rest:
        upd = await repo.update_agent_block(
            db, uid, bid, title="Отдых и восстановление", block_kind="rest"
        )
        return {"ok": True, "mode": "replaced_rest", "old_title": old_title, "block": upd}
    upd = await repo.set_agent_block_status(db, uid, bid, "skipped")
    return {"ok": True, "mode": "skipped", "old_title": old_title, "block": upd}


async def add_quick_block_from_text(
    db,
    user: Dict[str, Any],
    *,
    title: str,
    start_hhmm: str,
    duration_min: int = 60,
    block_kind: str = "task",
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Быстро добавить блок в расписание Агента на сегодня."""
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    now = now_utc or utc_now()
    local_d = local_date_str(now, tz)
    s_m = _to_min(start_hhmm, 18 * 60)
    dur = max(15, min(240, int(duration_min or 60)))
    e_m = min(23 * 60 + 55, s_m + dur)
    blk = await repo.create_agent_block(
        db,
        uid,
        local_d,
        start_time=_from_min(s_m),
        end_time=_from_min(e_m),
        duration_min=e_m - s_m,
        block_kind=block_kind,
        title=title[:100],
        source_type="chat",
    )
    return {"ok": True, "plan_date": local_d, "block": blk}


async def build_evening_review(
    db,
    user: Dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Собрать 1-минутный вечерний ритуал закрытия дня + превью черновика графика на завтра."""
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    now = now_utc or utc_now()
    local_today = local_date_str(now, tz)
    tomorrow_d = (datetime.date.fromisoformat(local_today) + datetime.timedelta(days=1)).isoformat()
    student = is_student_mode(user)

    blocks = await repo.list_agent_blocks(db, uid, local_today)
    done_blocks = [b for b in blocks if b.get("status") == "done"]
    open_blocks = [b for b in blocks if b.get("status") in {"planned", "in_progress"} and b.get("block_kind") != "rest"]

    dp_rows = rows_to_dicts(await repo.list_day_plan_items(db, uid, local_today))
    dp_done = [it for it in dp_rows if it.get("done")]
    dp_open = [it for it in dp_rows if not it.get("done")]

    _, sleep_str, _ = pulse_service.get_effective_schedule(user, local_today)

    # Черновик графика на завтра
    tomorrow_anchor = datetime.datetime.fromisoformat(f"{tomorrow_d}T06:00:00")
    tomorrow_plan = await build_day_schedule(
        db, user, local_date=tomorrow_d, now_utc=tomorrow_anchor, force_rebuild=False
    )
    t_blocks = list(tomorrow_plan.get("blocks") or [])

    lines = [
        f"🌙 <b>Вечернее закрытие дня · {format_date_display(local_today)}</b>",
        f"• Агент дня: закрыто <b>{len(done_blocks)}/{len(blocks)}</b> блоков · План дня: <b>{len(dp_done)}/{len(dp_rows)}</b> дел.",
    ]
    if not student:
        try:
            adv = await fitness_nutrition.get_daily_nutrition_advice(db, user, now_utc=now)
            eaten = adv.get("eaten") or {}
            targs = adv.get("targets") or {}
            lines.append(
                f"• КБЖУ за сегодня: <b>{int(eaten.get('kcal') or 0)}/{int(targs.get('kcal') or 0)} ккал</b> · "
                f"белок {float(eaten.get('protein_g') or 0):.0f}/{int(targs.get('protein_g') or 0)} г"
            )
        except Exception:
            pass

    if dp_open:
        tail_preview = ", ".join(html.escape(str(x.get("title") or "")) for x in dp_open[:3])
        extra = f" и ещё {len(dp_open) - 3}" if len(dp_open) > 3 else ""
        lines.append(f"• Открытые хвосты ({len(dp_open)}): {tail_preview}{extra} — можно перенести в 1 тап на завтра.")
    else:
        lines.append("• Все задачи дня закрыты, хвостов нет 👌")

    if t_blocks:
        lines.append(f"\n🗓 <b>Черновик на завтра ({format_date_display(tomorrow_d)}):</b>")
        for tb in t_blocks[:5]:
            k_icon = KIND_ICONS.get(str(tb.get("block_kind")), "🎯")
            lines.append(f"  <code>{tb['start_time']}–{tb['end_time']}</code> {k_icon} {html.escape(str(tb['title']))}")
        if len(t_blocks) > 5:
            lines.append(f"  … и ещё {len(t_blocks) - 5} блоков в /agent")

    lines.append(f"\n🛏 Ориентир отбоя: <b>{html.escape(sleep_str)}</b>. Спокойного завершения дня!")
    return {
        "local_date": local_today,
        "tomorrow_date": tomorrow_d,
        "done_blocks": len(done_blocks),
        "total_blocks": len(blocks),
        "open_blocks": len(open_blocks),
        "open_tasks_count": len(dp_open),
        "tomorrow_blocks": t_blocks,
        "text_html": "\n".join(lines),
    }
