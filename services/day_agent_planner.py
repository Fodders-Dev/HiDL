"""Планировщик расписания дня: задачи, еда, спорт/хобби, быт и пересборка графика."""

from __future__ import annotations

import datetime
import json
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from llm_client import LLMClient
from services.day_agent_windows import (
    MORNING_ROUTINE_MIN,
    _CLEANING_TASK_RE,
    _ERRAND_TASK_RE,
    _REPAIR_TASK_RE,
    _allocate_window,
    _block_end_rel_min,
    _capitalize_title,
    _free_windows,
    _from_min,
    _infer_task_plan_offline,
    _now_local_min,
    _parse_wellness_meal_targets,
    _round_up_5,
    _sort_and_dedup_open_tasks,
    _sort_blocks_for_day,
    _subtract_interval,
    _task_age_days,
    _to_rel_min,
    hhmm_to_minutes,
)
from utils.profile import get_disabled_pulse_slots, is_module_enabled, is_student_mode
from utils.rows import rows_to_dicts
from utils.time import local_date_str


def _hub():
    import services.day_agent_service as _mod

    return _mod


async def _plan_tasks_with_llm(
    client: LLMClient,
    *,
    wake_str: str,
    sleep_str: str,
    work_floor: int,
    sleep_min: int,
    fixed_events_summary: Sequence[str],
    tasks: Sequence[Dict[str, Any]],
    offline_map: Dict[str, Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """Разобрать задачи через LLM (реалистичные шаги, часы работы, длительность) с жёсткой валидацией."""
    merged = {k: dict(v) for k, v in offline_map.items()}
    if not tasks or not client.is_configured():
        return merged

    tasks_payload = [
        {
            "id": str(t.get("id") or idx),
            "title": str(t.get("title") or ""),
            "age_days": t.get("_age_days", 0),
        }
        for idx, t in enumerate(tasks)
    ]
    sys_prompt = (
        "Ты спокойный и практичный помощник HiDL. Для каждой задачи оцени реалистичный первый шаг, длительность и окно времени.\n"
        "Правила:\n"
        "1. Дела НЕ ставятся на утренние сборы (до work_floor).\n"
        "2. Походы в магазин/почту/отправка посылок/звонки/МФЦ — только в рабочие часы (earliest_hhmm >= '10:00', latest_hhmm <= '20:00').\n"
        "3. Ремонты вроде 'починить ванну/кран', где не куплены материалы, — ставь 15 мин и переформулируй как '<Дело> — шаг 1: осмотр и список покупок'.\n"
        "4. Фразы вроде 'проснуться и прибраться' очищай от 'проснуться и' и ставь сразу после work_floor.\n"
        "5. Верни СТРОГО JSON без Markdown:\n"
        '{"tasks":[{"id":"...","title":"короткое понятное название","duration_min":15,"earliest_hhmm":"09:00","latest_hhmm":"20:00","context_note":"1-2 конкретных первых шага"}]}'
    )
    user_prompt = json.dumps(
        {
            "wake": wake_str,
            "work_floor": _from_min(work_floor),
            "sleep": sleep_str,
            "fixed_events": list(fixed_events_summary[:10]),
            "tasks": tasks_payload,
        },
        ensure_ascii=False,
    )
    try:
        res = await client.complete_json(sys_prompt, user_prompt, temperature=0.2, max_tokens=550, timeout_sec=8.0)
    except Exception:
        return merged
    if not res.ok or not isinstance(res.data, dict) or not isinstance(res.data.get("tasks"), list):
        return merged

    for raw_t in res.data["tasks"]:
        if not isinstance(raw_t, dict):
            continue
        tid = str(raw_t.get("id") or "")
        if tid not in merged:
            continue
        base = merged[tid]
        try:
            dur = max(15, min(60, int(raw_t.get("duration_min") or base["duration_min"])))
        except Exception:
            dur = int(base["duration_min"])
        new_title = str(raw_t.get("title") or "").strip()[:120]
        if new_title:
            # Для ремонтов сохраняем шаг 1 осмотра, чтобы не вернуть слепую 50-мин починку
            if _REPAIR_TASK_RE.search(base["title"]) and not any(
                k in new_title.casefold() for k in ("осмотр", "покуп", "список", "шаг 1", "диагност")
            ):
                dur = min(dur, 20)
            else:
                base["title"] = _capitalize_title(new_title)
        if _REPAIR_TASK_RE.search(base["title"]) and dur > 25:
            dur = 20
        base["duration_min"] = dur

        e_raw = str(raw_t.get("earliest_hhmm") or "").strip()
        l_raw = str(raw_t.get("latest_hhmm") or "").strip()
        llm_min = hhmm_to_minutes(e_raw, base["min_start"]) if e_raw else base["min_start"]
        llm_max = hhmm_to_minutes(l_raw, base["max_end"]) if l_raw else base["max_end"]
        base["min_start"] = max(work_floor, int(base["min_start"]), llm_min)
        base["max_end"] = min(sleep_min - 30, int(base["max_end"]), llm_max)
        if base["max_end"] < base["min_start"] + dur:
            base["max_end"] = min(sleep_min - 30, max(int(base["max_end"]), base["min_start"] + dur))
        base["preferred_start"] = max(base["min_start"], int(base["preferred_start"]))
        note = str(raw_t.get("context_note") or "").strip()[:220]
        if note:
            base["context_note"] = note
    return merged


async def _allocate_meal_blocks(
    db,
    uid: int,
    target_date: str,
    *,
    wake_min: int,
    sleep_min: int,
    active_floor: int,
    work_floor: int,
    kept_source_keys: set[tuple[str, str]],
    kept_titles_cf: set[str],
    slots: List[Tuple[int, int]],
    planned_drafts: List[Dict[str, Any]],
    disabled_slots: set[str] | Tuple[str, ...] = (),
    already_eaten_slots: set[str] | Tuple[str, ...] = (),
    wellness: Optional[Dict[str, Any]] = None,
) -> List[Tuple[int, int]]:
    hub = _hub()
    if wellness is None:
        wellness = await hub.repo.get_wellness(db, uid)
    raw_meal_rows = rows_to_dicts(await hub.repo.list_meal_plans_range(db, uid, target_date, target_date))
    viewer_profile = str((wellness or {}).get("meal_profile") or "").strip().lower() or None
    meal_rows = await hub.kitchen_ai.filter_meal_plan_rows_for_user(
        db, uid, raw_meal_rows, profile=viewer_profile
    )
    meals_by_slot = {str(r.get("meal_slot") or ""): r for r in meal_rows}
    meal_targets = _parse_wellness_meal_targets(wellness)
    eff_floor = max(active_floor, work_floor)
    disabled_set = {str(s).strip().lower() for s in disabled_slots if s}
    eaten_set = {str(s).strip().lower() for s in already_eaten_slots if s}

    default_bf = max(wake_min + 15, min(9 * 60, wake_min + 90))
    breakfast_ideal = meal_targets.get("breakfast", default_bf)
    lunch_ideal = meal_targets.get("lunch", 13 * 60 + 30)
    dinner_max = min(sleep_min - 45, 22 * 60)
    default_dinner = min(max(17 * 60 + 30, dinner_max - 40), max(17 * 60 + 30, sleep_min - 90))
    dinner_ideal = meal_targets.get("dinner", default_dinner)

    # (slot_key, label, ideal_start, window_min, window_max, duration)
    meal_specs = [
        ("breakfast", "Завтрак", breakfast_ideal, wake_min + 15, min(11 * 60 + 30, sleep_min - 180), 25),
        ("lunch", "Обед", lunch_ideal, max(wake_min + 90, 12 * 60), min(16 * 60 + 30, sleep_min - 120), 35),
        ("dinner", "Ужин", dinner_ideal, 17 * 60 + 30, dinner_max, 40),
    ]
    for slot_key, default_name, ideal_m, win_min, win_max, dur in meal_specs:
        if slot_key in disabled_set or slot_key in eaten_set:
            continue
        min_s = max(eff_floor, win_min)
        if win_max < min_s + dur:
            continue
        pref_m = max(min_s, min(ideal_m, win_max - dur))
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
        alloc = _allocate_window(
            slots,
            dur,
            preferred_start=pref_m,
            min_start=min_s,
            max_end=win_max,
        )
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
    work_floor: int,
    kept_blocks: Sequence[Dict[str, Any]],
    slots: List[Tuple[int, int]],
    planned_drafts: List[Dict[str, Any]],
    fixed_event_starts: Sequence[int] = (),
    include_workout: bool = True,
) -> List[Tuple[int, int]]:
    hub = _hub()
    kept_kinds = {str(b.get("block_kind")) for b in kept_blocks}
    eff_floor = max(active_floor, work_floor)

    # Вечерний отдых / восстановление (гарантируем перед сном)
    rest_dur = min(30, int(profile.get("rest_block_min") or 20))
    if "rest" not in kept_kinds:
        alloc_rest = _allocate_window(
            slots,
            rest_dur,
            preferred_start=sleep_min - rest_dur - 15,
            min_start=eff_floor,
            prefer_late=True,
        )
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

    # Спорт и движение (если сегодня ещё не было тренировки и до сна ещё достаточно времени)
    workouts_today = await hub.repo.list_workout_logs(db, uid, limit=5, since_date=target_date) if include_workout else []
    workout_max_end = min(sleep_min - 90, 21 * 60 + 30)
    if (
        include_workout
        and not workouts_today
        and "workout" not in kept_kinds
        and eff_floor + 15 <= workout_max_end
    ):
        pace = str(profile.get("pace") or "balanced")
        w_dur = 20 if pace == "calm" else 30
        if workout_max_end - eff_floor < w_dur:
            w_dur = 15
        w_title = "Короткая разминка 15м" if (pace == "calm" or w_dur == 15) else "Домашняя тренировка / прогулка 30м"
        pref_w = max(eff_floor, min(workout_max_end - w_dur, 17 * 60 + 30))

        workout_slots = list(slots)
        for ev_s in fixed_event_starts:
            buf_s = max(eff_floor, int(ev_s) - 15)
            if buf_s < int(ev_s):
                workout_slots = _subtract_interval(workout_slots, buf_s, int(ev_s))

        alloc_w = _allocate_window(
            workout_slots,
            w_dur,
            preferred_start=pref_w,
            min_start=eff_floor,
            max_end=workout_max_end,
        )
        if not alloc_w and w_dur > 15:
            alloc_w = _allocate_window(
                workout_slots, 15, preferred_start=pref_w, min_start=eff_floor, max_end=workout_max_end
            )
        if alloc_w:
            s_m, e_m = alloc_w[0], alloc_w[1]
            slots = _subtract_interval(slots, s_m, e_m)
        else:
            alloc_w = _allocate_window(
                slots,
                w_dur,
                preferred_start=pref_w,
                min_start=eff_floor,
                max_end=workout_max_end,
            )
            if not alloc_w:
                alloc_w = _allocate_window(
                    slots, 15, min_start=eff_floor, max_end=workout_max_end
                )
            if alloc_w:
                s_m, e_m, slots = alloc_w

        if alloc_w:
            s_m, e_m = alloc_w[0], alloc_w[1]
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

    # Хобби и досуг (только если до сна ещё есть окно >= 60 мин; ночью не предлагаем прогулку)
    hobbies = list(profile.get("hobbies") or ["чтение", "прогулка", "музыка"])
    hobby_idx = datetime.date.fromisoformat(target_date).toordinal() % len(hobbies)
    hobby_name = str(hobbies[hobby_idx] or "чтение")
    if eff_floor >= 21 * 60 and any(w in hobby_name.casefold() for w in ("прогул", "бег", "велосип")):
        calm_indoor = [h for h in hobbies if not any(w in str(h).casefold() for w in ("прогул", "бег", "велосип"))]
        hobby_name = str(calm_indoor[0]) if calm_indoor else "чтение"
    leisure_max_end = sleep_min - 20
    if "leisure" not in kept_kinds and eff_floor <= sleep_min - 60:
        leisure_dur = 45 if str(profile.get("pace")) != "intense" else 30
        alloc_l = _allocate_window(
            slots,
            leisure_dur,
            preferred_start=max(eff_floor, min(sleep_min - 90, 20 * 60 + 15)),
            min_start=eff_floor,
            max_end=leisure_max_end,
        )
        if not alloc_l:
            alloc_l = _allocate_window(
                slots, 25, min_start=eff_floor, max_end=leisure_max_end, prefer_late=True
            )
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


def _needs_schedule_auto_sync(
    existing: Sequence[Dict[str, Any]],
    open_tasks: Sequence[Dict[str, Any]],
    *,
    target_date: str,
    student: bool,
    pace: str,
) -> bool:
    """Проверить, устарели ли кэшированные `planned`-блоки относительно Плана дня и режима."""
    open_ids = {str(t.get("id") or "") for t in open_tasks if t.get("id") is not None}
    planned_task_ids: set[str] = set()
    kept_or_planned_task_ids: set[str] = set()

    for b in existing:
        st_type = str(b.get("source_type") or "")
        st_id = str(b.get("source_id") or "")
        status = str(b.get("status") or "planned")
        if st_type == "focus_prompt" and not student and status == "planned":
            return True
        if st_type == "day_plan_item" and st_id:
            kept_or_planned_task_ids.add(st_id)
            if status == "planned":
                planned_task_ids.add(st_id)
                if st_id not in open_ids:
                    return True

    task_limit = 2 if pace == "calm" else (4 if pace == "intense" else 3)
    cur_task_blocks = sum(
        1 for b in existing if b.get("source_type") == "day_plan_item" or (student and b.get("block_kind") == "task")
    )
    if cur_task_blocks < task_limit:
        for t in open_tasks:
            tid = str(t.get("id") or "")
            if not tid or tid in kept_or_planned_task_ids:
                continue
            if t.get("is_important") or _task_age_days(t, target_date) <= 2:
                return True
    return False


async def invalidate_planned_day_blocks(db, user_id: int, plan_date: str) -> int:
    """Сбросить незакрытые `planned`-блоки дня при изменении задач, чтобы /agent пересобрал график."""
    return await _hub().repo.delete_planned_agent_blocks(db, int(user_id), str(plan_date))


async def sync_removed_day_plan_item(db, user_id: int, item_id: int, plan_date: str) -> int:
    """Убрать удалённую/отменённую задачу из Агента дня и сбросить `planned`-блоки на дату."""
    hub = _hub()
    removed = await hub.repo.delete_planned_agent_blocks_by_source(
        db, int(user_id), str(plan_date), "day_plan_item", str(item_id)
    )
    invalidated = await hub.repo.delete_planned_agent_blocks(db, int(user_id), str(plan_date))
    return removed + invalidated


async def _allocate_plan_and_chore_blocks(
    db,
    uid: int,
    target_date: str,
    *,
    today_str: str,
    wake_str: str,
    sleep_str: str,
    wake_min: int,
    sleep_min: int,
    student: bool,
    profile: Dict[str, Any],
    active_floor: int,
    work_floor: int,
    kept_blocks: Sequence[Dict[str, Any]],
    kept_source_keys: set[tuple[str, str]],
    fixed_events_summary: Sequence[str],
    slots: List[Tuple[int, int]],
    planned_drafts: List[Dict[str, Any]],
    preview_extra_tasks: Optional[Sequence[Dict[str, Any]]] = None,
    use_llm: bool = True,
    llm_client_instance: Optional[LLMClient] = None,
    include_chores: bool = True,
) -> List[Tuple[int, int]]:
    hub = _hub()
    # Подтягиваем просроченные дела ТОЛЬКО для сегодня/прошлого — никогда не крадём дела в будущий черновик!
    if target_date <= today_str:
        await hub.repo.sync_overdue_day_plan_items(db, uid, target_date)
    plan_items = rows_to_dicts(await hub.repo.list_day_plan_items(db, uid, target_date))
    if target_date > today_str and preview_extra_tasks:
        seen_ids = {int(p.get("id") or 0) for p in plan_items if p.get("id")}
        seen_titles = {str(p.get("title") or "").strip().casefold() for p in plan_items}
        for extra in preview_extra_tasks:
            ex_d = dict(extra)
            eid = int(ex_d.get("id") or 0)
            et = str(ex_d.get("title") or "").strip().casefold()
            if (eid and eid in seen_ids) or (et and et in seen_titles):
                continue
            if eid:
                seen_ids.add(eid)
            if et:
                seen_titles.add(et)
            plan_items.append(ex_d)

    open_raw = [p for p in plan_items if not p.get("done")]
    kept_has_cleaning = any(
        _CLEANING_TASK_RE.search(str(b.get("title") or ""))
        for b in kept_blocks
        if b.get("block_kind") in {"task", "chore"}
    )
    open_tasks = _sort_and_dedup_open_tasks(
        open_raw, target_date, initial_has_cleaning=kept_has_cleaning
    )

    pace = str(profile.get("pace") or "balanced")
    focus_dur = 40 if pace == "calm" else (60 if pace == "intense" else int(profile.get("focus_block_min") or 50))
    task_limit = 2 if pace == "calm" else (4 if pace == "intense" else 3)
    eff_floor = max(active_floor, work_floor)
    if sleep_min - eff_floor < 60:
        return slots
    total_free_min = sum(max(0, b - max(a, eff_floor)) for a, b in slots if b > eff_floor)
    if total_free_min >= 20:
        task_limit = min(task_limit, max(1, total_free_min // 65))
    else:
        task_limit = 0

    candidates: List[Dict[str, Any]] = []
    for item in open_tasks:
        if len(candidates) >= task_limit:
            break
        iid = str(item.get("id") or "")
        if ("day_plan_item", iid) in kept_source_keys:
            continue
        item_copy = dict(item)
        item_copy["_age_days"] = _task_age_days(item, target_date)
        candidates.append(item_copy)

    offline_plans: Dict[str, Dict[str, Any]] = {}
    for idx, item in enumerate(candidates):
        key = str(item.get("id") or idx)
        offline_plans[key] = _infer_task_plan_offline(
            item,
            wake_min=wake_min,
            work_floor=work_floor,
            sleep_min=sleep_min,
            focus_dur=focus_dur,
        )

    final_plans = offline_plans
    client = llm_client_instance or hub.default_llm_client
    if use_llm and candidates and client.is_configured():
        final_plans = await _plan_tasks_with_llm(
            client,
            wake_str=wake_str,
            sleep_str=sleep_str,
            work_floor=work_floor,
            sleep_min=sleep_min,
            fixed_events_summary=fixed_events_summary,
            tasks=candidates,
            offline_map=offline_plans,
        )

    eff_floor = max(active_floor, work_floor)
    placed_tasks = 0
    placed_cleaning = kept_has_cleaning
    for idx, item in enumerate(candidates):
        iid = str(item.get("id") or "")
        key = iid or str(idx)
        spec = final_plans.get(key) or _infer_task_plan_offline(
            item, wake_min=wake_min, work_floor=eff_floor, sleep_min=sleep_min, focus_dur=focus_dur
        )
        dur = max(15, min(60, int(spec.get("duration_min") or focus_dur)))
        min_s = max(eff_floor, int(spec.get("min_start") or eff_floor))
        pref_s = max(min_s, int(spec.get("preferred_start") or min_s))
        is_errand = bool(_ERRAND_TASK_RE.search(str(item.get("title") or "")))
        max_e = spec.get("max_end")
        if max_e is not None:
            max_e = min(sleep_min - 25, int(max_e))
            if max_e < min_s + 15:
                if is_errand:
                    continue
                max_e = None

        alloc_t = _allocate_window(slots, dur, preferred_start=pref_s, min_start=min_s, max_end=max_e)
        if not alloc_t and max_e is not None:
            alloc_t = _allocate_window(slots, min(dur, 25), preferred_start=pref_s, min_start=min_s, max_end=max_e)
        if not alloc_t and not is_errand:
            alloc_t = _allocate_window(slots, min(dur, 25), min_start=min_s, max_end=max_e)
        if not alloc_t:
            continue

        s_m, e_m, slots = alloc_t
        note = str(spec.get("context_note") or "").strip()
        block_title = str(spec.get("title") or item.get("title") or "Дело из плана").strip()
        if spec.get("is_cleaning") or _CLEANING_TASK_RE.search(block_title):
            placed_cleaning = True
        draft: Dict[str, Any] = {
            "start_time": _from_min(s_m),
            "end_time": _from_min(e_m),
            "duration_min": e_m - s_m,
            "block_kind": "task",
            "title": block_title,
            "source_type": "day_plan_item",
            "source_id": iid,
        }
        if note:
            draft["playbook"] = {"context_note": note}
        planned_drafts.append(draft)
        placed_tasks += 1

    # Пустой фокус-блок ставим ТОЛЬКО в режиме student; взрослому без задач выдуманный «Фокус-блок» не нужен
    if student and placed_tasks == 0 and not any(b.get("block_kind") == "task" for b in kept_blocks):
        st_min = max(eff_floor, 9 * 60)
        alloc_f = _allocate_window(slots, min(45, focus_dur), min_start=st_min)
        if not alloc_f:
            alloc_f = _allocate_window(slots, min(45, focus_dur), min_start=eff_floor)
        if alloc_f:
            s_m, e_m, slots = alloc_f
            planned_drafts.append(
                {
                    "start_time": _from_min(s_m),
                    "end_time": _from_min(e_m),
                    "duration_min": e_m - s_m,
                    "block_kind": "task",
                    "title": "Фокус-сессия: учёба и задания Desk",
                    "source_type": "desk",
                    "source_id": "",
                }
            )

    # Бытовое регулярное дело (не дублируем, если в плане уже есть уборка, и не ставим на поздний вечер)
    chore_max_end = min(sleep_min - 60, 21 * 60)
    chore_min = max(eff_floor, 9 * 60)
    if (
        include_chores
        and not student
        and not placed_cleaning
        and not any(b.get("block_kind") == "chore" for b in kept_blocks)
        and chore_min + 20 <= chore_max_end
    ):
        await hub.repo.ensure_regular_tasks(db, uid, target_date)
        reg_due = await hub.repo.list_regular_tasks(db, uid, due_only=True, local_date=target_date, due_in_days=1)
        for rt in reg_due[:1]:
            rid = str(rt.get("id") or "")
            if ("regular_task", rid) in kept_source_keys:
                continue
            alloc_c = _allocate_window(slots, 20, preferred_start=chore_min, min_start=chore_min, max_end=chore_max_end)
            if not alloc_c:
                alloc_c = _allocate_window(slots, 20, min_start=eff_floor, max_end=chore_max_end)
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
    preview_extra_tasks: Optional[Sequence[Dict[str, Any]]] = None,
    use_llm: bool = True,
    llm_client_instance: Optional[LLMClient] = None,
    replan_from_now: bool = False,
    include_meal_anchors: bool = False,
) -> Dict[str, Any]:
    """Собрать или вернуть актуальный тайм-блокированный график дня пользователя."""
    hub = _hub()
    user = dict(user)
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    now = now_utc or hub.utc_now()
    today_str = local_date_str(now, tz)
    target_date = str(local_date or today_str)
    student = is_student_mode(user)
    if replan_from_now:
        force_rebuild = True
        preserve_done = True

    wake_str, sleep_str, _ = hub.pulse_service.get_effective_schedule(user, target_date)
    wake_min = hhmm_to_minutes(wake_str, 8 * 60)
    sleep_min = hhmm_to_minutes(sleep_str, 23 * 60)
    if sleep_min <= wake_min:
        sleep_min += 24 * 60

    profile = await hub.repo.get_or_create_agent_profile(db, uid)
    existing = await hub.repo.list_agent_blocks(db, uid, target_date)
    if existing and not force_rebuild:
        if target_date <= today_str:
            await hub.repo.sync_overdue_day_plan_items(db, uid, target_date)
        cur_items = rows_to_dicts(await hub.repo.list_day_plan_items(db, uid, target_date))
        if target_date > today_str and preview_extra_tasks:
            seen_ids = {int(p.get("id") or 0) for p in cur_items if p.get("id")}
            for extra in preview_extra_tasks:
                ex_d = dict(extra)
                if not ex_d.get("id") or int(ex_d["id"]) not in seen_ids:
                    cur_items.append(ex_d)
        cur_open = [p for p in cur_items if not p.get("done")]
        if not hub._needs_schedule_auto_sync(
            existing,
            cur_open,
            target_date=target_date,
            student=student,
            pace=str(profile.get("pace") or "balanced"),
        ):
            return {
                "plan_date": target_date,
                "profile": profile,
                "blocks": _sort_blocks_for_day(existing, wake_min, sleep_min),
                "rebuilt": False,
            }
        force_rebuild = True
        preserve_done = True

    now_min = _now_local_min(now, tz) if target_date == today_str else wake_min
    active_floor = (
        max(wake_min, _round_up_5(now_min))
        if (target_date == today_str and (replan_from_now or (force_rebuild and preserve_done)))
        else wake_min
    )
    if not replan_from_now and sleep_min - active_floor < 45:
        active_floor = max(wake_min, sleep_min - 90)

    work_floor = max(active_floor, wake_min + MORNING_ROUTINE_MIN)
    if not replan_from_now and sleep_min - work_floor < 45:
        work_floor = max(active_floor, sleep_min - 45)

    kept_blocks: List[Dict[str, Any]] = []
    preserved_planned_custom: List[Dict[str, Any]] = []
    if preserve_done:
        for b in existing:
            if b.get("status") in {"done", "in_progress"}:
                kept_blocks.append(b)
            elif b.get("status") == "planned" and str(b.get("source_type") or "") in {
                "culture_pick",
                "manual",
                "chat",
            }:
                if (
                    not replan_from_now
                    or _block_end_rel_min(b, wake_min, sleep_min) > active_floor
                ):
                    kept_blocks.append(b)
                    preserved_planned_custom.append(
                        {
                            "start_time": str(b.get("start_time") or ""),
                            "end_time": str(b.get("end_time") or ""),
                            "duration_min": int(b.get("duration_min") or 30),
                            "block_kind": str(b.get("block_kind") or "task"),
                            "title": str(b.get("title") or "Блок"),
                            "source_type": str(b.get("source_type") or "manual"),
                            "source_id": str(b.get("source_id") or ""),
                            "playbook": dict(b.get("playbook") or {}),
                        }
                    )

    kept_source_keys = {
        (str(b.get("source_type") or ""), str(b.get("source_id") or ""))
        for b in kept_blocks
        if b.get("source_type") or b.get("source_id")
    }
    kept_titles_cf = {str(b.get("title") or "").strip().casefold() for b in kept_blocks}

    unified_events = await hub.calendar_service.get_unified_events_for_date(db, uid, target_date)
    sched_blocks = rows_to_dicts(await hub.repo.list_schedule_blocks(db, uid))
    weekday = datetime.date.fromisoformat(target_date).weekday()

    fixed_drafts, busy_intervals = hub._collect_fixed_events_and_blocks(
        sched_blocks,
        unified_events,
        weekday=weekday,
        kept_blocks=kept_blocks,
        kept_titles_cf=kept_titles_cf,
        wake_min=wake_min,
        sleep_min=sleep_min,
    )

    slots = _free_windows(active_floor, sleep_min, busy_intervals)
    if replan_from_now:
        fixed_drafts = [
            d
            for d in fixed_drafts
            if _block_end_rel_min(d, wake_min, sleep_min) > active_floor
        ]
    planned_drafts: List[Dict[str, Any]] = list(fixed_drafts) + list(preserved_planned_custom)

    # Утренний буфер сборов (подъём, умыться, зубы) — дела не лезут поверх пробуждения
    kept_kinds = {str(b.get("block_kind") or "") for b in kept_blocks}
    if "routine" not in kept_kinds and active_floor <= wake_min + 20 and sleep_min - wake_min >= 90:
        alloc_r = _allocate_window(
            slots,
            MORNING_ROUTINE_MIN,
            preferred_start=wake_min,
            min_start=wake_min,
            max_end=wake_min + MORNING_ROUTINE_MIN + 20,
        )
        if not alloc_r:
            alloc_r = _allocate_window(
                slots, 25, preferred_start=wake_min, min_start=wake_min, max_end=wake_min + MORNING_ROUTINE_MIN
            )
        if alloc_r:
            s_r, e_r, slots = alloc_r
            work_floor = max(work_floor, e_r)
            planned_drafts.append(
                {
                    "start_time": _from_min(s_r),
                    "end_time": _from_min(e_r),
                    "duration_min": e_r - s_r,
                    "block_kind": "routine",
                    "title": "Подъём, умыться и спокойно проснуться",
                    "source_type": "morning_routine",
                    "source_id": "",
                    "playbook": {
                        "context_note": f"Без спешки умойся, почисти зубы, выпей воды и соберись — дела начнутся после {_from_min(e_r)}."
                    },
                }
            )

    style = str(profile.get("schedule_style") or "timeline")
    mod_kitchen = is_module_enabled(user, "kitchen")
    mod_home = is_module_enabled(user, "home")
    mod_wellness = is_module_enabled(user, "wellness")

    async def _collect_eaten_meal_slots() -> set[str]:
        eaten_slots: set[str] = set()
        if target_date <= today_str:
            for ml in await hub.repo.list_meal_logs(db, uid, target_date):
                mslot = str(ml.get("meal_slot") or "").strip().lower()
                if mslot in {"breakfast", "lunch", "dinner"}:
                    eaten_slots.add(mslot)
            for chk in await hub.repo.list_pulse_checkins_for_date(db, uid, target_date):
                cslot = str(chk.get("slot_key") or "").strip().lower()
                if cslot in {"breakfast", "lunch", "dinner"} and str(chk.get("status") or "") == "done":
                    eaten_slots.add(cslot)
        return eaten_slots

    if style == "anchors":
        if include_meal_anchors and not student and mod_kitchen:
            disabled_slots = get_disabled_pulse_slots(user)
            eaten_slots = await _collect_eaten_meal_slots()
            slots = await hub._allocate_meal_blocks(
                db,
                uid,
                target_date,
                wake_min=wake_min,
                sleep_min=sleep_min,
                active_floor=active_floor,
                work_floor=work_floor,
                kept_source_keys=kept_source_keys,
                kept_titles_cf=kept_titles_cf,
                slots=slots,
                planned_drafts=planned_drafts,
                disabled_slots=disabled_slots,
                already_eaten_slots=eaten_slots,
            )
        fixed_summary = [f"{b['start_time']}–{b['end_time']} {b['title']}" for b in fixed_drafts]
        await hub._allocate_plan_and_chore_blocks(
            db,
            uid,
            target_date,
            today_str=today_str,
            wake_str=wake_str,
            sleep_str=sleep_str,
            wake_min=wake_min,
            sleep_min=sleep_min,
            student=student,
            profile=profile,
            active_floor=active_floor,
            work_floor=work_floor,
            kept_blocks=kept_blocks,
            kept_source_keys=kept_source_keys,
            fixed_events_summary=fixed_summary,
            slots=slots,
            planned_drafts=planned_drafts,
            preview_extra_tasks=preview_extra_tasks,
            use_llm=use_llm,
            llm_client_instance=llm_client_instance,
            include_chores=False,
        )
    else:
        if not student and mod_kitchen:
            disabled_slots = get_disabled_pulse_slots(user)
            eaten_slots = await _collect_eaten_meal_slots()
            slots = await hub._allocate_meal_blocks(
                db,
                uid,
                target_date,
                wake_min=wake_min,
                sleep_min=sleep_min,
                active_floor=active_floor,
                work_floor=work_floor,
                kept_source_keys=kept_source_keys,
                kept_titles_cf=kept_titles_cf,
                slots=slots,
                planned_drafts=planned_drafts,
                disabled_slots=disabled_slots,
                already_eaten_slots=eaten_slots,
            )

        fixed_event_starts = [
            _to_rel_min(d.get("start_time"), wake_min, sleep_min, 0)
            for d in [*fixed_drafts, *[b for b in kept_blocks if b.get("block_kind") == "event"]]
            if d.get("start_time")
        ]
        slots = await hub._allocate_wellness_and_hobby_blocks(
            db,
            uid,
            target_date,
            profile=profile,
            sleep_min=sleep_min,
            active_floor=active_floor,
            work_floor=work_floor,
            kept_blocks=kept_blocks,
            slots=slots,
            planned_drafts=planned_drafts,
            fixed_event_starts=fixed_event_starts,
            include_workout=mod_wellness,
        )

        fixed_summary = [f"{b['start_time']}–{b['end_time']} {b['title']}" for b in fixed_drafts]
        await hub._allocate_plan_and_chore_blocks(
            db,
            uid,
            target_date,
            today_str=today_str,
            wake_str=wake_str,
            sleep_str=sleep_str,
            wake_min=wake_min,
            sleep_min=sleep_min,
            student=student,
            profile=profile,
            active_floor=active_floor,
            work_floor=work_floor,
            kept_blocks=kept_blocks,
            kept_source_keys=kept_source_keys,
            fixed_events_summary=fixed_summary,
            slots=slots,
            planned_drafts=planned_drafts,
            preview_extra_tasks=preview_extra_tasks,
            use_llm=use_llm,
            llm_client_instance=llm_client_instance,
            include_chores=(not student and mod_home),
        )

    planned_drafts.sort(
        key=lambda b: (
            _to_rel_min(b["start_time"], wake_min, sleep_min, 0),
            _to_rel_min(b["end_time"], wake_min, sleep_min, 0),
        )
    )
    for idx, d in enumerate(planned_drafts):
        d["sort_order"] = idx

    all_blocks = await hub.repo.replace_planned_agent_blocks(db, uid, target_date, planned_drafts)
    return {
        "plan_date": target_date,
        "profile": profile,
        "blocks": _sort_blocks_for_day(all_blocks, wake_min, sleep_min),
        "rebuilt": True,
    }
