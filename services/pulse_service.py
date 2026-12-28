"""Единый «Пульс дня» (5 чекпоинтов), эскалация, честные переносы и ночной детектор."""

from __future__ import annotations

import datetime
from utils.time import utc_now
import html
import json
import re
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from db import repositories as repo
from services import calendar_service, karma_service
from utils.time import (
    format_time_local,
    local_date_plus_days,
    local_date_str,
    parse_hhmm,
    tzinfo_from_string,
)
from utils.profile import get_disabled_pulse_slots, is_karma_enabled, is_student_mode

if TYPE_CHECKING:
    from aiogram import Bot
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

SLOT_TITLES: Dict[str, str] = {
    "wake": "Подъём",
    "breakfast": "Завтрак",
    "lunch": "Обед",
    "afternoon": "День и вода",
    "dinner": "Ужин",
    "winddown": "Вечерний финиш",
    "bedtime": "Отбой",
}

SLOT_DEFAULT_REWARDS: Dict[str, int] = {
    "wake": 5,
    "breakfast": 4,
    "lunch": 4,
    "afternoon": 4,
    "dinner": 4,
    "winddown": 4,
    "bedtime": 5,
}

IGNORE_PENALTY = -5
SKIP_PENALTY = -2

OVERLAP_COLLAPSE_MINUTES = 45
AUTO_QUIET_DAYS = 3
AUTO_QUIET_MIN_IGNORED = 4
AUTO_QUIET_PAUSE_DAYS = 7

SLOT_MAX_AGE: Dict[str, datetime.timedelta] = {
    "wake": datetime.timedelta(hours=4),
    "breakfast": datetime.timedelta(hours=3, minutes=30),
    "lunch": datetime.timedelta(hours=3, minutes=30),
    "dinner": datetime.timedelta(hours=3, minutes=30),
    "afternoon": datetime.timedelta(hours=4),
    "winddown": datetime.timedelta(hours=3),
    "bedtime": datetime.timedelta(hours=5),
}
DEFAULT_SLOT_MAX_AGE = datetime.timedelta(hours=6)

SLOT_STEP_MINUTES: Dict[str, Tuple[int, int, int]] = {
    "wake": (30, 40, 50),
    "breakfast": (30, 35, 40),
    "lunch": (30, 35, 40),
    "dinner": (30, 35, 40),
    "bedtime": (15, 20, 20),
}
DEFAULT_STEP_MINUTES: Tuple[int, int, int] = (20, 20, 20)

SUGGEST_DISABLE_SLOTS = frozenset({"breakfast", "lunch", "dinner", "afternoon", "winddown"})


def _naive_utc(dt: Optional[datetime.datetime] = None) -> datetime.datetime:
    if dt is None:
        return utc_now()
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


def _load_meta(checkin: Dict[str, Any]) -> Dict[str, Any]:
    raw = checkin.get("meta_json")
    if not raw:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _card_ref(checkin: Optional[Dict[str, Any]]) -> Tuple[Optional[int], Optional[int]]:
    row = checkin or {}
    return row.get("card_chat_id"), row.get("card_message_id")


def _transition_snapshot(checkin: Dict[str, Any]) -> Dict[str, Any]:
    """Fields that make a scheduled-send CAS fail after any newer state/card update."""
    names = ("status", "ping_count", "snooze_count", "next_ping_at_utc", "card_chat_id", "card_message_id")
    return {name: checkin.get(name) for name in names if name in checkin}


async def _already_resolved_result(
    db, user: Dict[str, Any], checkin: Dict[str, Any], *, is_wake: bool = False
) -> Dict[str, Any]:
    state = await repo.get_or_create_karma_state(db, int(user["id"]))
    raw_score = state.get("score")
    score = int(70 if raw_score is None else raw_score)
    status = str(checkin.get("status") or "")
    return {
        "ok": True,
        "already_resolved": True,
        "already_done": status == "done",
        "status": status,
        "checkin": checkin,
        "previous_card": _card_ref(checkin),
        "is_wake": is_wake or str(checkin.get("slot_key") or "") == "wake",
        "karma": {
            "score_after": score,
            "delta": 0,
            "mode": karma_service.get_karma_mode(score, user),
        },
    }


async def _clear_saved_card(bot, card_ref: Tuple[Optional[int], Optional[int]]) -> None:
    chat_id, message_id = card_ref
    if chat_id is None or message_id is None:
        return
    from utils.sender import safe_delete_or_clear_markup

    await safe_delete_or_clear_markup(bot, chat_id, message_id)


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
    wake_hhmm, sleep_hhmm, is_weekend = get_effective_schedule(user, local_date)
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

    specs = [("wake", "sleep", wake_min), ("afternoon", "tasks", afternoon_rel),
             ("winddown", "tasks", winddown_rel), ("bedtime", "sleep", bedtime_rel)]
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
        wake_hhmm, _, _ = get_effective_schedule(user, d_str)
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


def _extract_open_thread(portrait_text: str, max_len: int = 120) -> str:
    """Извлечь первую незакрытую нить из секции «Открытые нити:» портрета пользователя."""
    raw = str(portrait_text or "").strip()
    if not raw:
        return ""
    in_section = False
    for line in raw.splitlines():
        clean = line.strip()
        if not clean:
            if in_section:
                continue
            continue
        low = clean.lower().replace("*", "").strip()
        if low.startswith("открытые нити"):
            in_section = True
            _, sep, tail = clean.partition(":")
            if sep:
                tail_clean = tail.strip(" \t•-*—–")
                if tail_clean and not tail_clean.lower().startswith(("пока нет", "нет")):
                    return tail_clean[:max_len].rstrip() if len(tail_clean) <= max_len else tail_clean[: max_len - 1].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
            continue
        if in_section:
            if low.endswith(":") and not clean.startswith(("-", "•", "*")):
                break
            item = clean.lstrip("•-*—– ").strip()
            if not item or item.lower().startswith(("пока нет", "нет")):
                continue
            if len(item) > max_len:
                cut = item[: max_len - 1].rstrip()
                item = (cut.rsplit(" ", 1)[0].rstrip(" ,;:-") or cut) + "…"
            return item
    return ""


async def _gather_slot_context(
    db, user: Dict[str, Any], local_date: str, slot_key: str
) -> Dict[str, Any]:
    ctx: Dict[str, Any] = {}
    if slot_key == "wake" and not is_student_mode(user):
        try:
            mem = await repo.get_or_create_profile_memory(db, int(user["id"]))
            portrait = str((dict(mem) if mem else {}).get("portrait_text") or "")
            thread = _extract_open_thread(portrait)
            if thread:
                ctx["open_thread"] = thread
        except Exception:
            pass
    if slot_key in {"wake", "winddown", "afternoon"}:
        await repo.sync_overdue_day_plan_items(db, int(user["id"]), local_date)
        plan_items = await repo.list_day_plan_items(db, int(user["id"]), local_date)
        pending_items = [dict(i) for i in plan_items if not i["done"]]
        ctx["pending_titles"] = [str(i.get("title") or "") for i in pending_items if i.get("title")]
        ctx["pending_count"] = len(pending_items)
    if slot_key in {"dinner", "winddown"}:
        shop_rows = await repo.list_shopping_items(db, int(user["id"]), scope="household")
        unbought = [dict(r) for r in shop_rows if not r["is_bought"]]
        ctx["unbought_count"] = len(unbought)
    if slot_key in {"wake", "breakfast", "lunch", "dinner"}:
        from services import kitchen_ai

        raw_meal_rows = await repo.get_meal_plan_for_date(db, int(user["id"]), local_date)
        meal_rows = await kitchen_ai.filter_meal_plan_rows_for_user(
            db, int(user["id"]), raw_meal_rows
        )
        if slot_key == "wake":
            bfast = next(
                (m for m in meal_rows if m.get("meal_slot") == "breakfast" and m.get("status") != "cooked"),
                None,
            )
            if bfast:
                ctx["planned_breakfast"] = bfast
        else:
            meal = next(
                (m for m in meal_rows if m.get("meal_slot") == slot_key and m.get("status") != "cooked"),
                None,
            )
            if meal:
                ctx["planned_meal"] = meal
    if slot_key in SUGGEST_DISABLE_SLOTS and slot_key not in get_disabled_pulse_slots(user):
        try:
            d_end = datetime.date.fromisoformat(local_date)
            d_start = (d_end - datetime.timedelta(days=6)).isoformat()
            recent_rows = await repo.list_pulse_checkins_range(db, int(user["id"]), d_start, local_date)
            misses = sum(
                1
                for r in recent_rows
                if str(r.get("slot_key") or "") == slot_key
                and str(r.get("status") or "") in {"ignored", "skipped"}
            )
            if misses >= 3:
                ctx["suggest_disable_slot"] = True
        except Exception:
            pass
    return ctx


def _effective_tone(
    wellness: Optional[Dict[str, Any]],
    user: Optional[Dict[str, Any]],
) -> str:
    """Определить рабочий стиль общения (soft / neutral / pushy)."""
    if is_student_mode(user):
        return "soft"
    raw = str((dict(wellness) if wellness else {}).get("tone") or "soft").strip().lower()
    if raw in {"soft", "neutral", "pushy"}:
        return raw
    return "soft"


def _build_pulse_slot_text(
    checkin: Dict[str, Any],
    karma_state: Dict[str, Any],
    *,
    level: int,
    is_snooze_reminder: bool,
    context: Optional[Dict[str, Any]],
    user: Optional[Dict[str, Any]],
    wellness: Optional[Dict[str, Any]] = None,
) -> str:
    slot_key = str(checkin.get("slot_key") or "")
    domain = str(checkin.get("domain") or "tasks")
    meta = _load_meta(checkin)
    score = int(karma_state.get("score") if karma_state.get("score") is not None else 70)
    mode = karma_service.get_karma_mode(score, user)
    if is_student_mode(user):
        level = 1
    mode_code = mode["code"]
    tone = _effective_tone(wellness, user)
    # В «Режиме спасения» и режиме ученика всегда держим тёплый бережный голос.
    is_direct = tone == "pushy" and mode_code != "alarm" and not is_student_mode(user)
    ctx = context or {}
    debt_note = "" if is_student_mode(user) else karma_service.domain_debt_callout(karma_state, domain=domain)

    karma_on = is_karma_enabled(user) if user is not None else True
    header_badge = f"{mode['emoji']} Карма {score}/100" if karma_on else ""
    badge_suffix = f" ({header_badge})" if header_badge else ""
    pending_titles = ctx.get("pending_titles") or []
    pending_count = int(ctx.get("pending_count") or 0)
    unbought_count = int(ctx.get("unbought_count") or 0)
    open_thread = "" if is_student_mode(user) else str(ctx.get("open_thread") or "").strip()

    if is_snooze_reminder:
        base_title = html.escape(str(meta.get("title") or SLOT_TITLES.get(slot_key, "Дело")))
        if is_direct:
            return (
                f"⏰ <b>Напоминаю по переносу: {base_title}</b>{badge_suffix}\n"
                "Время пришло — давай закроем это сейчас или честно перенесём на другой момент."
            )
        return (
            f"⏰ <b>Напоминаю по переносу: {base_title}</b>{badge_suffix}\n"
            "Как будешь готов — сделай маленький шаг или перенеси, если сейчас не до этого."
        )

    if slot_key == "wake":
        if level == 1:
            if not karma_on or tone == "soft" or is_student_mode(user):
                if mode_code == "alarm":
                    intro = "☀️ <b>Доброе утро.</b> Как спалось? Не нужно спасать весь день сразу — можно просто написать пару слов."
                else:
                    intro = "☀️ <b>Доброе утро.</b> Как спалось — бодро или тяжко? Можно просто надиктовать пару слов."
            elif mode_code == "proud":
                intro = "☀️ <b>Доброе утро!</b> Держишь хороший ритм — начинаем день спокойно, со стакана воды."
            elif mode_code == "alarm":
                intro = "☀️ <b>Доброе утро.</b> Сейчас не нужно спасать весь день сразу — просто вода, умывание и один спокойный шаг."
            elif is_direct:
                intro = "☀️ <b>Доброе утро!</b> Подъём: вода, зубы и сразу в ритм — давай закроем утро чётко."
            else:
                intro = "☀️ <b>Доброе утро!</b> Как спалось? Начни мягко: стакан воды, зубы и пару минут без спешки."
            lines = [intro]
            if karma_on and mode_code != "alarm":
                lines.append(f"{header_badge} · {mode['label']}")
            if open_thread:
                lines.append(f"Кстати, вчера в голове крутилось: «{html.escape(open_thread)}» — как это сегодня?")
            # На карточку подъёма не тащим чужие вчерашние игноры — только сон, если карма включена.
            if karma_on and debt_note and int(karma_state.get("sleep_debt") or 0) >= 2 and mode_code != "alarm":
                lines.append(f"💬 {html.escape(debt_note)}")
            if pending_titles:
                shown = ", ".join(html.escape(t) for t in pending_titles[:3])
                lines.append(f"📌 В плане: {shown}")
            planned_bf = ctx.get("planned_breakfast")
            if isinstance(planned_bf, dict) and planned_bf.get("title"):
                t_bf = int(planned_bf.get("time_minutes") or 10)
                lines.append(f"🥣 Завтрак по плану: <b>{html.escape(str(planned_bf['title']))}</b> ({t_bf} мин)")
            return "\n".join(lines)
        if level == 2:
            if is_direct:
                return (
                    f"☀️ <b>Просыпайся — утренний чек-ин ждёт.</b>{badge_suffix}\n"
                    "Вода, умыться и отметка в один тап, чтобы день не размазался."
                )
            return (
                f"☀️ <b>Просыпайся потихоньку</b> — утренний чек-ин ещё без отметки.{badge_suffix}\n"
                "Пара глотков воды и кнопка ниже, когда вылезешь из-под одеяла."
            )
        if is_direct:
            return (
                f"🌅 <b>Подъём, последнее напоминание на утро.</b>{badge_suffix}\n"
                "Нажми кнопку, если уже на ногах, или перенеси — иначе слот уйдёт в пропуск."
            )
        return (
            f"🌤 <b>Утро уже в разгаре</b> — просто проверяю, всё ли в порядке.{badge_suffix}\n"
            "Если ещё отдыхаешь или спишь, можно пропустить; если уже встал — отметься, и пойдём дальше."
        )

    if slot_key == "breakfast":
        if level == 1:
            intro = (
                "🥣 <b>Время завтрака.</b> Поешь нормально с утра, чтобы хватило сил до обеда."
                if is_direct
                else "🥣 <b>Время завтрака!</b> Закинь что-нибудь простое — хоть тост, йогурт или кашу, чтобы голове было легче."
            )
            lines = [intro, header_badge]
            planned_bf = ctx.get("planned_meal")
            if isinstance(planned_bf, dict) and planned_bf.get("title"):
                t_bf = int(planned_bf.get("time_minutes") or 10)
                lines.append(f"🥣 По плану на завтрак: <b>{html.escape(str(planned_bf['title']))}</b> ({t_bf} мин)")
            if debt_note and mode_code != "alarm":
                lines.append(f"💬 {html.escape(debt_note)}")
            return "\n".join(lines)
        if level == 2:
            if is_direct:
                return (
                    f"🥣 <b>Напоминаю про завтрак.</b> ({header_badge})\n"
                    "Если уже поел — отметь, если нет — выдели 10 минут на еду."
                )
            return (
                f"🥣 <b>Мягко напоминаю про завтрак</b> ({header_badge})\n"
                "Если уже удалось перекусить — отметь или занеси в КБЖУ в один тап."
            )
        if is_direct:
            return (
                f"🥣 <b>Закрываем утренний слот завтрака.</b> ({header_badge})\n"
                "Отметься сейчас или перенеси, если поешь позже."
            )
        return (
            f"🥣 <b>Не забудь про завтрак</b> — если сегодня не до него, можно спокойно пропустить. ({header_badge})\n"
            "Главное — не оставаться совсем голодным до вечера."
        )

    if slot_key == "lunch":
        if level == 1:
            intro = (
                "🍽 <b>Обед.</b> Закрой перерыв на еду, чтобы не провалиться по энергии к вечеру."
                if is_direct
                else "🍲 <b>Обед!</b> Получилось поесть или пока закрутился?"
            )
            lines = [intro, header_badge]
            planned_lunch = ctx.get("planned_meal")
            if isinstance(planned_lunch, dict) and planned_lunch.get("title"):
                t_lu = int(planned_lunch.get("time_minutes") or 20)
                lines.append(f"🍽 По плану на обед: <b>{html.escape(str(planned_lunch['title']))}</b> ({t_lu} мин)")
            if debt_note and mode_code != "alarm":
                lines.append(f"💬 {html.escape(debt_note)}")
            return "\n".join(lines)
        if level == 2:
            if is_direct:
                return (
                    f"🍽 <b>Обед ещё не отмечен.</b> ({header_badge})\n"
                    "На голодный желудок всё идёт тяжелее — поешь или честно перенеси слот."
                )
            return (
                f"🍲 <b>Небольшое напоминание про обед</b> ({header_badge})\n"
                "Даже быстрый перекус уже выручит. Можно отметить или сдвинуть на попозже."
            )
        if is_direct:
            return (
                f"🍽 <b>Последнее напоминание по обеду.</b> ({header_badge})\n"
                "Отметь, поел или нет — если обычно не обедаешь, слот лучше отключить в настройках сна."
            )
        return (
            f"🍲 <b>Обеденный слот скоро закроется.</b> ({header_badge})\n"
            "Если не до еды сейчас — можно пропустить. А если вообще не обедаешь, скажи мне, отключим это напоминание."
        )

    if slot_key == "afternoon":
        if level == 1:
            intro = (
                "💧 <b>Дневная сверка:</b> стакан воды прямо сейчас и проверь главное дело."
                if is_direct
                else "💧 <b>Дневная пауза:</b> выпей пару глотков воды и глянь, как вообще идёт день."
            )
            lines = [intro, header_badge]
            if pending_titles:
                lines.append("📋 <b>Открытые дела:</b>")
                for t in pending_titles[:3]:
                    lines.append(f"• {html.escape(t)}")
                if len(pending_titles) > 3:
                    lines.append(f"<i>…и ещё {len(pending_titles) - 3} в плане дня</i>")
            return "\n".join(lines)
        if level == 2:
            if is_direct:
                return (
                    f"💧 <b>Вода и сверка дня ждут отметки.</b> ({header_badge})\n"
                    "Сделай паузу на минуту: вода и один понятный шаг по плану."
                )
            return (
                f"💧 <b>Середина дня — маленькая передышка.</b> ({header_badge})\n"
                "Попей воды, потянись. Если сил мало — просто выбери одно дело или пропусти слот."
            )
        if is_direct:
            return (
                f"💧 <b>Закрываем дневную сверку.</b> ({header_badge})\n"
                "Отметь статус или перенеси, если сейчас занят."
            )
        return (
            f"💧 <b>Дневной чек-ин скоро закроется.</b> ({header_badge})\n"
            "Если сейчас запарка — ничего страшного, береги себя и просто двигайся дальше."
        )

    if slot_key == "dinner":
        if level == 1:
            intro = (
                "🍽 <b>Ужин.</b> Поешь нормально вечером, чтобы не срываться ночью."
                if is_direct
                else "🥗 <b>Время ужина.</b> Что сегодня на вечер — уже есть идея или подсказать что-то простое?"
            )
            lines = [intro, header_badge]
            planned_dinner = ctx.get("planned_meal")
            if isinstance(planned_dinner, dict) and planned_dinner.get("title"):
                t_din = int(planned_dinner.get("time_minutes") or 20)
                lines.append(f"🍽 По плану на ужин: <b>{html.escape(str(planned_dinner['title']))}</b> ({t_din} мин)")
            if unbought_count:
                lines.append(f"🛒 В списке покупок сейчас пунктов: {unbought_count}.")
            if debt_note and mode_code != "alarm":
                lines.append(f"💬 {html.escape(debt_note)}")
            return "\n".join(lines)
        if level == 2:
            if is_direct:
                return (
                    f"🍽 <b>Напоминаю про ужин.</b> ({header_badge})\n"
                    "Закрой ужин сейчас или перенеси на удобное время."
                )
            return (
                f"🥗 <b>Мягко напоминаю про ужин</b> ({header_badge})\n"
                "Даже лёгкая сборка за 5 минут уже будет заботой о себе."
            )
        if is_direct:
            return (
                f"🍽 <b>Последнее напоминание по ужину.</b> ({header_badge})\n"
                "Отметься сейчас или пропусти, чтобы слот не висел."
            )
        return (
            f"🥗 <b>Вечерний слот ужина скоро закроется.</b> ({header_badge})\n"
            "Если уже поел — отметь, если сегодня не хочется или не успеваешь — можно спокойно пропустить."
        )

    if slot_key == "winddown":
        if pending_count:
            top_list = "\n".join(f"• {html.escape(t)}" for t in pending_titles[:3])
            more = f"\n<i>…и ещё {pending_count - 3}</i>" if pending_count > 3 else ""
            tail_line = (
                f"\n📌 Незакрытых дел на сегодня (<b>{pending_count}</b>):\n"
                f"{top_list}{more}\nМожно спокойно перекинуть хвосты на завтра в один клик."
            )
        else:
            tail_line = "\n✅ Хвостов в плане дня нет — хороший финиш."
        if level == 1:
            return (
                f"🌇 <b>За час до отбоя — плавно сворачиваем день.</b> ({header_badge})\n"
                f"Зубы, тёплый свет и без новых задач на ночь.{tail_line}"
            )
        if level == 2:
            if is_direct:
                return (
                    f"🌇 <b>До сна меньше часа — пора закругляться.</b> ({header_badge})\n"
                    f"Перенеси остаток на завтра и готовься ко сну.{tail_line}"
                )
            return (
                f"🌇 <b>До сна меньше часа.</b> ({header_badge})\n"
                f"Можно выдохнуть, перекинуть хвосты на завтра и потихоньку в ванную.{tail_line}"
            )
        if is_direct:
            return (
                f"🌙 <b>Закрываем день перед сном.</b> ({header_badge})\n"
                f"Отложи рабочие дела и перенеси хвосты на завтра.{tail_line}"
            )
        return (
            f"🌙 <b>Пора постепенно отпускать день.</b> ({header_badge})\n"
            f"Всё недоделанное спокойно подождёт до утра.{tail_line}"
        )

    if slot_key == "bedtime":
        if level == 1:
            if mode_code == "proud":
                intro = "🌙 <b>Пора спать.</b> Хороший день позади — отложи телефон и отдохни."
            elif mode_code == "alarm":
                intro = "🌙 <b>Пора в кровать.</b> Сегодня было непросто — лучшее, что можно сделать сейчас, просто дать себе выспаться."
            elif is_direct:
                intro = "🌙 <b>Отбой.</b> Ставь телефон на зарядку подальше от подушки и отдыхай."
            else:
                intro = "🌙 <b>Пора отдыхать.</b> Поставь телефон на зарядку — завтра всё будет проще на свежую голову."
            lines = [intro, header_badge]
            if debt_note and mode_code != "alarm":
                lines.append(f"💬 {html.escape(debt_note)}")
            return "\n".join(lines)
        if level == 2:
            if is_direct:
                return (
                    f"🌙 <b>Засиделся — пора спать.</b> ({header_badge})\n"
                    "Лишний час в экране завтра ударит по силам. Отмечай отбой и ложись."
                )
            return (
                f"🌙 <b>Всё ещё не спится?</b> ({header_badge})\n"
                "Отложи экран на зарядку — если в голове крутятся мысли, просто скинь их мне до утра."
            )
        if is_direct:
            return (
                f"🌙 <b>Поздновато уже — пора выключать свет.</b> ({header_badge})\n"
                "Отметь отбой или честно перенеси, если ещё не ложишься."
            )
        return (
            f"🌙 <b>Уже поздно — береги завтрашние силы.</b> ({header_badge})\n"
            "Если не спится, можно просто полежать в темноте без ленты. Я закрою этот слот."
        )

    title = html.escape(str(meta.get("title") or "Чек-ин"))
    return (
        f"🔔 <b>{title}</b> ({header_badge})\n"
        "Проверяем статус — можно закрыть сейчас или честно перенести."
    )


def _build_pulse_slot_keyboard(
    cid: int,
    slot_key: str,
    *,
    suggest_disable_slot: bool = False,
) -> InlineKeyboardMarkup:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    if slot_key == "wake":
        rows = [
            [InlineKeyboardButton(text="☀️ Я встал", callback_data=f"pulse:done:{cid}")],
            [
                InlineKeyboardButton(text="⏰ Ещё 10 мин", callback_data=f"pulse:snooze:{cid}:10"),
                InlineKeyboardButton(text="⏭ Пропустить", callback_data=f"pulse:skip:{cid}"),
            ],
        ]
    elif slot_key == "breakfast":
        rows = [
            [
                InlineKeyboardButton(text="✅ Позавтракал", callback_data=f"pulse:done:{cid}"),
                InlineKeyboardButton(text="➕ Записать в КБЖУ", callback_data="kbju:add"),
            ],
            [
                InlineKeyboardButton(text="🍳 Что приготовить?", callback_data="kitchen:quick_pick"),
                InlineKeyboardButton(text="⏰ Через 30 мин", callback_data=f"pulse:snooze:{cid}:30"),
            ],
            [
                InlineKeyboardButton(text="⏭ Пропустить", callback_data=f"pulse:skip:{cid}"),
            ],
        ]
    elif slot_key == "lunch":
        rows = [
            [
                InlineKeyboardButton(text="✅ Поел", callback_data=f"pulse:done:{cid}"),
                InlineKeyboardButton(text="➕ Записать в КБЖУ", callback_data="kbju:add"),
            ],
            [
                InlineKeyboardButton(text="🍳 Что приготовить?", callback_data="kitchen:quick_pick"),
                InlineKeyboardButton(text="⏰ Через 30 мин", callback_data=f"pulse:snooze:{cid}:30"),
            ],
            [
                InlineKeyboardButton(text="⏭ Пропустить", callback_data=f"pulse:skip:{cid}"),
            ],
        ]
    elif slot_key == "afternoon":
        rows = [
            [InlineKeyboardButton(text="💧 Вода + в строю", callback_data=f"pulse:done:{cid}")],
            [
                InlineKeyboardButton(text="📋 План дня", callback_data="dplan:list"),
                InlineKeyboardButton(text="⏰ Через 30 мин", callback_data=f"pulse:snooze:{cid}:30"),
            ],
            [
                InlineKeyboardButton(text="⏭ Пропустить", callback_data=f"pulse:skip:{cid}"),
                InlineKeyboardButton(text="🆘 Нет сил", callback_data="help:menu"),
            ],
        ]
    elif slot_key == "dinner":
        rows = [
            [
                InlineKeyboardButton(text="✅ Поужинал", callback_data=f"pulse:done:{cid}"),
                InlineKeyboardButton(text="➕ Записать в КБЖУ", callback_data="kbju:add"),
            ],
            [
                InlineKeyboardButton(text="🍳 Что приготовить?", callback_data="kitchen:quick_pick"),
                InlineKeyboardButton(text="🛒 Покупки", callback_data="kitchen:shoplist"),
            ],
            [
                InlineKeyboardButton(text="⏰ Через 30 мин", callback_data=f"pulse:snooze:{cid}:30"),
                InlineKeyboardButton(text="⏭ Пропустить", callback_data=f"pulse:skip:{cid}"),
            ],
        ]
    elif slot_key == "winddown":
        rows = [
            [
                InlineKeyboardButton(text="➡️ Перенести хвосты", callback_data=f"pulse:rollover:{cid}"),
                InlineKeyboardButton(text="📋 План дня", callback_data="dplan:list"),
            ],
            [
                InlineKeyboardButton(text="🪥 Зубы почистил", callback_data=f"pulse:hygiene:{cid}:teeth"),
                InlineKeyboardButton(text="✅ Сворачиваю день", callback_data=f"pulse:done:{cid}"),
            ],
            [
                InlineKeyboardButton(text="⏰ Ещё 20 мин", callback_data=f"pulse:snooze:{cid}:20"),
                InlineKeyboardButton(text="⏭ Пропустить", callback_data=f"pulse:skip:{cid}"),
            ],
        ]
    elif slot_key == "bedtime":
        rows = [
            [InlineKeyboardButton(text="🌙 Убрал мобилу, ложусь", callback_data=f"pulse:bedtime_ok:{cid}")],
            [
                InlineKeyboardButton(text="⏰ Ещё 20 мин", callback_data=f"pulse:snooze:{cid}:20"),
                InlineKeyboardButton(text="😅 Позже (+45 мин)", callback_data=f"pulse:snooze:{cid}:45"),
            ],
        ]
    else:
        rows = [
            [InlineKeyboardButton(text="✅ Сделал", callback_data=f"pulse:done:{cid}")],
            [
                InlineKeyboardButton(text="⏰ Ещё 20 мин", callback_data=f"pulse:snooze:{cid}:20"),
                InlineKeyboardButton(text="⏭ Пропустить", callback_data=f"pulse:skip:{cid}"),
            ],
        ]
    if suggest_disable_slot and slot_key in SUGGEST_DISABLE_SLOTS:
        slot_title = SLOT_TITLES.get(slot_key, slot_key)
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🔕 Отключить «{slot_title}»",
                    callback_data=f"pulse:slot_off:{slot_key}",
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_pulse_message(
    checkin: Dict[str, Any],
    karma_state: Dict[str, Any],
    *,
    level: int,
    is_snooze_reminder: bool = False,
    context: Optional[Dict[str, Any]] = None,
    user: Optional[Dict[str, Any]] = None,
    wellness: Optional[Dict[str, Any]] = None,
    suggest_disable_slot: bool = False,
) -> Tuple[str, InlineKeyboardMarkup]:
    """Собрать текст и кнопки для чек-ина Пульса с учётом кармы, стиля и уровня."""
    cid = int(checkin["id"])
    slot_key = str(checkin.get("slot_key") or "")
    text = _build_pulse_slot_text(
        checkin,
        karma_state,
        level=level,
        is_snooze_reminder=is_snooze_reminder,
        context=context,
        user=user,
        wellness=wellness,
    )
    show_slot_off = bool(suggest_disable_slot or (context or {}).get("suggest_disable_slot"))
    kb = _build_pulse_slot_keyboard(cid, slot_key, suggest_disable_slot=show_slot_off)
    return text, kb


def build_wake_checklist_keyboard(
    checkin_id: int,
    meta: Optional[Dict[str, Any]] = None,
    *,
    is_student: bool = False,
) -> InlineKeyboardMarkup:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    m = meta or {}
    water_mark = "✅" if m.get("water_done") else "⬜️"
    teeth_mark = "✅" if m.get("teeth_done") else "⬜️"
    rows = [
        [
            InlineKeyboardButton(
                text=f"{water_mark} 💧 Стакан воды (+2)",
                callback_data=f"pulse:hygiene:{checkin_id}:water",
            ),
            InlineKeyboardButton(
                text=f"{teeth_mark} 🪥 Почистил зубы (+2)",
                callback_data=f"pulse:hygiene:{checkin_id}:teeth",
            ),
        ],
    ]
    if not is_student:
        rows.append(
            [
                InlineKeyboardButton(text="🥣 Записать завтрак", callback_data="kbju:add"),
                InlineKeyboardButton(text="🍳 Что на завтрак?", callback_data="kitchen:quick_pick"),
            ]
        )
    rows.append([InlineKeyboardButton(text="📅 План на сегодня", callback_data="today:menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _maybe_schedule_breakfast_after_wake(
    db,
    user: Dict[str, Any],
    now: datetime.datetime,
) -> Optional[str]:
    """Мягко запланировать чек-ин завтрака через 25 мин после подъёма (без штрафа при пропуске)."""
    if is_student_mode(user):
        return None
    uid = int(user["id"])
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)

    if await repo.get_pulse_checkin(db, uid, local_date, "breakfast"):
        return None
    meals_today = await repo.list_meal_logs(db, uid, local_date)
    if any(str(m.get("meal_slot") or "") == "breakfast" for m in meals_today):
        return None

    wellness_row = await repo.get_wellness(db, uid)
    wellness = dict(wellness_row) if wellness_row else None
    slots = compute_daily_slots(user, wellness, local_date)
    lunch_slot = next((s for s in slots if s["slot_key"] == "lunch"), None)

    bf_utc = now + datetime.timedelta(minutes=25)
    if lunch_slot and bf_utc > lunch_slot["scheduled_at_utc"] - datetime.timedelta(minutes=30):
        return None

    await repo.upsert_pulse_checkin(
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
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    now = _naive_utc(now_utc)
    local_date = local_date_str(now, tz)

    disabled = set(get_disabled_pulse_slots(user))
    if enabled:
        disabled.discard(key)
    else:
        disabled.add(key)

    cleaned = await repo.update_user_disabled_pulse_slots(db, uid, sorted(disabled))
    if not enabled:
        existing = await repo.get_pulse_checkin(db, uid, local_date, key)
        if existing and str(existing.get("status") or "") in {"pending", "snoozed"}:
            await repo.transition_pulse_checkin(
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
        await repo.delete_planned_agent_blocks(db, uid, local_date)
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
    uid = int(user["id"])
    chk_date = str(checkin.get("local_date") or "").strip()
    domain = str(checkin.get("domain") or "").strip()
    slot_key = str(checkin.get("slot_key") or "").strip()
    slot_title = SLOT_TITLES.get(slot_key, title)
    events = await repo.list_karma_events(db, uid, limit=30)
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
    now = _naive_utc(now_utc)
    checkin = await repo.get_pulse_checkin_by_id(db, checkin_id)
    if not checkin or int(checkin["user_id"]) != int(user["id"]):
        return {"ok": False, "error": "Чек-ин не найден."}

    slot_key = str(checkin.get("slot_key") or "")
    if slot_key == "bedtime":
        return await confirm_bedtime(db, user, checkin_id=checkin_id, now_utc=now)

    domain = str(checkin.get("domain") or "tasks")
    meta = _load_meta(checkin)
    delta = SLOT_DEFAULT_REWARDS.get(slot_key, 4)
    title = meta.get("title") or SLOT_TITLES.get(slot_key, slot_key)

    changed, updated = await repo.transition_pulse_checkin(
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
                grace_changed, grace_updated = await repo.transition_pulse_checkin(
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
                        await repo.clear_user_sleep_confirmed(db, int(user["id"]))
                        tz = user.get("timezone") or "UTC"
                        local_d = local_date_str(now, tz)
                        await repo.update_sleep_ping(db, int(user["id"]), "morning", local_d)
                        await repo.sync_overdue_day_plan_items(db, int(user["id"]), local_d)
                        bf_grace = await _maybe_schedule_breakfast_after_wake(db, user, now)
                    refund_delta = await _resolve_ignore_refund_delta(db, user, winning_grace, str(title))
                    karma_res = await karma_service.record_karma_event(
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
            await repo.clear_user_sleep_confirmed(db, int(user["id"]))
            await repo.update_sleep_ping(db, int(user["id"]), "morning", local_d)
            await repo.sync_overdue_day_plan_items(db, int(user["id"]), local_d)
            wake_items = [
                str(d.get("title") or "")
                for i in await repo.list_day_plan_items(db, int(user["id"]), local_d)
                for d in (dict(i),)
                if not d.get("done") and d.get("title")
            ][:4]
            current_meta = _load_meta(current_chk)
            current_meta["late_wake_at_local"] = local_hhmm
            current_meta["late_wake_at_utc"] = now.isoformat()
            had_early = await calendar_service.has_past_event_on_date(db, user, local_d, now)
            if had_early:
                current_meta["had_early_calendar_event"] = True
            await repo.update_pulse_checkin(
                db,
                checkin_id,
                meta_json=json.dumps(current_meta, ensure_ascii=False),
            )
            current_chk = await repo.get_pulse_checkin_by_id(db, checkin_id) or current_chk
            bf_hhmm = await _maybe_schedule_breakfast_after_wake(db, user, now)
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
        await repo.clear_user_sleep_confirmed(db, int(user["id"]))
        tz = user.get("timezone") or "UTC"
        local_d = local_date_str(now, tz)
        await repo.update_sleep_ping(db, int(user["id"]), "morning", local_d)
        await repo.sync_overdue_day_plan_items(db, int(user["id"]), local_d)
        wake_items = [
            str(d.get("title") or "")
            for i in await repo.list_day_plan_items(db, int(user["id"]), local_d)
            for d in (dict(i),)
            if not d.get("done") and d.get("title")
        ][:4]
        bf_hhmm = await _maybe_schedule_breakfast_after_wake(db, user, now)

    karma_state_now = await repo.get_or_create_karma_state(db, int(user["id"]))
    score_now = int(karma_state_now.get("score") if karma_state_now.get("score") is not None else 70)
    eff_delta = delta + 3 if score_now < 35 else delta
    karma_res = await karma_service.record_karma_event(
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
    now = _naive_utc(now_utc)
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    user_id = int(user["id"])

    slot = str(meal_slot or "").strip().lower()
    if slot in {"breakfast", "lunch", "dinner"}:
        chk = await repo.get_pulse_checkin(db, user_id, local_date, slot)
        if not chk or chk.get("status") not in {"pending", "snoozed"}:
            return None
        return await complete_checkin(db, user, int(chk["id"]), now_utc=now)

    # Автоопределение открытого пищевого слота по текущему времени или активным чек-инам
    local_hhmm = format_time_local(now, tz)
    local_min = _hhmm_to_min(local_hhmm)
    preferred = (
        ["breakfast", "lunch", "dinner"]
        if local_min < 11 * 60
        else (["lunch", "breakfast", "dinner"] if local_min < 16 * 60 else ["dinner", "lunch", "breakfast"])
    )
    for cand in preferred:
        chk = await repo.get_pulse_checkin(db, user_id, local_date, cand)
        if chk and chk.get("status") in {"pending", "snoozed"}:
            return await complete_checkin(db, user, int(chk["id"]), now_utc=now)
    return None


async def confirm_bedtime(
    db,
    user: Dict[str, Any],
    checkin_id: Optional[int] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Подтвердить отбой («убрал мобилу, ложусь») и включить ночной контроль."""
    now = _naive_utc(now_utc)
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    user_id = int(user["id"])

    target_date = local_date
    if checkin_id is None:
        local_hhmm = format_time_local(now, tz)
        eff_wake, _, _ = get_effective_schedule(user, local_date)
        if _hhmm_to_min(local_hhmm) < min(360, _hhmm_to_min(eff_wake)):
            prev_d = (datetime.date.fromisoformat(local_date) - datetime.timedelta(days=1)).isoformat()
            prev_chk = await repo.get_pulse_checkin(db, user_id, prev_d, "bedtime")
            if prev_chk is not None or _hhmm_to_min(local_hhmm) < 360:
                target_date = prev_d

    checkin = (
        await repo.get_pulse_checkin_by_id(db, checkin_id)
        if checkin_id is not None
        else await repo.get_pulse_checkin(db, user_id, target_date, "bedtime")
    )
    if checkin_id is not None and checkin is None:
        return {"ok": False, "error": "Чек-ин не найден."}
    if checkin is None:
        checkin = await repo.upsert_pulse_checkin(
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

    changed, updated = await repo.transition_pulse_checkin(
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
    await repo.update_user_sleep_confirmed(db, user_id, local_date, now.isoformat())
    await repo.update_sleep_ping(db, user_id, "evening", local_date)

    karma_state_now = await repo.get_or_create_karma_state(db, user_id)
    score_now = int(karma_state_now.get("score") if karma_state_now.get("score") is not None else 70)
    eff_bedtime_delta = 8 if score_now < 35 else 5
    karma_res = await karma_service.record_karma_event(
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
    now = _naive_utc(now_utc)
    checkin = await repo.get_pulse_checkin_by_id(db, checkin_id)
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
        state = await repo.get_or_create_karma_state(db, int(user["id"]))
        return {
            "ok": True,
            "already_marked": True,
            "meta": meta,
            "score_after": int(state.get("score") or 70),
            "delta": 0,
        }

    meta[flag_key] = True
    await repo.update_pulse_checkin(
        db,
        checkin_id,
        meta_json=json.dumps(meta, ensure_ascii=False),
    )
    karma_res = await karma_service.record_karma_event(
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
    now = _naive_utc(now_utc)
    checkin = await repo.get_pulse_checkin_by_id(db, checkin_id)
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
    changed, updated = await repo.transition_pulse_checkin(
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
        karma_res = await karma_service.record_karma_event(
            db,
            user,
            domain=domain,
            event_type="checkin_snooze_repeat",
            delta=-3,
            reason=f"Повторный перенос «{title}» (+{mins} мин)",
            now_utc=now,
        )
    else:
        state = await repo.get_or_create_karma_state(db, int(user["id"]))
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
    now = _naive_utc(now_utc)
    checkin = await repo.get_pulse_checkin_by_id(db, checkin_id)
    if not checkin or int(checkin["user_id"]) != int(user["id"]):
        return {"ok": False, "error": "Чек-ин не найден."}

    domain = str(checkin.get("domain") or "tasks")
    meta = _load_meta(checkin)
    title = meta.get("title") or SLOT_TITLES.get(str(checkin.get("slot_key") or ""), "Чек-ин")

    changed, updated = await repo.transition_pulse_checkin(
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
        state = await repo.get_or_create_karma_state(db, int(user["id"]))
        score_now = int(state.get("score") if state.get("score") is not None else 70)
        karma_res = {
            "delta": 0,
            "score_after": score_now,
            "mode": karma_service.get_karma_mode(score_now, user),
            "frozen": False,
        }
    else:
        karma_res = await karma_service.record_karma_event(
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
    now = _naive_utc(now_utc)
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    user_id = int(user["id"])
    mins = max(1, min(180, int(minutes)))
    next_ping = now + datetime.timedelta(minutes=mins)

    existing = await repo.get_pulse_checkin(db, user_id, local_date, slot_key)
    meta = {"title": title}
    if existing:
        if existing.get("status") == "done":
            await repo.update_pulse_checkin(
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
        res = await snooze_checkin(db, user, int(existing["id"]), mins, now_utc=now)
        return {
            "ok": res["ok"],
            "checkin_id": int(existing["id"]),
            "next_local_hhmm": res.get("next_local_hhmm") or format_time_local(next_ping, tz),
            "minutes": mins,
            "already_resolved": res.get("already_resolved", False),
        }

    created = await repo.upsert_pulse_checkin(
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
    await repo.update_pulse_checkin(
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

    now = _naive_utc(now_utc)
    elapsed = now - confirmed_at
    if elapsed < datetime.timedelta(minutes=5) or elapsed > datetime.timedelta(hours=10):
        return None

    next_wake = _next_wake_utc_after(user, confirmed_at)
    if now >= (next_wake - datetime.timedelta(minutes=30)):
        return None

    tz = user.get("timezone") or "UTC"
    tzinfo = tzinfo_from_string(tz)
    confirmed_local = confirmed_at.replace(tzinfo=datetime.timezone.utc).astimezone(tzinfo)
    now_local = now.replace(tzinfo=datetime.timezone.utc).astimezone(tzinfo)
    confirmed_date_str = confirmed_local.date().isoformat()
    conf_wake_hhmm, conf_sleep_hhmm, _ = get_effective_schedule(user, confirmed_date_str)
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

    await repo.update_user_night_catch(db, int(user["id"]), now.isoformat())
    local_hhmm = now_local.strftime("%H:%M")

    if last_catch is not None and last_catch >= confirmed_at:
        return (
            f"🌙 <b>Напоминаю: на часах {local_hhmm}</b> — ты уже подтвердил отбой.\n"
            "Повторный штраф не ставлю, но постарайся отложить телефон и поспать."
        )

    if karma_service.is_sick_freeze_active(user, now):
        return (
            f"🌙 <b>Вижу тебя в сети в {local_hhmm}.</b>\n"
            f"Штраф не ставлю из-за заморозки «Болею», но постарайся отложить телефон и поспать."
        )

    karma_res = await karma_service.record_karma_event(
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
    w_row = await repo.get_wellness(db, int(user["id"]))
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
    now = _naive_utc(now_utc)
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    user_id = int(user["id"])

    existing = await repo.get_pulse_checkin(db, user_id, local_date, "adhoc_test")
    meta = json.dumps({"title": "Пробный чек-ин Пульса"}, ensure_ascii=False)
    if existing:
        checkin = existing
    else:
        checkin = await repo.upsert_pulse_checkin(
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

    state = await repo.get_or_create_karma_state(db, user_id)
    wellness_row = await repo.get_wellness(db, user_id)
    text, kb = build_pulse_message(
        checkin,
        state,
        level=1,
        is_snooze_reminder=False,
        user=user,
        wellness=dict(wellness_row) if wellness_row else None,
    )
    old_card = _card_ref(checkin)
    sent_msg = await _safe_bot_send(bot, user, local_date, text, reply_markup=kb)
    if sent_msg is None:
        return {**dict(checkin), "sent": False}
    sent_chat_id = getattr(getattr(sent_msg, "chat", None), "id", None)
    sent_message_id = getattr(sent_msg, "message_id", None)
    changed, updated = await repo.transition_pulse_checkin(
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
        await _clear_saved_card(bot, (sent_chat_id, sent_message_id))
        return {**dict(updated or checkin), "sent": False}
    if old_card[0] is not None and old_card[1] is not None and old_card != (sent_chat_id, sent_message_id):
        await _clear_saved_card(bot, old_card)
    return {**dict(updated or checkin), "sent": True}


async def _safe_bot_send(
    bot: Bot,
    user: Dict[str, Any],
    local_date: str,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    *,
    db=None,
) -> Optional[Any]:
    telegram_id = user.get("telegram_id")
    if not telegram_id:
        return None
    try:
        return await bot.send_message(chat_id=telegram_id, text=text, reply_markup=reply_markup)
    except Exception as exc:
        if type(exc).__name__ == "TelegramForbiddenError" and db is not None and user.get("id"):
            pause_until = local_date_plus_days(
                utc_now(), str(user.get("timezone") or "UTC"), 30
            )
            try:
                await repo.set_user_pause(db, int(user["id"]), pause_until)
            except Exception:
                pass
        return None


async def _ensure_due_pulse_slots(
    db,
    user: Dict[str, Any],
    now: datetime.datetime,
    wellness: Optional[Dict[str, Any]],
) -> None:
    uid = int(user["id"])
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    prev_date = (datetime.date.fromisoformat(local_date) - datetime.timedelta(days=1)).isoformat()
    prev_slots = compute_daily_slots(user, wellness, prev_date)
    slots = compute_daily_slots(user, wellness, local_date)
    wake_slot = next((s for s in slots if s["slot_key"] == "wake"), None)

    # Сброс подтверждённого ночного сна при наступлении нового времени подъёма.
    confirmed_at = _parse_iso_utc(user.get("sleep_confirmed_at"))
    if confirmed_at and wake_slot:
        wake_utc = wake_slot["scheduled_at_utc"]
        if wake_utc > confirmed_at and now >= wake_utc:
            await repo.clear_user_sleep_confirmed(db, uid)
            user["sleep_confirmed_at"] = None
            user["sleep_confirmed_date"] = None

    sleep_locked = _confirmed_sleep_active(user, now)
    day_off_today = is_day_off(user, local_date)
    day_off_prev = is_day_off(user, prev_date)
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

    existing_rows = await repo.list_pulse_checkins_range(db, uid, prev_date, local_date)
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
        await repo.upsert_pulse_checkin(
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
    for slot in compute_daily_slots(user, wellness, chk_local_date):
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
    return await _should_trigger_auto_quiet(db, uid, local_date)


async def _process_due_pulse_checkin(
    db,
    bot: Bot,
    checkin: Dict[str, Any],
    user_map: Dict[int, Dict[str, Any]],
    now: datetime.datetime,
    wellness_map: Optional[Dict[int, Dict[str, Any]]] = None,
) -> int:
    uid = int(checkin["user_id"])
    user = user_map.get(uid)
    if not user:
        row = await repo.get_user(db, uid)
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
        changed, _ = await repo.transition_pulse_checkin(
            db, int(checkin["id"]), user_id=uid, allowed_statuses=("pending", "snoozed"),
            expected_fields=_transition_snapshot(checkin), status="skipped",
            resolved_at_utc=now.isoformat(), card_chat_id=None, card_message_id=None,
        )
        if changed:
            await _clear_saved_card(bot, _card_ref(checkin))
        return 0
    user_wellness = wellness_map.get(uid) if wellness_map is not None else None
    if user_wellness is None and wellness_map is None:
        w_row = await repo.get_wellness(db, uid)
        user_wellness = dict(w_row) if w_row else None
    if sched_dt is not None and await _has_imminent_next_slot(
        db, user, checkin, sched_dt, now, user_wellness
    ):
        changed, _ = await repo.transition_pulse_checkin(
            db, int(checkin["id"]), user_id=uid, allowed_statuses=("pending", "snoozed"),
            expected_fields=_transition_snapshot(checkin), status="skipped",
            resolved_at_utc=now.isoformat(), card_chat_id=None, card_message_id=None,
        )
        if changed:
            await _clear_saved_card(bot, _card_ref(checkin))
        return 0
    if is_student_mode(user) and slot_key in {"breakfast", "lunch", "dinner"}:
        changed, _ = await repo.transition_pulse_checkin(
            db, int(checkin["id"]), user_id=uid, allowed_statuses=("pending", "snoozed"),
            expected_fields=_transition_snapshot(checkin), status="skipped",
            resolved_at_utc=now.isoformat(), card_chat_id=None, card_message_id=None,
        )
        if changed:
            await _clear_saved_card(bot, _card_ref(checkin))
        return 0
    if _confirmed_sleep_active(user, now) and slot_key != "wake":
        return 0

    if slot_key in {"wake", "breakfast", "lunch", "afternoon", "dinner", "winddown"}:
        busy_ev = await calendar_service.get_upcoming_or_active_busy_event(
            db,
            user,
            now,
            lookahead_minutes=15 if slot_key == "wake" else 0,
        )
        if busy_ev and busy_ev.get("end_utc"):
            end_utc = busy_ev["end_utc"]
            defer_utc = end_utc + datetime.timedelta(minutes=5)
            if defer_utc > now:
                await repo.transition_pulse_checkin(
                    db, int(checkin["id"]), user_id=uid, allowed_statuses=("pending", "snoozed"),
                    expected_fields=_transition_snapshot(checkin), next_ping_at_utc=defer_utc.isoformat()
                )
                return 0

    status = str(checkin.get("status") or "pending")
    ping_count = int(checkin.get("ping_count") or 0)
    if is_student_mode(user) and status == "pending" and ping_count >= 1:
        changed, _ = await repo.transition_pulse_checkin(
            db, int(checkin["id"]), user_id=uid, allowed_statuses=("pending",),
            expected_fields=_transition_snapshot(checkin), status="skipped",
            resolved_at_utc=now.isoformat(), card_chat_id=None, card_message_id=None,
        )
        if changed:
            await _clear_saved_card(bot, _card_ref(checkin))
        return 0
    sick_active = karma_service.is_sick_freeze_active(user, now)
    cid = int(checkin["id"])

    # В заморозке «Болею» эскалация мягкая: не дожимаем 2-м и 3-м уровнями и не штрафуем за игнор.
    if status == "pending" and ping_count >= 1 and sick_active:
        changed, _ = await repo.transition_pulse_checkin(
            db, cid, user_id=uid, allowed_statuses=("pending",),
            expected_fields=_transition_snapshot(checkin), status="skipped",
            resolved_at_utc=now.isoformat(), card_chat_id=None, card_message_id=None,
        )
        if changed:
            await _clear_saved_card(bot, _card_ref(checkin))
        return 0

    # Мягкий завтрак после подъёма не дожимаем 3-м сигналом и не штрафуем по карме.
    meta_chk = _load_meta(checkin)
    if status == "pending" and slot_key == "breakfast" and meta_chk.get("gentle") and ping_count >= 2:
        changed, _ = await repo.transition_pulse_checkin(
            db, cid, user_id=uid, allowed_statuses=("pending",),
            expected_fields=_transition_snapshot(checkin), status="skipped",
            resolved_at_utc=now.isoformat(), card_chat_id=None, card_message_id=None,
        )
        if changed:
            await _clear_saved_card(bot, _card_ref(checkin))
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
            changed, _ = await repo.transition_pulse_checkin(
                db, cid, user_id=uid, allowed_statuses=("pending",),
                expected_fields=_transition_snapshot(checkin), status="skipped",
                resolved_at_utc=now.isoformat(), card_chat_id=None, card_message_id=None,
            )
            if changed:
                await _clear_saved_card(bot, old_card)
            return 0

        changed, _ = await repo.transition_pulse_checkin(
            db, cid, user_id=uid, allowed_statuses=("pending",),
            expected_fields=_transition_snapshot(checkin), status="ignored",
            resolved_at_utc=now.isoformat(), card_chat_id=None, card_message_id=None,
        )
        if not changed:
            return 0
        await _clear_saved_card(bot, old_card)

        if await _should_trigger_auto_quiet(db, uid, eff_local_date):
            pause_until = local_date_plus_days(now, tz, AUTO_QUIET_PAUSE_DAYS)
            await repo.set_user_pause(db, uid, pause_until)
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
            await _safe_bot_send(bot, user, local_date, quiet_msg, reply_markup=resume_kb, db=db)
            return 1

        karma_res = await karma_service.record_karma_event(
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
            await _safe_bot_send(bot, user, local_date, msg, db=db)
            return 1
        return 0

    karma_state = await repo.get_or_create_karma_state(db, uid)
    slot_ctx = await _gather_slot_context(db, user, str(checkin.get("local_date") or local_date), slot_key)
    is_snooze = status == "snoozed"
    level = min(3, max(1, ping_count + 1))

    text, kb = build_pulse_message(
        checkin,
        karma_state,
        level=level,
        is_snooze_reminder=is_snooze,
        context=slot_ctx,
        user=user,
        wellness=user_wellness,
    )
    old_card = _card_ref(checkin)
    sent_msg = await _safe_bot_send(bot, user, local_date, text, reply_markup=kb, db=db)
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
    changed, _ = await repo.transition_pulse_checkin(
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
        await _clear_saved_card(bot, (sent_chat_id, sent_message_id))
        return 0
    if old_card[1] is not None and old_card[1] != sent_message_id:
        await _clear_saved_card(bot, old_card)
    return 1


async def process_pulse_tick(
    db,
    bot: Bot,
    now_utc: Optional[datetime.datetime] = None,
) -> int:
    """Главный 60-секундный тик единого Пульса дня: создание слотов, дожим и эскалация."""
    now = _naive_utc(now_utc)
    users = await repo.list_users(db)
    user_map: Dict[int, Dict[str, Any]] = {}
    sent_or_resolved = 0

    use_wellness_map = getattr(repo.get_wellness, "__module__", "") == "db.repos.wellness_repo"
    wellness_map = await repo.list_wellness_map(db) if (users and use_wellness_map) else None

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
            wellness_row = await repo.get_wellness(db, uid)
            wellness = dict(wellness_row) if wellness_row else None

        await _ensure_due_pulse_slots(db, user, now, wellness)

    due_checkins = await repo.list_due_pulse_checkins(db, now.isoformat())
    for checkin in due_checkins:
        sent_or_resolved += await _process_due_pulse_checkin(
            db, bot, checkin, user_map, now, wellness_map=wellness_map
        )

    return sent_or_resolved
