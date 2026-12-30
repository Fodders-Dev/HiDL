"""Сбор живого контекста дня и автообновляемого портрета привычек пользователя."""

from __future__ import annotations

import datetime
import html
import json
import re
from typing import Any, Dict, List, Optional

from db import repositories as repo
from llm_client import LLMClient, client as default_llm_client
from services import calendar_service, fitness_nutrition, karma_service, kitchen_ai, pulse_service
from utils.rows import rows_to_dicts
from utils.profile import get_disabled_pulse_slots, is_karma_enabled, is_module_enabled, is_student_mode
from utils.time import format_time_local, local_date_str, parse_hhmm, utc_now

DIET_LABELS = {
    "vegan": "веган",
    "vegetarian": "вегетарианец",
    "omnivore": "обычное",
}


def _naive_utc(dt: Optional[datetime.datetime] = None) -> datetime.datetime:
    if dt is None:
        return utc_now()
    if dt.tzinfo is not None:
        return dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return dt


def _parse_iso(raw: Optional[str]) -> Optional[datetime.datetime]:
    if not raw:
        return None
    try:
        return _naive_utc(datetime.datetime.fromisoformat(str(raw).strip()))
    except Exception:
        return None


_NOISE_JOURNAL_WORDS = {
    "ку",
    "привет",
    "прив",
    "хай",
    "ок",
    "окей",
    "оки",
    "спасибо",
    "спс",
    "да",
    "нет",
    "ага",
    "угу",
    "хорошо",
    "ладно",
    "ясно",
    "понял",
    "поняла",
}
_RECIPE_NOISE_RE = re.compile(
    r"(?im)^\s*(?:ингредиент\w*|понадобится|состав|приготовлен\w*|шаг[иа]?)\b"
)


def _extract_meaningful_journal_snippets(
    journal_rows: List[Dict[str, Any]],
    *,
    max_items: int = 6,
    max_len: int = 160,
) -> List[Dict[str, str]]:
    """Отобрать живые, осмысленные фрагменты личных записей дневника владельца."""
    out: List[Dict[str, str]] = []
    seen: set[str] = set()
    for row in journal_rows:
        if row.get("is_deleted"):
            continue
        e_type = str(row.get("entry_type") or "diary").strip().lower()
        if e_type not in {"diary", "idea", "done"}:
            continue
        raw = str(row.get("user_text") or row.get("title") or "").strip()
        clean = re.sub(r"\s+", " ", raw)
        if len(clean) < 12:
            continue
        low = clean.casefold().strip(" .,!?…:;—-")
        if low in _NOISE_JOURNAL_WORDS:
            continue
        if len(clean) > 380 and _RECIPE_NOISE_RE.search(raw):
            continue
        if low.startswith("qa "):
            continue
        snippet = clean[:max_len].rstrip()
        if len(clean) > max_len:
            snippet += "…"
        if snippet.casefold() in seen:
            continue
        seen.add(snippet.casefold())
        out.append(
            {
                "date": str(row.get("entry_date") or "")[:10],
                "type": e_type,
                "text": snippet,
            }
        )
        if len(out) >= max_items:
            break
    return out


_OPEN_THREADS_EMPTY_MARKERS = {"нет", "пока нет", "пусто", "-", "—"}
_PORTRAIT_SECTION_HEADERS = ("что важно:", "паттерны", "открытые нити:", "люди и факты:")
_MAX_CONTACTS_AND_FACTS = 20
_CONTACTS_SECTION_HEADER = "Люди и факты:"


def list_user_contacts_and_facts(portrait_text: str) -> List[Dict[str, str]]:
    """Распарсить долговечные контакты и факты пользователя из секции «Люди и факты:»."""
    raw = str(portrait_text or "").strip()
    if not raw:
        return []
    in_section = False
    items: List[Dict[str, str]] = []
    for raw_line in raw.splitlines():
        stripped = raw_line.strip()
        low = stripped.casefold()
        if low.startswith("люди и факты:"):
            in_section = True
            continue
        if in_section:
            if not stripped:
                continue
            if any(low.startswith(h) for h in _PORTRAIT_SECTION_HEADERS if h != "люди и факты:"):
                break
            body = stripped.lstrip("•-*— ").strip()
            if not body or body.casefold() in _OPEN_THREADS_EMPTY_MARKERS:
                continue
            kind = "fact"
            if body.startswith("[contact]"):
                kind = "contact"
                body = body[len("[contact]") :].strip()
            elif body.startswith("[fact]"):
                kind = "fact"
                body = body[len("[fact]") :].strip()
            if ":" in body:
                k_raw, v_raw = body.split(":", 1)
            elif "—" in body:
                k_raw, v_raw = body.split("—", 1)
            else:
                continue
            k_clean = re.sub(r"\s+", " ", k_raw.strip())[:60]
            v_clean = re.sub(r"\s+", " ", v_raw.strip())[:180]
            if k_clean and v_clean:
                items.append({"kind": kind, "key": k_clean, "value": v_clean})
    return items


def _strip_contacts_section(portrait_text: str) -> str:
    """Убрать секцию «Люди и факты:» из текста портрета, чтобы сохранить остальное без потерь."""
    raw = str(portrait_text or "").strip()
    if not raw:
        return ""
    kept: List[str] = []
    in_section = False
    for raw_line in raw.splitlines():
        low = raw_line.strip().casefold()
        if low.startswith("люди и факты:"):
            in_section = True
            continue
        if in_section:
            if any(low.startswith(h) for h in _PORTRAIT_SECTION_HEADERS if h != "люди и факты:"):
                in_section = False
                kept.append(raw_line)
            continue
        kept.append(raw_line)
    return "\n".join(kept).strip()


def _format_contacts_section(items: List[Dict[str, str]]) -> str:
    if not items:
        return ""
    lines = [_CONTACTS_SECTION_HEADER]
    for it in items[:_MAX_CONTACTS_AND_FACTS]:
        kind = "contact" if it.get("kind") == "contact" else "fact"
        lines.append(f"• [{kind}] {it['key']}: {it['value']}")
    return "\n".join(lines)


async def save_user_contact_or_fact(
    db,
    user_id: int,
    kind: str,
    key: str,
    value: str,
) -> Dict[str, Any]:
    """Сохранить или обновить контакт/факт владельца внутри user_profile_memory.portrait_text."""
    eff_kind = str(kind or "").strip().lower()
    if eff_kind not in {"contact", "fact"}:
        return {"ok": False, "error": "kind должен быть 'contact' или 'fact'."}
    k_clean = re.sub(r"[\r\n:]+", " ", str(key or "").strip())
    k_clean = re.sub(r"\s+", " ", k_clean)[:60]
    v_clean = re.sub(r"[\r\n]+", " ", str(value or "").strip())
    v_clean = re.sub(r"\s+", " ", v_clean)[:180]
    if not k_clean or not v_clean:
        return {"ok": False, "error": "Нужны непустые key и value."}

    uid = int(user_id)
    memory = await repo.get_or_create_profile_memory(db, uid)
    portrait = str(memory.get("portrait_text") or "").strip()
    existing = list_user_contacts_and_facts(portrait)
    norm_key = k_clean.casefold()

    updated = False
    new_items: List[Dict[str, str]] = []
    for it in existing:
        if it["kind"] == eff_kind and it["key"].casefold() == norm_key:
            new_items.append({"kind": eff_kind, "key": k_clean, "value": v_clean})
            updated = True
        else:
            new_items.append(it)
    if not updated:
        new_items.append({"kind": eff_kind, "key": k_clean, "value": v_clean})
    if len(new_items) > _MAX_CONTACTS_AND_FACTS:
        new_items = new_items[-_MAX_CONTACTS_AND_FACTS:]

    base_portrait = _strip_contacts_section(portrait)
    contacts_block = _format_contacts_section(new_items)
    combined = f"{base_portrait}\n\n{contacts_block}".strip() if base_portrait else contacts_block

    await repo.update_profile_memory(
        db,
        uid,
        portrait_text=combined,
        patterns_json=str(memory.get("patterns_json") or "[]"),
        last_refreshed_at=str(memory.get("last_refreshed_at") or utc_now().isoformat()),
        events_seen_count=int(memory.get("events_seen_count") or 0),
    )
    return {
        "ok": True,
        "updated": updated,
        "entry": {"kind": eff_kind, "key": k_clean, "value": v_clean},
        "total": len(new_items),
    }


def _extract_open_thread_lines(portrait_text: str) -> List[str]:
    """Выделить непустые строки из секции «Открытые нити:» в portrait_text."""
    raw = str(portrait_text or "").strip()
    if not raw:
        return []
    lines = raw.splitlines()
    in_section = False
    collected: List[str] = []
    for raw_line in lines:
        stripped = raw_line.strip()
        low = stripped.casefold()
        if low.startswith("открытые нити:"):
            in_section = True
            tail = stripped.split(":", 1)[1].strip(" •-*—")
            if tail and tail.casefold() not in _OPEN_THREADS_EMPTY_MARKERS:
                collected.append(re.sub(r"\s+", " ", tail))
            continue
        if in_section:
            if not stripped:
                continue
            if any(low.startswith(h) for h in _PORTRAIT_SECTION_HEADERS if h != "открытые нити:"):
                break
            item = stripped.lstrip("•-*— ").strip()
            if item and item.casefold() not in _OPEN_THREADS_EMPTY_MARKERS:
                collected.append(re.sub(r"\s+", " ", item))
    return collected


def extract_open_thread(portrait_text: str, *, max_len: int = 140) -> str:
    """Вернуть одну свежую открытую нить из портрета пользователя для бережного вопроса."""
    items = _extract_open_thread_lines(portrait_text)
    if not items:
        return ""
    first = items[0]
    if len(first) > max_len:
        return first[: max_len - 1].rstrip() + "…"
    return first


async def _fold_cumulative_portrait_llm(
    client: LLMClient,
    *,
    previous_portrait: str,
    facts_bullets: List[str],
    journal_snippets: List[Dict[str, str]],
    student: bool,
) -> Optional[str]:
    """Накопительно обновить 3-секционный биографический портрет через LLM без новых таблиц."""
    if not client.is_configured():
        return None
    if not previous_portrait.strip() and not journal_snippets:
        return None

    student_rule = (
        "\n- ПРОФИЛЬ УЧЕНИКА: НЕ упоминай холодильник, диету, веганство, калории, вес, финансы или карму/баллы."
        if student
        else ""
    )
    sys_prompt = (
        "Ты — модуль долгосрочной бережной памяти HiDL. Обнови накопительный портрет пользователя "
        "по прошлому портрету и новым записям из ЕГО личного дневника.\n"
        "Правила:\n"
        "- Сохраняй ценные факты из прошлого портрета (не стирай важное, если новых записей мало).\n"
        "- Опирайся ТОЛЬКО на переданный текст. Ничего не выдумывай и не ставь диагнозов.\n"
        "- Без канцелярита, нотаций и подсчёта пустых полок холодильника.\n"
        f"- Верни СТРОГО 3 короткие секции (всего до 900 символов):{student_rule}\n"
        "Что важно:\n"
        "• (1–2 конкретных факта о ценностях, целях или жизни человека)\n"
        "Паттерны (силы и триггеры):\n"
        "• (1–2 честных наблюдения: что даёт опору и что выматывает)\n"
        "Открытые нити:\n"
        "• (1–2 незакрытых размышления, переживания или вопроса, к которым тепло вернуться позже)"
    )
    parts: List[str] = []
    if previous_portrait.strip():
        parts.append("Предыдущий портрет:\n" + previous_portrait.strip()[:1200])
    if facts_bullets:
        parts.append("Живые ориентиры периода:\n" + "\n".join(facts_bullets[:5]))
    if journal_snippets:
        j_lines = [
            f"- [{s.get('date') or ''}] {s.get('text') or ''}"
            for s in journal_snippets[:8]
            if s.get("text")
        ]
        if j_lines:
            parts.append("Новые/свежие записи личного дневника:\n" + "\n".join(j_lines))
    user_prompt = "\n\n".join(parts)

    try:
        res = await client.complete_text(sys_prompt, user_prompt, temperature=0.3, max_tokens=420)
    except Exception:
        return None
    if not res.ok:
        return None
    text = str(res.text or "").strip()
    if not text:
        return None
    low = text.casefold()
    if student and any(banned in low for banned in ("холодильник", "веган", "карма", "калори")):
        return None
    if "что важно:" not in low or "открытые нити:" not in low:
        return None
    return text[:1200].rstrip()


def _minutes_until_sleep(
    local_hhmm: str, wake_hhmm: str, sleep_hhmm: str
) -> int:
    now_t = parse_hhmm(local_hhmm) or datetime.time(12, 0)
    wake_t = parse_hhmm(wake_hhmm) or datetime.time(8, 0)
    sleep_t = parse_hhmm(sleep_hhmm) or datetime.time(23, 0)
    now_m = now_t.hour * 60 + now_t.minute
    wake_m = wake_t.hour * 60 + wake_t.minute
    sleep_m = sleep_t.hour * 60 + sleep_t.minute

    if sleep_m <= wake_m:
        # Ночной отбой (например 00:30 при подъёме 08:00)
        if now_m >= wake_m:
            return (sleep_m + 24 * 60) - now_m
        return sleep_m - now_m
    return sleep_m - now_m


async def refresh_user_portrait_if_needed(
    db,
    user: Dict[str, Any],
    now_utc: Optional[datetime.datetime] = None,
    *,
    force: bool = False,
    karma_state: Optional[Dict[str, Any]] = None,
    wellness_row: Optional[Dict[str, Any]] = None,
    pantry_rows: Optional[List[Dict[str, Any]]] = None,
    journal_rows: Optional[List[Dict[str, Any]]] = None,
    use_llm: bool = True,
    llm_client_instance: Optional[LLMClient] = None,
) -> Dict[str, Any]:
    """Обновить накопительный портрет пользователя (LLM 3 секции или детерминированный fallback)."""
    now = _naive_utc(now_utc)
    user_id = int(user["id"])
    tz = user.get("timezone") or "UTC"
    local_today = local_date_str(now, tz)

    memory = await repo.get_or_create_profile_memory(db, user_id)
    total_events = await repo.count_karma_events(db, user_id)
    last_ref = _parse_iso(memory.get("last_refreshed_at"))
    events_seen = int(memory.get("events_seen_count") or 0)
    student = is_student_mode(user)
    cached_portrait_low = str(memory.get("portrait_text") or "").lower()

    needs_refresh = (
        force
        or not memory.get("last_refreshed_at")
        or last_ref is None
        or (now - last_ref) > datetime.timedelta(hours=24)
        or (total_events - events_seen) >= 5
        or (student and ("холодильник" in cached_portrait_low or "• еда (" in cached_portrait_low))
    )
    if not needs_refresh:
        return memory

    since_date = (datetime.date.fromisoformat(local_today) - datetime.timedelta(days=14)).isoformat()
    karma_events = await repo.list_karma_events_since(db, user_id, since_date)
    checkins = await repo.list_pulse_checkins_since(db, user_id, since_date)
    if karma_state is None:
        karma_state = await repo.get_or_create_karma_state(db, user_id)
    if wellness_row is None:
        wellness_row = await repo.get_wellness(db, user_id)
    meal_profile = str((dict(wellness_row) if wellness_row else {}).get("meal_profile") or "omnivore")
    student = is_student_mode(user)
    if student:
        pantry_rows = []
    elif pantry_rows is None:
        pantry_rows = rows_to_dicts(await repo.list_pantry_items(db, user_id))
    if journal_rows is None:
        journal_rows = rows_to_dicts(await repo.list_journal_entries(db, user_id, limit=25))

    patterns: List[str] = []
    bullets: List[str] = []

    # 1. Сон и ночной онлайн
    night_catches = sum(1 for e in karma_events if e.get("event_type") == "night_catch")
    sleep_ignores = sum(
        1 for e in karma_events if e.get("domain") == "sleep" and e.get("event_type") == "checkin_ignored"
    )
    sleep_debt = int(karma_state.get("sleep_debt") or 0)
    sleep_streak = int(karma_state.get("sleep_streak") or 0)
    if not is_student_mode(user) and (night_catches >= 1 or sleep_ignores >= 1 or sleep_debt >= 2):
        patterns.append("late_night_drift")
        bullets.append(
            f"• Сон: бывали срывы/поздний онлайн (ночных поимок: {night_catches}, долг сна: {sleep_debt} проп.)."
        )
    elif sleep_streak >= 3:
        patterns.append("sleep_steady")
        bullets.append(f"• Сон: держит график стабильно (серия {sleep_streak}).")
    else:
        bullets.append("• Сон: режим настраивается, явных затяжных срывов пока нет.")

    # 2. Еда и холодильник (строго скрыто в student-режиме)
    if not student:
        food_misses = sum(
            1
            for e in karma_events
            if e.get("domain") == "food" and e.get("event_type") in {"checkin_ignored", "checkin_skip"}
        )
        food_debt = int(karma_state.get("food_debt") or 0)
        diet_label = DIET_LABELS.get(meal_profile, meal_profile)
        pantry_note = f", в холодильнике {len(pantry_rows)} поз." if pantry_rows else ""
        if food_misses >= 2 or food_debt >= 2:
            patterns.append("skips_meals")
            bullets.append(
                f"• Еда ({diet_label}): периодически пропускает приёмы пищи (пропусков: {food_misses}{pantry_note})."
            )
        else:
            bullets.append(
                f"• Еда ({diet_label}): профиль питания активен{pantry_note}."
            )

    # 3. Ритм, переносы и хвосты
    snoozes_total = sum(int(c.get("snooze_count") or 0) for c in checkins)
    rollovers_total = sum(1 for e in karma_events if e.get("event_type") == "rollover")
    tasks_debt = int(karma_state.get("tasks_debt") or 0)
    if snoozes_total >= 3 or tasks_debt >= 2:
        patterns.append("frequent_snoozer")
        bullets.append(
            f"• Ритм: часто откладывает пинги/дела (переносов: {snoozes_total}, переносов на завтра: {rollovers_total})."
        )
    elif int(karma_state.get("tasks_streak") or 0) >= 3:
        patterns.append("steady_executor")
        bullets.append(f"• Ритм: закрывает дела ровно без лишних переносов.")

    # 4. Живые темы и внутренние маркеры из личного дневника владельца
    fatigue_hits = 0
    anxiety_hits = 0
    for j in journal_rows:
        txt = str(j.get("user_text") or "").lower()
        if any(k in txt for k in ("устал", "нет сил", "выгорел", "выжат")):
            fatigue_hits += 1
        if any(k in txt for k in ("трево", "бессон", "не могу уснуть", "тяжело")):
            anxiety_hits += 1
    if fatigue_hits >= 2 or anxiety_hits >= 2:
        patterns.append("needs_low_friction")
        bullets.append(
            "• Состояние: в последних заметках проскакивает усталость/напряжение — лучше предлагать простые шаги до 10–15 мин."
        )
    previous_portrait = str(memory.get("portrait_text") or "").strip()
    prev_contacts = list_user_contacts_and_facts(previous_portrait)
    previous_portrait_no_contacts = _strip_contacts_section(previous_portrait)
    prev_open_threads = _extract_open_thread_lines(previous_portrait_no_contacts)
    recent_reflections = _extract_meaningful_journal_snippets(journal_rows, max_items=6, max_len=140)
    if recent_reflections:
        theme_lines = [
            f"«{r['text']}»" + (f" ({r['date']})" if r.get("date") else "")
            for r in recent_reflections[:3]
        ]
        bullets.append("• Что сейчас на душе/в фокусе: " + "; ".join(theme_lines))

    folded_portrait: Optional[str] = None
    if use_llm:
        client = llm_client_instance or default_llm_client
        folded_portrait = await _fold_cumulative_portrait_llm(
            client,
            previous_portrait=previous_portrait_no_contacts,
            facts_bullets=bullets,
            journal_snippets=recent_reflections,
            student=student,
        )

    if folded_portrait:
        base_portrait_text = _strip_contacts_section(folded_portrait)
    else:
        if prev_open_threads:
            bullets.append("Открытые нити:")
            for th in prev_open_threads[:2]:
                bullets.append(f"• {th}")
        elif recent_reflections:
            bullets.append("Открытые нити:")
            bullets.append(f"• {recent_reflections[0]['text']}")
        base_portrait_text = "\n".join(bullets)

    contacts_block = _format_contacts_section(prev_contacts)
    portrait_text = (
        f"{base_portrait_text}\n\n{contacts_block}".strip()
        if contacts_block
        else base_portrait_text
    )
    patterns_json = json.dumps(patterns, ensure_ascii=False)
    await repo.update_profile_memory(
        db,
        user_id,
        portrait_text=portrait_text,
        patterns_json=patterns_json,
        last_refreshed_at=now.isoformat(),
        events_seen_count=total_events,
    )
    return {
        "user_id": user_id,
        "portrait_text": portrait_text,
        "patterns_json": patterns_json,
        "last_refreshed_at": now.isoformat(),
        "events_seen_count": total_events,
    }


async def build_user_day_snapshot(
    db,
    user: Dict[str, Any],
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Собрать единый снимок дня пользователя для ИИ-мозга и ситуативных советов."""
    now = _naive_utc(now_utc)
    user_id = int(user["id"])
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    local_hhmm = format_time_local(now, tz)
    local_hour = int(local_hhmm.split(":")[0])

    wake_hhmm, sleep_hhmm, is_weekend = pulse_service.get_effective_schedule(user, local_date)
    mins_to_sleep = _minutes_until_sleep(local_hhmm, wake_hhmm, sleep_hhmm)

    karma_state = await repo.get_or_create_karma_state(db, user_id)
    score = int(karma_state.get("score") if karma_state.get("score") is not None else 70)
    student = is_student_mode(user)
    karma_mode = karma_service.get_karma_mode(score, user)
    sick_active = karma_service.is_sick_freeze_active(user, now)

    checkins = await repo.list_pulse_checkins_for_date(db, user_id, local_date)
    slot_status = {str(c.get("slot_key")): str(c.get("status")) for c in checkins
                   if not student or c.get("slot_key") not in {"lunch", "dinner"}}
    wake_chk = next((c for c in checkins if str(c.get("slot_key")) == "wake"), None)
    late_wake_time = ""
    if wake_chk:
        try:
            wake_meta = json.loads(wake_chk.get("meta_json") or "{}")
            if isinstance(wake_meta, dict):
                late_wake_time = str(wake_meta.get("late_wake_at_local") or "").strip()
        except Exception:
            late_wake_time = ""

    await repo.sync_overdue_day_plan_items(db, user_id, local_date)
    plan_rows = rows_to_dicts(await repo.list_day_plan_items(db, user_id, local_date))
    pending_tasks = [p for p in plan_rows if not p.get("done")]
    done_tasks_count = sum(1 for p in plan_rows if p.get("done"))
    journal_rows = rows_to_dicts(await repo.list_journal_entries(db, user_id, limit=25))
    idea_rows = [j for j in journal_rows if j.get("entry_type") == "idea"][:6]
    diary_rows = [j for j in journal_rows if j.get("entry_type") == "diary"][:5]
    if len(journal_rows) >= 25:
        if len(idea_rows) < 6:
            idea_rows = rows_to_dicts(await repo.list_journal_entries(db, user_id, entry_type="idea", limit=6))
        if len(diary_rows) < 5:
            diary_rows = rows_to_dicts(await repo.list_journal_entries(db, user_id, entry_type="diary", limit=5))
    active_ideas = [
        str(j.get("title") or j.get("user_text") or "").strip()
        for j in idea_rows
        if str(j.get("title") or j.get("user_text") or "").strip()
    ]
    today_diary = [
        str(j.get("title") or j.get("user_text") or "").strip()
        for j in diary_rows
        if str(j.get("entry_date") or "") == local_date
        and str(j.get("title") or j.get("user_text") or "").strip()
    ]
    recent_journal_snippets = _extract_meaningful_journal_snippets(
        journal_rows, max_items=6, max_len=160
    )

    reminders = rows_to_dicts(await repo.list_custom_reminders(db, user_id))
    events_today = await calendar_service.get_unified_events_for_date(db, user_id, local_date)
    tomorrow_date = (datetime.date.fromisoformat(local_date) + datetime.timedelta(days=1)).isoformat()
    events_tomorrow = await calendar_service.get_unified_events_for_date(db, user_id, tomorrow_date)
    wellness = await repo.get_wellness(db, user_id)
    wellness_dict = dict(wellness) if wellness else {}
    meal_profile = str(wellness_dict.get("meal_profile") or "omnivore")
    meal_times = str(wellness_dict.get("meal_times") or "13:00,19:00").strip() or "13:00,19:00"
    if student:
        pantry_rows_arg: Optional[List[Dict[str, Any]]] = []
        pantry_rows: List[Dict[str, Any]] = []
        shopping_rows: List[Dict[str, Any]] = []
        meal_plan_today: List[Dict[str, Any]] = []
    else:
        pantry_rows = rows_to_dicts(await repo.list_pantry_items(db, user_id))
        pantry_rows_arg = pantry_rows
        shopping_rows = [
            r for r in rows_to_dicts(await repo.list_shopping_items(db, user_id, scope="household"))
            if not r.get("is_bought")
        ]
        raw_meal_plan = rows_to_dicts(await repo.get_meal_plan_for_date(db, user_id, local_date))
        meal_plan_today = await kitchen_ai.filter_meal_plan_rows_for_user(
            db, user_id, raw_meal_plan, profile=meal_profile
        )
    activity_level = str(user.get("activity_level") or "").strip().lower()
    disabled_pulse_slots = sorted(get_disabled_pulse_slots(user))
    pantry_expired_count = 0
    if not student:
        for p in pantry_rows:
            exp = str(p.get("expires_at") or "").strip()
            if exp and exp < local_date:
                pantry_expired_count += 1

    last_assistant_turn = ""
    try:
        dialog_turns = await repo.get_dialog_history(db, user_id, max_age_sec=20 * 60, now_utc=now)
        for turn in reversed(dialog_turns):
            if str(turn.get("role") or "") == "assistant" and str(turn.get("text") or "").strip():
                last_assistant_turn = str(turn.get("text") or "").strip()[:240]
                break
    except Exception:
        last_assistant_turn = ""

    month_spent = 0.0
    monthly_limit = user.get("monthly_limit")
    if not student:
        local_d_obj = datetime.date.fromisoformat(local_date)
        month_start = local_d_obj.replace(day=1).isoformat()
        next_day_excl = (local_d_obj + datetime.timedelta(days=1)).isoformat()
        month_spent = float(await repo.expenses_between(db, user_id, month_start, next_day_excl) or 0.0)

    memory = await refresh_user_portrait_if_needed(
        db,
        user,
        now_utc=now,
        karma_state=karma_state,
        wellness_row=wellness or {},
        pantry_rows=pantry_rows_arg,
        journal_rows=journal_rows,
    )
    try:
        patterns = json.loads(memory.get("patterns_json") or "[]")
        if not isinstance(patterns, list):
            patterns = []
    except Exception:
        patterns = []
    if student:
        patterns = [p for p in patterns if p != "late_night_drift"]

    nutrition_advice: Optional[Dict[str, Any]] = None
    body_trend: Optional[Dict[str, Any]] = None
    week_workouts: Optional[Dict[str, Any]] = None
    equipment: List[str] = []
    if not student:
        body_trend = await repo.body_metrics_trend(db, user_id, days=30)
        week_workouts = await repo.workout_stats_week(db, user_id, local_date)
        equipment = repo.get_user_equipment(user)
        nutrition_advice = await fitness_nutrition.get_daily_nutrition_advice(
            db,
            user,
            now_utc=now,
            wellness=wellness or {},
            workout_stats=week_workouts,
            latest_weight=body_trend.get("latest"),
        )

    return {
        "local_date": local_date,
        "local_time": local_hhmm,
        "local_hour": local_hour,
        "timezone": tz,
        "is_weekend": is_weekend,
        "wake_up_time": wake_hhmm,
        "sleep_time": sleep_hhmm,
        "minutes_to_sleep": mins_to_sleep,
        "sleep_confirmed": bool(user.get("sleep_confirmed_at")),
        "sick_freeze_active": sick_active,
        "karma_score": score,
        "karma_mode": karma_mode,
        "karma_state": karma_state,
        "slot_status": slot_status,
        "late_wake_time": late_wake_time,
        "pending_tasks": pending_tasks,
        "done_tasks_count": done_tasks_count,
        "reminders": reminders[:5],
        "events_today": events_today[:8],
        "events_tomorrow": events_tomorrow[:5],
        "pantry_items": [] if student else pantry_rows,
        "pantry_active_count": 0 if student else len(pantry_rows),
        "pantry_expired_count": 0 if student else pantry_expired_count,
        "shopping_unbought": [] if student else shopping_rows,
        "meal_plan_today": [] if student else meal_plan_today,
        "meal_profile": meal_profile,
        "meal_times": meal_times,
        "activity_level": activity_level,
        "disabled_pulse_slots": disabled_pulse_slots,
        "last_assistant_turn": last_assistant_turn,
        "student_mode": student,
        "karma_enabled": is_karma_enabled(user),
        "mod_kitchen": is_module_enabled(user, "kitchen"),
        "mod_home": is_module_enabled(user, "home"),
        "mod_wellness": is_module_enabled(user, "wellness"),
        "weight_goal": str(user.get("weight_goal") or "loss"),
        "coach_mode": str(user.get("coach_mode") or "balanced"),
        "coach_directive": fitness_nutrition.get_coach_directive(user, student=student),
        "nutrition_advice": nutrition_advice,
        "body_trend": body_trend,
        "week_workouts": week_workouts,
        "equipment": equipment,
        "portrait_text": memory.get("portrait_text") or "",
        "open_thread": extract_open_thread(memory.get("portrait_text") or ""),
        "contacts_and_facts": list_user_contacts_and_facts(memory.get("portrait_text") or ""),
        "patterns": patterns,
        "active_ideas": active_ideas,
        "today_diary": today_diary[:3],
        "recent_journal_snippets": recent_journal_snippets,
        "month_spent": month_spent,
        "monthly_limit": monthly_limit,
    }


def _format_nutrition_block(snapshot: Dict[str, Any]) -> List[str]:
    lines: List[str] = []
    if snapshot.get("mod_kitchen", True):
        pantry_items = snapshot.get("pantry_items") or []
        pantry_names = [str(p.get("name") or "") for p in pantry_items[:12] if p.get("name")]
        pantry_str = ", ".join(pantry_names) if pantry_names else "пусто"
        total_pantry = int(snapshot.get("pantry_active_count") or len(pantry_items))
        exp_cnt = int(snapshot.get("pantry_expired_count") or 0)
        pantry_meta = f" (всего {total_pantry} поз." + (f", просрочено {exp_cnt}" if exp_cnt > 0 else "") + ")" if total_pantry > 0 else ""
        shop_names = [str(s.get("item_name") or "") for s in snapshot["shopping_unbought"][:6] if s.get("item_name")]
        shop_str = ", ".join(shop_names) if shop_names else "пусто"
        meal_times = str(snapshot.get("meal_times") or "").strip()
        times_note = f", время еды: {meal_times}" if meal_times else ""

        lines.append(
            f"Питание: {DIET_LABELS.get(snapshot['meal_profile'], snapshot['meal_profile'])}{times_note}. "
            f"Холодильник: {pantry_str}{pantry_meta}. Покупки: {shop_str}."
        )
    if not snapshot.get("mod_wellness", True):
        return lines
    if snapshot.get("coach_directive"):
        lines.append(str(snapshot["coach_directive"]))
    n_adv = snapshot.get("nutrition_advice")
    if isinstance(n_adv, dict):
        tgt = n_adv.get("targets") or {}
        eat = n_adv.get("eaten") or {}
        if not tgt.get("mindful_mode"):
            lines.append(
                f"КБЖУ сегодня: съедено {int(round(eat.get('kcal') or 0))}/{int(tgt.get('kcal') or 0)} ккал "
                f"(ориентир под цель «{tgt.get('goal_label', '')}»; "
                f"расход поддержания TDEE ~{int(tgt.get('tdee') or 0)} ккал, базовый обмен BMR ~{int(tgt.get('bmr') or 0)} ккал; "
                f"Б {eat.get('protein_g', 0):g}/{tgt.get('protein_g', 0)}г, "
                f"Ж {eat.get('fat_g', 0):g}/{tgt.get('fat_g', 0)}г, "
                f"У {eat.get('carbs_g', 0):g}/{tgt.get('carbs_g', 0)}г). "
                f"{n_adv.get('summary_line', '')}"
            )
        eaten_meals = n_adv.get("meals") or []
        if eaten_meals:
            meal_items_str = ", ".join(
                f"{m.get('title')} (~{int(round(float(m.get('kcal') or 0)))} ккал)"
                for m in eaten_meals[:6]
                if m.get("title")
            )
            if meal_items_str:
                lines.append(f"Съедено сегодня: {meal_items_str}.")
    return lines


def _format_body_trend_block(snapshot: Dict[str, Any]) -> List[str]:
    lines: List[str] = []
    trend = snapshot.get("body_trend") or {}
    latest_w = trend.get("latest") if isinstance(trend, dict) else None
    if isinstance(latest_w, dict) and latest_w.get("weight"):
        w_val = float(latest_w["weight"])
        w_bits = [f"{w_val:.1f} кг"]
        if latest_w.get("body_fat_pct") is not None:
            bf_val = float(latest_w["body_fat_pct"])
            w_bits.append(f"жир {bf_val:.1f}%")
            if 5.0 <= bf_val <= 60.0:
                w_bits.append(f"сухая масса {round(w_val * (1.0 - bf_val / 100.0), 1)} кг")
        if latest_w.get("muscle_mass_kg") is not None:
            w_bits.append(f"мышцы {float(latest_w['muscle_mass_kg']):.1f} кг")
        if latest_w.get("water_pct") is not None:
            w_bits.append(f"вода {float(latest_w['water_pct']):.1f}%")
        if latest_w.get("visceral_fat") is not None:
            w_bits.append(f"висц. жир {float(latest_w['visceral_fat']):g}")
        if latest_w.get("bmi") is not None:
            w_bits.append(f"ИМТ {float(latest_w['bmi']):.1f}")
        if trend.get("fat_delta") is not None:
            w_bits.append(f"жир за {trend.get('days', 30)}д {float(trend['fat_delta']):+.1f}%")
        raw_wc = _parse_iso(latest_w.get("created_at"))
        if raw_wc is not None:
            today_d = datetime.date.fromisoformat(snapshot["local_date"])
            days_ago = max(0, (today_d - raw_wc.date()).days)
            w_bits.append(f"замер {days_ago} дн. назад")
        lines.append("Тело/весы: " + ", ".join(w_bits) + ".")
    wk = snapshot.get("week_workouts") or {}
    eq = snapshot.get("equipment") or []
    act_lvl = str(snapshot.get("activity_level") or "").strip().lower()
    if act_lvl and act_lvl in fitness_nutrition.ACTIVITY_MULTIPLIERS:
        lines.append(f"Активность: {fitness_nutrition.ACTIVITY_MULTIPLIERS[act_lvl][0]} ({act_lvl}).")
    if eq or int(wk.get("count") or 0) > 0:
        lines.append(
            f"Спорт: инвентарь [{fitness_nutrition.format_equipment_labels(eq)}], "
            f"за 7 дн. тренировок: {int(wk.get('count') or 0)} ({int(wk.get('total_minutes') or 0)} мин)."
        )
    return lines


def _format_calendar_block(snapshot: Dict[str, Any]) -> List[str]:
    lines: List[str] = []
    events_today = snapshot.get("events_today") or []
    if events_today:
        ev_parts = [
            ("весь день" if e.get("is_all_day") else f"{e.get('start_time')}–{e.get('end_time')}")
            + f" {e.get('title')}"
            for e in events_today[:5]
        ]
        lines.append("Календарь сегодня: " + "; ".join(ev_parts) + ".")
    events_tomorrow = snapshot.get("events_tomorrow") or []
    if events_tomorrow:
        tom_parts = [
            ("весь день" if e.get("is_all_day") else f"{e.get('start_time')}–{e.get('end_time')}")
            + f" {e.get('title')}"
            for e in events_tomorrow[:5]
        ]
        lines.append("Календарь завтра: " + "; ".join(tom_parts) + ".")
        early_tom = [
            e
            for e in events_tomorrow
            if not e.get("is_all_day") and str(e.get("start_time") or "99:99") < "10:00"
        ]
        if early_tom:
            e0 = early_tom[0]
            lines.append(f"Раннее событие завтра: {e0.get('start_time')} {e0.get('title')}.")
    return lines


def format_context_for_llm(snapshot: Dict[str, Any]) -> str:
    """Сформировать компактный контекст жизни пользователя и директиву тона для LLM."""
    mode = snapshot["karma_mode"]
    student = bool(snapshot.get("student_mode"))
    mode_code = mode["code"]
    score = snapshot["karma_score"]
    state = snapshot["karma_state"]

    tone_directives = {
        "proud": "Тон ответа: 💚 тёплый, искренне радуешься за человека и поддерживаешь его темп.",
        "care": "Тон ответа: 🙂 спокойная, тёплая забота живым человеческим языком, без шаблонов.",
        "strict": "Тон ответа: 🧡 честная опора — тепло и прямолинейно, без нотаций, стыда и припоминания долгов.",
        "alarm": "Тон ответа: 🤍 бережный перезапуск — спокойно, без давления, КАПСА и чувства вины, один маленький шаг.",
    }
    if student:
        tone_directives["strict"] = "Тон ответа: спокойный, бережный, без давления, стыда и нотаций."
        tone_directives["alarm"] = tone_directives["strict"]

    debts = []
    for k, label in (("sleep", "сон"), ("food", "еда"), ("tasks", "дела"), ("hygiene", "гигиена")):
        val = int(state.get(f"{k}_debt") or 0)
        if val > 0:
            debts.append(f"{label}={val}")
    debts_str = ", ".join(debts) if debts else "нет"

    pending = [str(t.get("title") or "") for t in snapshot["pending_tasks"][:6] if t.get("title")]
    pending_str = "; ".join(pending) if pending else "нет открытых задач"

    slot_st = snapshot.get("slot_status") or {}
    ate_note = "" if student else (
        "обед/ужин закрыт"
        if slot_st.get("lunch") == "done" or slot_st.get("dinner") == "done"
        else "еда сегодня ещё не отмечена"
    )
    mins_left = int(snapshot.get("minutes_to_sleep") or 0)
    sleep_left_str = (
        f"через {mins_left} мин"
        if mins_left >= 0
        else f"просрочен на {abs(mins_left)} мин!"
    )

    pulse_core = (
        "спокойный ритм дня"
        if student
        else f"{ate_note}, {'ночной отбой=подтверждён' if snapshot.get('sleep_confirmed') else 'ночной отбой=нет'}"
    )
    if snapshot.get("late_wake_time"):
        pulse_core += f", поздний подъём отмечен в {snapshot['late_wake_time']}"
    disabled_slots = snapshot.get("disabled_pulse_slots") or []
    if disabled_slots:
        pulse_core += f", отключены слоты: {', '.join(str(s) for s in disabled_slots)}"
    karma_on = bool(snapshot.get("karma_enabled", True))
    if student:
        karma_line = f"Тон: спокойный бережный ритм (ученик). {tone_directives.get('strict', '')}"
    elif karma_on:
        karma_line = f"Карма: {score}/100 ({mode['emoji']} {mode['label']}), долги: {debts_str}. {tone_directives.get(mode_code, '')}"
    else:
        karma_line = (
            "Режим: спокойный (карма отключена — не упоминай баллы кармы/долги и не используй строгий тон или КАПС)."
        )
    lines = [
        "=== Снимок дня пользователя ===",
        f"Сейчас: {snapshot['local_date']} {snapshot['local_time']} ({snapshot['timezone']}), подъём {snapshot['wake_up_time']}, отбой {snapshot['sleep_time']} ({sleep_left_str}).",
        karma_line,
        f"Пульс: {pulse_core}, ЧП-заморозка={'да' if snapshot.get('sick_freeze_active') else 'нет'}.",
        f"Задачи на сегодня (открыто {len(snapshot['pending_tasks'])}, закрыто {snapshot['done_tasks_count']}): {pending_str}.",
    ]
    if student:
        lines.append("Профиль: ученик. Тон спокойный и бережный; не дави, не стыди и не используй нотации или КАПС.")
    else:
        lines.extend(_format_nutrition_block(snapshot))
        lines.extend(_format_body_trend_block(snapshot))

    meal_plan_today = snapshot.get("meal_plan_today") or []
    if meal_plan_today:
        slot_names = {"breakfast": "завтрак", "lunch": "обед", "dinner": "ужин"}
        meal_parts = [
            f"{slot_names.get(str(m.get('meal_slot')), m.get('meal_slot'))} — {m.get('title')}"
            + (" ✓" if m.get("status") == "cooked" else "")
            for m in meal_plan_today
            if m.get("title")
        ]
        if meal_parts:
            lines.append("Меню на сегодня: " + ", ".join(meal_parts) + ".")

    lines.extend(_format_calendar_block(snapshot))

    reminders = snapshot.get("reminders") or []
    if reminders:
        rem_parts = [
            f"{r.get('reminder_time') or '--:--'} {r.get('title')}"
            for r in reminders[:5]
            if r.get("title")
        ]
        if rem_parts:
            lines.append("Напоминания: " + "; ".join(rem_parts) + ".")
    if not student and snapshot.get("mod_home", True):
        m_spent = float(snapshot.get("month_spent") or 0.0)
        m_lim = snapshot.get("monthly_limit")
        if m_spent > 0 or m_lim:
            lim_txt = f" / лимит {float(m_lim):.0f} ₽" if m_lim else ""
            lines.append(f"Финансы за месяц: потрачено {m_spent:.0f} ₽{lim_txt}.")
    if snapshot.get("today_diary"):
        lines.append("Заметки дня: " + "; ".join(snapshot["today_diary"][:3]) + ".")
    recent_snippets = snapshot.get("recent_journal_snippets") or []
    if recent_snippets:
        lines.append("Недавние записи дневника пользователя (личная память — откликайся бережно и по делу, не цитируй механически):")
        for snip in recent_snippets[:6]:
            d_part = f"[{snip.get('date')}] " if snip.get("date") else ""
            lines.append(f"- {d_part}{snip.get('text', '')}")
    last_ev = str(state.get("last_event_summary") or "").strip() if (karma_on and not student) else ""
    if last_ev:
        lines.append(f"Последнее событие кармы: {last_ev}.")
    if snapshot.get("portrait_text"):
        portrait_clean = _strip_contacts_section(str(snapshot["portrait_text"]))
        if portrait_clean:
            lines.append("Портрет привычек:\n" + portrait_clean)
    contacts_and_facts = snapshot.get("contacts_and_facts") or []
    if contacts_and_facts:
        c_parts = [f"{it['key']} — {it['value']}" for it in contacts_and_facts[:12]]
        lines.append("Сохранённые контакты и факты: " + "; ".join(c_parts) + ".")
    open_thread = str(snapshot.get("open_thread") or "").strip()
    if open_thread:
        lines.append(f"Открытая нить для бережного вопроса: {open_thread}")
    if snapshot.get("active_ideas"):
        lines.append("Активные идеи и цели пользователя: " + "; ".join(snapshot["active_ideas"][:6]) + ".")
    if snapshot.get("last_assistant_turn"):
        lines.append("Последний ответ HiDL: " + str(snapshot["last_assistant_turn"]).replace("\n", " ")[:240])
    return "\n".join(lines)


def format_portrait_card(
    user: Dict[str, Any],
    memory: Dict[str, Any],
    karma_state: Dict[str, Any],
) -> str:
    """Сформировать HTML-карточку «🧠 Портрет привычек» для Telegram."""
    score = int(karma_state.get("score") if karma_state.get("score") is not None else 70)
    mode = karma_service.get_karma_mode(score, user)
    portrait = str(memory.get("portrait_text") or "").strip()
    refreshed = str(memory.get("last_refreshed_at") or "")[:16].replace("T", " ")

    lines = [
        "<b>🧠 Портрет привычек HiDL</b>",
        f"{mode['emoji']} Сейчас карма: <b>{score}/100</b> ({html.escape(mode['label'])})",
        "",
    ]
    if portrait:
        lines.append(html.escape(portrait))
    else:
        lines.append("Пока мало истории — закрой пару чек-инов и я соберу живые паттерны.")
    if refreshed:
        lines.append("")
        lines.append(f"<i>Обновлено: {html.escape(refreshed)} UTC</i>")
    return "\n".join(lines)
