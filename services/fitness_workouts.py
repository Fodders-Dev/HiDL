"""Анти-лень фитнес, генератор персональных домашних тренировок и фиксация выполнения HiDL."""

from __future__ import annotations

import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from services import coach_knowledge, karma_service
from services.nutrition_catalog import (
    _EQUIPMENT_MAP,
    FOCUS_LABELS,
    format_equipment_labels,
    get_coach_directive,
)

if TYPE_CHECKING:
    from llm_client import LLMClient


def _hub():
    import services.fitness_nutrition as _mod
    return _mod


_LAZY_WORKOUTS_BY_GEAR: Dict[str, List[Dict[str, Any]]] = {
    "dumbbells": [
        {
            "title": "Микро-старт 4 мин с гантелями",
            "focus_area": "full_body",
            "duration_min": 4,
            "equipment_used": "гантели",
            "kcal_burned": 28,
            "steps": [
                "Возьми комфортные гантели и включи 1 любимый трек.",
                "Присед-кубок (гантель у груди) — 10 спокойных повторов.",
                "Тяга гантели к поясу в наклоне — по 10 каждой рукой.",
                "Жим вверх сидя или стоя — 10 раз в удобном темпе.",
            ],
        },
        {
            "title": "Разгон верха с гантелями за 4 мин",
            "focus_area": "upper",
            "duration_min": 4,
            "equipment_used": "гантели",
            "kcal_burned": 25,
            "steps": [
                "Круги плечами 20 секунд (без веса).",
                "Подъём гантелей на бицепс — 12 раз без рывков.",
                "Разведение рук с лёгким весом или полуприсед + мах — 12 раз.",
            ],
        },
    ],
    "pullup_bar": [
        {
            "title": "Турник-лайт: спина и плечи за 3 мин",
            "focus_area": "upper",
            "duration_min": 3,
            "equipment_used": "турник / брусья",
            "kcal_burned": 22,
            "steps": [
                "Спокойный пассивный вис на турнике — 2 подхода по 20–30 сек (расправляем спину).",
                "Австралийские подтягивания или тяга резинки/негативное опускание — 4–6 раз.",
                "Встряхни руки и потянись вверх — уже молодец.",
            ],
        },
    ],
    "bands": [
        {
            "title": "Резинка + осанка за 4 мин",
            "focus_area": "upper",
            "duration_min": 4,
            "equipment_used": "резинки",
            "kcal_burned": 22,
            "steps": [
                "Растягивание резинки перед грудью — 15 спокойных раз.",
                "Присед с резинкой над коленями (или без) — 12 раз.",
                "Потягивания вверх и выдох — 20 секунд.",
            ],
        },
    ],
    "mat": [
        {
            "title": "На коврике без напряжения — 4 мин",
            "focus_area": "core",
            "duration_min": 4,
            "equipment_used": "коврик",
            "kcal_burned": 20,
            "steps": [
                "Кошка-корова для спины — 8 медленных движений.",
                "Ягодичный мостик на полу — 12 раз.",
                "Планка на локтях (или с колен) — всего 25 секунд.",
            ],
        },
    ],
    "cardio": [
        {
            "title": "5 минут лёгкого шага / педалей под подкаст",
            "focus_area": "cardio",
            "duration_min": 5,
            "equipment_used": "дорожка / велотренажёр",
            "kcal_burned": 35,
            "steps": [
                "Включи любимый ролик или трек.",
                "Пройдись или покрути педали 5 минут в совсем лёгком темпе (не запыхиваясь).",
            ],
        },
    ],
    "bodyweight": [
        {
            "title": "Анти-лень 3 минуты около дивана",
            "focus_area": "full_body",
            "duration_min": 3,
            "equipment_used": "свой вес",
            "kcal_burned": 20,
            "steps": [
                "Потянись вверх и сделай 5 кругов плечами.",
                "10 спокойных приседов до комфортной глубины.",
                "8–10 отжиманий от стола или стены (даже 5 — уже победа).",
            ],
        },
    ],
}


def build_lazy_start_workout(
    equipment: List[str],
    *,
    recent_focus_areas: Optional[List[str]] = None,
    variation: int = 0,
) -> Dict[str, Any]:
    """Собрать 3–5 минутный микро-старт с нулевым психологическим барьером под инвентарь."""
    pool: List[Dict[str, Any]] = []
    for key in equipment or []:
        pool.extend(_LAZY_WORKOUTS_BY_GEAR.get(key, []))
    if not pool:
        pool.extend(_LAZY_WORKOUTS_BY_GEAR["bodyweight"])
    elif len(pool) == 1:
        pool.extend(_LAZY_WORKOUTS_BY_GEAR["bodyweight"])

    recent = set(recent_focus_areas or [])
    fresh = [w for w in pool if w["focus_area"] not in recent]
    ordered = fresh + [w for w in pool if w["focus_area"] in recent] if fresh else pool
    picked = dict(ordered[int(variation) % len(ordered)])
    picked["intensity"] = "lazy"
    picked["deal_text"] = (
        "Честный договор: сделай только эти несколько минут. "
        "Не зайдёт — сразу жмёшь «Готово» и забираешь карму; захочется ещё — добавишь 10 мин."
    )
    return picked


def _build_offline_workout(
    equipment: List[str], *, duration_min: int = 15, focus_area: str = "full_body"
) -> Dict[str, Any]:
    eq_set = set(equipment or [])
    dur = max(5, min(60, int(duration_min or 15)))
    rounds = 2 if dur <= 12 else (3 if dur <= 22 else 4)
    has_db = "dumbbells" in eq_set
    has_bar = "pullup_bar" in eq_set
    has_bands = "bands" in eq_set
    has_cardio = "cardio" in eq_set
    has_mat = "mat" in eq_set

    eq_used_parts = [
        _EQUIPMENT_MAP[k][1].split(" (")[0]
        for k in equipment
        if k in _EQUIPMENT_MAP and k != "smart_scales"
    ]
    eq_used = ", ".join(eq_used_parts[:4]) if eq_used_parts else "свой вес"

    steps = ["Разминка 2–3 мин: шея, плечи, таз, колени, мягкое дыхание."]
    if focus_area == "upper":
        steps.append(f"Сделай {rounds} круга (отдых 45–60 сек между упражнениями):")
        if has_bar:
            steps.append("Подтягивания (или австралийские / с резинкой) — 4–8 раз.")
        elif has_db:
            steps.append("Тяга гантелей в наклоне к поясу — 12 раз.")
        elif has_bands:
            steps.append("Тяга резинки к груди/поясу — 15 раз.")
        else:
            steps.append("Отжимания от стола или пола — 8–12 раз.")
        if has_db:
            steps.append("Жим гантелей вверх стоя/сидя — 10–12 раз.")
            steps.append("Отжимания (от пола или колен) — 8–12 раз.")
        else:
            steps.append("Отжимания от пола/опоры — 8–12 раз.")
        if has_mat or True:
            steps.append("Планка на локтях — 30 сек.")
    elif focus_area == "lower":
        steps.append(f"Сделай {rounds} круга без спешки:")
        steps.append(
            "Приседания с гантелями у груди — 12 раз." if has_db else "Приседания — 15 раз."
        )
        steps.append(
            "Румынская тяга с гантелями (ровная спина) — 12 раз."
            if has_db
            else "Ягодичный мостик на полу — 15 раз."
        )
        steps.append(
            "Боковые шаги или махи с резинкой — по 12 на ногу."
            if has_bands
            else "Обратные выпады (или зашагивания) — 10–12 суммарно."
        )
        steps.append("Велосипед или скручивания на коврике — 30 сек.")
    elif focus_area == "core":
        steps.append(f"Сделай {rounds} круга на кор и осанку:")
        steps.append("Мёртвый жук на коврике (медленно) — 10–12 раз.")
        steps.append("Ягодичный мостик с паузой 2 сек наверху — 12–15 раз.")
        steps.append("Боковая планка — по 20–25 сек на сторону.")
        steps.append("Лодочка на животе (спина) — 12 раз.")
    elif focus_area == "cardio" and has_cardio:
        steps = [
            "3 минуты плавного разогрева на тренажёре.",
            f"Основная часть {max(5, dur - 5)} минут: чередуй 2 мин спокойного темпа и 1 мин чуть быстрее.",
            "2 минуты заминки и стакан воды.",
        ]
    else:
        steps.append(f"Сделай {rounds} круга (отдых между кругами ~90 сек):")
        steps.append(
            "Гоблет-присед с гантелью — 12 раз." if has_db else "Приседания — 12–15 раз."
        )
        steps.append("Отжимания (от стола или пола) — 8–12 раз.")
        if has_bar:
            steps.append("Подтягивания или вис со сведением лопаток — 5–8 раз.")
        elif has_db:
            steps.append("Тяга гантелей в наклоне — 12 раз.")
        elif has_bands:
            steps.append("Тяга резинки на спину — 15 раз.")
        steps.append("Планка — 30–40 сек.")
        if has_cardio and dur >= 20:
            steps.append("В финале — 5–7 минут спокойного кардио на тренажёре.")
    steps.append("Заминка 2 мин: потяни плечи, спину и ноги, выпей воды.")

    kcal_burned = int(round(dur * (6.2 if (has_db or has_bar or has_cardio) else 5.2)))
    label = FOCUS_LABELS.get(focus_area, "Всё тело")
    return {
        "title": f"{label} · {dur} мин",
        "focus_area": focus_area,
        "duration_min": dur,
        "equipment_used": eq_used,
        "intensity": "moderate" if dur >= 15 else "easy",
        "kcal_burned": kcal_burned,
        "steps": steps,
    }


async def generate_personal_workout(
    db,
    user: Dict[str, Any],
    *,
    duration_min: int = 15,
    focus_area: str = "auto",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Собрать персональную домашнюю тренировку под инвентарь, цель и недавнюю нагрузку."""
    mod = _hub()
    now = now_utc or mod.utc_now()
    tz = str(user.get("timezone") or "UTC")
    local_date = mod.local_date_str(now, tz)
    user_id = int(user["id"])

    equipment = mod.repo.get_user_equipment(user) or ["bodyweight"]
    week_stats = await mod.repo.workout_stats_week(db, user_id, local_date)
    recent_areas = list(week_stats.get("recent_focus_areas") or [])
    goal = str(user.get("weight_goal") or "loss")

    eff_focus = focus_area
    if eff_focus not in FOCUS_LABELS:
        candidates = ["full_body", "upper", "lower", "core"]
        if "cardio" in equipment:
            candidates.append("cardio")
        eff_focus = next((c for c in candidates if c not in recent_areas[:2]), "full_body")

    fallback = _build_offline_workout(equipment, duration_min=duration_min, focus_area=eff_focus)

    client = llm_client_instance or mod.default_llm_client
    if not client.is_configured():
        return {"ok": True, "used_llm": False, **fallback}

    latest_weight = await mod.repo.get_latest_weight(db, user_id)
    weight_txt = f"{latest_weight['weight']:.1f} кг" if latest_weight else "не указан"
    eq_human = format_equipment_labels(equipment)
    cards = coach_knowledge.select_coach_principles(
        {
            "latest": latest_weight or {},
            "week_workouts": week_stats,
            "weight_goal": goal,
            "activity_level": user.get("activity_level"),
        },
        "силовая тренировка новичок",
        limit=1,
    )
    coach_hint = coach_knowledge.format_coach_knowledge_for_llm(cards)
    sys_prompt = (
        "Ты — бережный персональный тренер HiDL. Составь простую, безопасную домашнюю тренировку БЕЗ резкого хардкора. "
        "Ответь строго JSON-объектом вида: "
        "{\"title\": str, \"kcal_burned\": int, \"steps\": [str]}. "
        "В steps 5–7 коротких понятных шагов с разминкой, подходами и заминкой."
    )
    user_prompt = (
        f"Длительность: {duration_min} мин. Акцент: {FOCUS_LABELS.get(eff_focus, eff_focus)}.\n"
        f"Инвентарь дома: {eq_human}.\n"
        f"{get_coach_directive(user)} Вес: {weight_txt}.\n"
        f"Недавние акценты за неделю: {', '.join(recent_areas) or 'давно не тренировался'}."
        + (f"\n{coach_hint}" if coach_hint else "")
    )
    res = await client.complete_json(sys_prompt, user_prompt, temperature=0.35, max_tokens=800)
    if res.ok and isinstance(res.data, dict):
        steps = [str(s).strip() for s in (res.data.get("steps") or []) if str(s).strip()]
        if steps:
            try:
                kcal_b = max(15, min(600, int(res.data.get("kcal_burned") or fallback["kcal_burned"])))
            except (TypeError, ValueError):
                kcal_b = fallback["kcal_burned"]
            return {
                "ok": True,
                "used_llm": True,
                "title": str(res.data.get("title") or fallback["title"]).strip(),
                "focus_area": eff_focus,
                "duration_min": int(duration_min),
                "equipment_used": fallback["equipment_used"],
                "intensity": fallback["intensity"],
                "kcal_burned": kcal_b,
                "steps": steps[:9],
            }
    return {"ok": True, "used_llm": False, **fallback}


async def complete_workout(
    db,
    user: Dict[str, Any],
    workout: Dict[str, Any],
    *,
    is_lazy_start: bool = False,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Зафиксировать выполненную тренировку, начислить карму и пересчитать недельный/КБЖУ баланс."""
    mod = _hub()
    now = now_utc or mod.utc_now()
    user_id = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    local_date = mod.local_date_str(now, tz)

    title = str(workout.get("title") or "Домашняя тренировка").strip()
    duration_min = max(1, int(workout.get("duration_min") or (3 if is_lazy_start else 15)))
    focus_area = str(workout.get("focus_area") or "full_body")
    equipment_used = str(workout.get("equipment_used") or "")
    intensity = "lazy" if is_lazy_start else str(workout.get("intensity") or "moderate")
    kcal_burned = max(10, int(workout.get("kcal_burned") or (25 if is_lazy_start else 80)))

    log_id = await mod.repo.add_workout_log(
        db,
        user_id,
        local_date,
        title,
        focus_area=focus_area,
        duration_min=duration_min,
        equipment_used=equipment_used,
        intensity=intensity,
        kcal_burned=kcal_burned,
        is_lazy_start=is_lazy_start,
    )

    pts = 3 if is_lazy_start else 5
    await mod.repo.add_points(db, user_id, pts, local_date=local_date)
    karma_res = await karma_service.record_karma_event(
        db,
        user,
        domain="tasks",
        event_type="workout_done",
        delta=pts,
        reason=f"Движение: {title}",
        now_utc=now,
    )
    week_stats = await mod.repo.workout_stats_week(db, user_id, local_date)
    advice = await mod.get_daily_nutrition_advice(db, user, now_utc=now)
    return {
        "ok": True,
        "log_id": log_id,
        "title": title,
        "duration_min": duration_min,
        "kcal_burned": kcal_burned,
        "karma_delta": int(karma_res.get("delta") or pts),
        "score_after": karma_res.get("score_after"),
        "week_stats": week_stats,
        "daily_advice": advice,
    }
