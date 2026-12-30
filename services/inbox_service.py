"""Сервис обработки входящих голосовых и свободных текстовых сообщений."""

from __future__ import annotations

import asyncio
import datetime
import difflib
import html
import inspect
import json
import re
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable, Optional, Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from db import repositories as repo
from llm_client import LLMClient, client as default_llm_client
from services import (
    advice_service,
    calendar_service,
    context_builder,
    day_agent_service,
    ea_agent_service,
    fitness_nutrition,
    karma_service,
    kitchen_ai,
    life_vault_service,
    pulse_service,
    stt,
    wardrobe_service,
)
from services.inbox_parser import (
    InboxParseResult,
    ParsedInboxItem,
    analyze_inbox_text,
    compute_one_time_last_sent,
    is_disrupted_routine_signal,
    is_explicit_recipe_capture,
    is_meal_profile_change_signal,
    is_sick_signal,
    normalize_text_with_vocab,
    resolve_temporal_expression,
)
from utils.logger import log_error
from utils.pantry import format_quantity
from utils.rows import rows_to_dicts
from utils.sender import clamp_telegram_text
from utils.time import format_date_display, format_time_local, local_date_str, parse_hhmm, utc_now
from utils.profile import MODULE_META, is_karma_enabled, is_module_enabled, is_student_mode

from services.inbox_formatting import (  # noqa: F401
    KIND_LABELS,
    _DIARY_FATIGUE_RE,
    _ITEM_KIND_TO_MODULE,
    _esc,
    _format_action_line,
    _format_amount,
    _load_payload,
    _voice_prefix_line,
    build_inbox_keyboard,
    render_inbox_summary,
)
from services.inbox_pantry_helpers import (  # noqa: F401
    _COMMA_SPLIT_RE,
    _EXPLICIT_DISABLE_CMD_RE,
    _HABIT_DISABLE_BREAKFAST_RE,
    _HABIT_DISABLE_DINNER_RE,
    _HABIT_DISABLE_LUNCH_RE,
    _ONE_OFF_SKIP_SLOT_RE,
    _PANTRY_KG_G_RE,
    _PANTRY_PER_PACK_WEIGHT_RE,
    _PANTRY_TOTAL_WEIGHT_RE,
    _SLOT_CLAUSE_SPLIT_RE,
    _SLOT_META_ONLY_RE,
    _TOKEN_WORD_RE,
    _build_meal_raw_for_parse,
    _compute_end_hhmm,
    _extract_habitual_disabled_meal_slots,
    _merge_meal_times_slot,
    _resolve_pantry_qty_unit,
    _strip_slot_pref_clauses,
    _text_mentions_vocab,
)
from services.inbox_rollback import (  # noqa: F401
    _ROLLBACK_BY_ID_HANDLERS,
    _ROLLBACK_NO_ID_HANDLERS,
    _delete_action_target,
    _rollback_calendar_event,
    _rollback_custom_reminder_removed,
    _rollback_day_plan_added,
    _rollback_day_plan_removed,
    _rollback_journal_entry,
    _rollback_karma_score,
    _rollback_pantry_added,
    _rollback_pantry_expiry,
    _rollback_pantry_removed,
    _rollback_pulse_checkin,
    _rollback_shopping_list_removed,
    _rollback_user_activity_level,
    _rollback_user_day_off,
    _rollback_user_pulse_slot,
    _rollback_user_recipe,
    _rollback_user_wake_updated,
    _rollback_wellness_meal_times,
    _rollback_workout_log,
)


_PUNCT_ONLY_STRIP_RE = re.compile(r"[^\w\s]+")
_WHITESPACE_COLLAPSE_RE = re.compile(r"\s+")
_PANTRY_EXPIRY_NUM_UNIT_PREFIX_RE = re.compile(
    r"^(?:один|одно|одна|одну|два|две|три|четыре|пять|шесть|пол|половину|половинку|\d+(?:[.,]\d+)?)\s*"
    r"(?:шт\.?|штук[аи]?|г|гр|грамм\w*|кг|мл|л)?\s+",
    re.IGNORECASE,
)

_PANTRY_EATEN_FALLBACK_RE = re.compile(
    r"(?iu)^(?:я\s+|мы\s+|уже\s+|только\s+что\s+)?(?:съел|доел|выпил|поел|позавтракал|пообедал|поужинал|перекусил)\b"
)
_WORKOUT_DUR_MIN_RE = re.compile(r"(\d+)\s*(?:мин\w*|м)\b")
_WORKOUT_DUR_HR_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:час\w*|ч)\b")
_EXCLUDED_TERM_RE = re.compile(r"(?iu)\bбез\s+([а-яёa-z-]+)")
_IDEA_LINE_NUM_PREFIX_RE = re.compile(r"^\s*\d+[\).]\s*")
_IDEA_NAME_SPLIT_RE = re.compile(r"[·—–-]")
_TODAY_FOOD_MORNING_RE = re.compile(
    r"(?iu)\b(?:завтрак\w*|поесть|съесть|покушать|приготов\w*|холодильник\w*|из\s+того\s+что\s+(?:есть\s+)?дома)\b"
)
_SHOPPING_GAP_QUERY_RE = re.compile(
    r"(?iu)(?:не\s+хвата|чего\s+(?:нет|мало)|докупить|на\s+(?:пару|ближайш\w+)\s+дн|заш[её]л\w*\s+в\s+магазин)"
)
_WRAPUP_MARKER_RE = re.compile(r"(?iu)(?:\bитог\w*|\bдень\s+был|\bподвест\w*\s+итог)")
_TOMORROW_PRIO_MARKER_RE = re.compile(r"(?iu)(?:\bна\s+завтра\b|\bприоритет\w*|\bглавн\w*\s+дел)")



@dataclass
class InboxProcessOutcome:
    inbox_id: int
    status: str
    is_duplicate: bool
    source: str
    raw_text: str = ""
    actions: list[dict[str, Any]] = field(default_factory=list)
    clarifications: list[dict[str, Any]] = field(default_factory=list)
    llm_error: Optional[str] = None
    stt_error: Optional[str] = None
    used_llm: bool = False
    reply_text: str = ""
    reply_markup: Optional[InlineKeyboardMarkup] = None
    media_file_ids: list[str] = field(default_factory=list)






async def commit_pending_meal(
    db,
    user: dict[str, Any],
    pending: dict[str, Any],
    *,
    mult: float = 1.0,
    status: str = "committed",
    refined_meal: Optional[dict[str, Any]] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> dict[str, Any]:
    """Зафиксировать pending-черновик еды (целиком, полпорции или после уточнения) в meal_logs."""
    now = now_utc or utc_now()
    uid = int(user["id"])
    tz = user.get("timezone") or "UTC"
    local_date = str(pending.get("local_date") or local_date_str(now, tz))
    est = refined_meal or pending.get("estimated") or {}
    m_mult = max(0.25, min(4.0, float(mult or 1.0)))

    title = str(est.get("title") or pending.get("title") or "Приём пищи").strip()
    if m_mult != 1.0 and refined_meal is None and f"{m_mult:g}" not in title:
        title = f"{title} ({m_mult:g} порц.)"
    kcal = int(round(max(0.0, float(est.get("kcal") or 0) * m_mult)))
    protein_g = round(max(0.0, float(est.get("protein_g") or 0) * m_mult), 1)
    fat_g = round(max(0.0, float(est.get("fat_g") or 0) * m_mult), 1)
    carbs_g = round(max(0.0, float(est.get("carbs_g") or 0) * m_mult), 1)
    slot = str(est.get("meal_slot") or pending.get("meal_slot") or "snack")
    base_src = str(est.get("lookup_source") or pending.get("source") or "voice")
    src = f"{base_src}_approx" if status == "auto_committed" and "approx" not in base_src else base_src

    meal_id = await repo.add_meal_log(
        db,
        uid,
        local_date,
        title,
        meal_slot=slot,
        servings=m_mult,
        kcal=kcal,
        protein_g=protein_g,
        fat_g=fat_g,
        carbs_g=carbs_g,
        source=src,
    )
    await repo.resolve_pending_meal(db, int(pending["id"]), status=status, resolved_meal_id=meal_id)

    # Закрываем возможный clarifying-action от исходного сообщения
    if pending.get("inbox_message_id"):
        old_acts = await repo.list_inbox_actions(
            db, uid, int(pending["inbox_message_id"]), include_undone=False
        )
        for act in old_acts:
            if act.get("item_kind") == "pending_meal" and act.get("status") == "clarifying":
                await repo.update_inbox_action(
                    db,
                    uid,
                    int(act["id"]),
                    item_kind="meal_log",
                    target_table="meal_logs",
                    target_id=meal_id,
                    title=title,
                    status="active",
                )
        await _sync_parent_inbox_status(db, uid, int(pending["inbox_message_id"]))

    advice = await fitness_nutrition.get_daily_nutrition_advice(db, user, now_utc=now)
    return {
        "meal_id": meal_id,
        "title": title,
        "kcal": kcal,
        "protein_g": protein_g,
        "fat_g": fat_g,
        "carbs_g": carbs_g,
        "lookup_source": est.get("lookup_source") or "",
        "advice": advice,
    }




async def _get_user_food_vocab(
    db,
    user_id: int,
    *,
    is_student: bool = False,
) -> list[str]:
    if db is None or is_student:
        return []
    terms: list[str] = []
    seen: set[str] = set()
    try:
        pantry_rows = rows_to_dicts(await repo.list_pantry_items(db, int(user_id)))
        for row in pantry_rows[:30]:
            nm = str(row.get("name") or "").strip()
            k = nm.casefold().replace("ё", "е")
            if nm and k not in seen:
                seen.add(k)
                terms.append(nm)
    except Exception:
        pass
    try:
        recipes = await repo.list_user_recipes(db, int(user_id), limit=20)
        for rec in recipes:
            title = str(rec.get("title") or "").strip()
            k = title.casefold().replace("ё", "е")
            if title and k not in seen:
                seen.add(k)
                terms.append(title)
            for ing in rec.get("ingredients") or []:
                if isinstance(ing, dict):
                    iname = str(ing.get("name") or "").strip()
                    ik = iname.casefold().replace("ё", "е")
                    if iname and ik not in seen:
                        seen.add(ik)
                        terms.append(iname)
    except Exception:
        pass
    return terms


    low = text.lower().replace("ё", "е")
    tokens = _TOKEN_WORD_RE.findall(low)
    token_stems = {repo._ru_stem(t) or t for t in tokens if len(t) >= 3}  # noqa: SLF001
    for name in vocab_names:
        for w in _TOKEN_WORD_RE.findall(str(name or "").lower().replace("ё", "е")):
            if len(w) < 3:
                continue
            w_stem = repo._ru_stem(w) or w  # noqa: SLF001
            if w in low or (len(w_stem) >= 3 and w_stem in token_stems):
                return True
    return False


async def _build_stt_prompt_hint(
    db,
    user_id: int,
    *,
    local_date: Optional[str] = None,
    is_student: Optional[bool] = None,
) -> str:
    """Собрать короткую словарную подсказку для STT (<=220 симв.) из холодильника, рецептов и плана дня."""
    if db is None:
        return ""
    uid = int(user_id)
    eff_date = local_date
    eff_student = is_student
    if eff_date is None or eff_student is None:
        try:
            u_row = await repo.get_user(db, uid)
            u_dict = dict(u_row) if u_row else {}
            if eff_student is None:
                eff_student = is_student_mode(u_dict)
            if eff_date is None:
                tz = str(u_dict.get("timezone") or "UTC")
                eff_date = local_date_str(utc_now(), tz)
        except Exception:
            eff_date = eff_date or local_date_str(utc_now(), "UTC")
            eff_student = bool(eff_student)

    candidates: list[str] = []
    if not eff_student:
        try:
            pantry_rows = rows_to_dicts(await repo.list_pantry_items(db, uid))
            candidates.extend(str(p.get("name") or "").strip() for p in pantry_rows[:14])
        except Exception:
            pass
        try:
            recipes = await repo.list_user_recipes(db, uid, limit=12)
            candidates.extend(str(r.get("title") or "").strip() for r in recipes[:10])
        except Exception:
            pass
    try:
        plan_rows = rows_to_dicts(await repo.list_day_plan_items(db, uid, str(eff_date)))
        candidates.extend(str(p.get("title") or "").strip() for p in plan_rows if not p.get("done"))
    except Exception:
        pass

    seen: set[str] = set()
    parts: list[str] = []
    total_len = 0
    for raw_item in candidates:
        item = _WHITESPACE_COLLAPSE_RE.sub(" ", raw_item).strip(" ,.;")
        if len(item) < 2:
            continue
        key = item.casefold().replace("ё", "е")
        if key in seen:
            continue
        sep_len = 2 if parts else 0
        if total_len + sep_len + len(item) > 220:
            if not parts and len(item) > 220:
                parts.append(item[:220].rstrip())
            break
        seen.add(key)
        parts.append(item)
        total_len += sep_len + len(item)
    return ", ".join(parts)[:220]


async def _invoke_stt_callable(
    fn: Callable[..., Any],
    audio_bytes: bytes,
    *,
    filename: str,
    mime_type: str,
    prompt_hint: str = "",
) -> Any:
    kwargs: dict[str, Any] = {"filename": filename, "mime_type": mime_type}
    accepts_hint = False
    try:
        sig = inspect.signature(fn)
        accepts_hint = "prompt_hint" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
    except (TypeError, ValueError):
        accepts_hint = bool(prompt_hint)
    if accepts_hint and (prompt_hint or "prompt_hint" in getattr(sig, "parameters", {})):
        kwargs["prompt_hint"] = prompt_hint
    try:
        res = fn(audio_bytes, **kwargs)
        return await res if inspect.isawaitable(res) else res
    except TypeError:
        kwargs.pop("prompt_hint", None)
        res = fn(audio_bytes, **kwargs)
        return await res if inspect.isawaitable(res) else res


async def _persist_meal_item(
    db,
    user: dict[str, Any],
    inbox_row: dict[str, Any],
    *,
    source_quote: str,
    title_hint: str,
    local_date: str,
    now_utc: datetime.datetime,
    llm_client_instance: Optional[LLMClient] = None,
    allow_clarification: bool = True,
    is_single_item: bool = False,
    meal_slot_hint: str = "",
    pre_parsed_meal: Optional[dict[str, Any]] = None,
) -> int:
    uid = int(user["id"])
    inbox_id = int(inbox_row["id"])
    source = str(inbox_row.get("source") or "text")
    chat_id = int(inbox_row.get("chat_id") or 0)
    raw_for_parse, sq, th = _build_meal_raw_for_parse(
        inbox_row, source_quote=source_quote, title_hint=title_hint, is_single_item=is_single_item
    )
    vocab = await _get_user_food_vocab(db, uid, is_student=is_student_mode(user))
    vocab_replacements: list[tuple[str, str]] = []
    if vocab:
        raw_for_parse, vocab_replacements = normalize_text_with_vocab(raw_for_parse, vocab)
        th, _ = normalize_text_with_vocab(th, vocab)

    if isinstance(pre_parsed_meal, dict):
        parsed_meal = dict(pre_parsed_meal)
    else:
        parsed_meal = await fitness_nutrition.parse_meal_input(
            raw_text=raw_for_parse,
            llm_client_instance=llm_client_instance,
            db=db,
            user_id=uid,
            allow_clarification=allow_clarification,
            allow_web_lookup=True,
            title_hint=th,
            meal_slot_hint=meal_slot_hint,
        )
    if (
        not parsed_meal.get("used_llm")
        and parsed_meal.get("needs_clarification")
        and (vocab_replacements or _text_mentions_vocab(raw_for_parse, vocab))
        and "Что именно было в тарелке" in str(parsed_meal.get("clarification_question") or "")
    ):
        parsed_meal["needs_clarification"] = False
        parsed_meal["clarification_question"] = ""
    if not parsed_meal.get("ok"):
        parsed_meal = {
            "ok": True,
            "title": title_hint or raw_for_parse[:60] or "Приём пищи",
            "meal_slot": fitness_nutrition.infer_meal_slot(raw_for_parse, category_hint=meal_slot_hint),
            "kcal": 250,
            "protein_g": 10.0,
            "fat_g": 9.0,
            "carbs_g": 30.0,
            "estimated": True,
            "needs_clarification": False,
        }

    meal_title = str(parsed_meal.get("title") or title_hint or "Приём пищи").strip()
    if len(th) >= 3 and (
        meal_title.startswith(f"{th}.")
        or (len(raw_for_parse) > 70 and meal_title == raw_for_parse[:70])
    ):
        meal_title = th[:70]
    meal_slot = str(parsed_meal.get("meal_slot") or "snack")
    if meal_slot == "snack":
        meal_slot = fitness_nutrition.infer_meal_slot(raw_for_parse, category_hint=meal_slot_hint, default="snack")
    if allow_clarification and parsed_meal.get("needs_clarification") and parsed_meal.get("clarification_question"):
        pending_id = await repo.create_pending_meal_clarification(
            db,
            uid,
            chat_id,
            local_date,
            raw_for_parse,
            meal_title,
            meal_slot,
            parsed_meal,
            str(parsed_meal["clarification_question"]),
            source=source,
            inbox_message_id=inbox_id,
            auto_commit_minutes=10,
            now_utc=now_utc,
        )
        return await repo.create_inbox_action(
            db,
            user_id=uid,
            inbox_message_id=inbox_id,
            item_kind="pending_meal",
            target_table="pending_meal_clarifications",
            target_id=pending_id,
            title=meal_title,
            source_quote=source_quote,
            payload={
                "pending_meal_id": pending_id,
                "title": meal_title,
                "kcal": parsed_meal.get("kcal", 0),
                "protein_g": parsed_meal.get("protein_g", 0),
                "fat_g": parsed_meal.get("fat_g", 0),
                "carbs_g": parsed_meal.get("carbs_g", 0),
                "question": parsed_meal.get("clarification_question", ""),
            },
            status="clarifying",
        )

    eff_src = str(parsed_meal.get("lookup_source") or source)
    meal_id = await repo.add_meal_log(
        db,
        uid,
        local_date,
        meal_title,
        meal_slot=meal_slot,
        kcal=float(parsed_meal.get("kcal") or 0),
        protein_g=float(parsed_meal.get("protein_g") or 0),
        fat_g=float(parsed_meal.get("fat_g") or 0),
        carbs_g=float(parsed_meal.get("carbs_g") or 0),
        source=eff_src,
    )
    await pulse_service.close_open_food_pulse_slot(db, user, meal_slot, now_utc=now_utc)
    advice = await fitness_nutrition.get_daily_nutrition_advice(db, user, now_utc=now_utc)
    rem_line = ""
    if not advice["targets"].get("mindful_mode"):
        rem = advice["remaining"]
        rem_line = f"Остаток: {rem['kcal']} ккал · Б +{rem['protein_g']} г"
    pantry_matches = []
    if str(user.get("profile_mode") or "adult") != "student":
        pantry_rows = rows_to_dicts(await repo.list_pantry_items(db, uid))
        pantry_matches = kitchen_ai.find_pantry_matches_for_meal_text(
            pantry_rows, f"{raw_for_parse} {meal_title}", limit=3
        )
    return await repo.create_inbox_action(
        db,
        user_id=uid,
        inbox_message_id=inbox_id,
        item_kind="meal_log",
        target_table="meal_logs",
        target_id=meal_id,
        title=meal_title,
        source_quote=source_quote,
        payload={
            "kcal": parsed_meal.get("kcal", 0),
            "protein_g": parsed_meal.get("protein_g", 0),
            "fat_g": parsed_meal.get("fat_g", 0),
            "carbs_g": parsed_meal.get("carbs_g", 0),
            "lookup_source": parsed_meal.get("lookup_source") or "",
            "source": eff_src,
            "remaining_line": rem_line,
            "pantry_matches": pantry_matches,
        },
        status="active",
    )


_TASK_DATE_HINT_RE = re.compile(
    r"(?:завтра|послезавтра|сегодня|через\s+\d+\s*(?:дн|день|дня|дней|суток)|"
    r"понедель|вторник|сред[ау]|четверг|пятниц|суббот|воскрес|"
    r"январ|феврал|март|апрел|ма[йяе]|июн|июл|август|сентябр|октябр|ноябр|декабр|"
    r"\b\d{1,2}\.\d{1,2}(?:\.\d{4})?\b|\b\d{4}-\d{2}-\d{2}\b)",
    re.IGNORECASE,
)


def _resolve_task_plan_date(
    item: ParsedInboxItem,
    local_date: str,
    now_utc: datetime.datetime,
    tz_str: str,
) -> str:
    if item.schedule and getattr(item.schedule, "resolved_date", None) and item.schedule.resolved_date >= local_date:
        return str(item.schedule.resolved_date)
    d_hint = str(getattr(item, "date_hint", None) or "").strip()
    quote = str(getattr(item, "source_quote", None) or "").strip()
    if not d_hint and not _TASK_DATE_HINT_RE.search(quote):
        return local_date
    sched = resolve_temporal_expression(
        d_hint or None,
        None,
        quote or d_hint,
        now_utc,
        tz_str,
    )
    if getattr(sched, "resolved_date", None) and sched.resolved_date >= local_date:
        return str(sched.resolved_date)
    return local_date


_STUDENT_REMAPPED_KINDS = frozenset(
    {
        "shopping",
        "shopping_remove",
        "pantry_add",
        "pantry_remove",
        "pantry_use",
        "pantry_expiry",
        "meal_done",
        "expense",
        "meal_log",
        "weight_log",
        "workout_log",
    }
)


@dataclass
class _PersistBatchContext:
    db: Any
    user: dict[str, Any]
    inbox_row: dict[str, Any]
    inbox_id: int
    source: str
    local_date: str
    now: datetime.datetime
    tz_user: str
    student_mode: bool
    is_single_item: bool
    llm_client_instance: Optional[LLMClient]
    pre_parsed_meals: dict[int, dict[str, Any]]


async def _pre_parse_batch_meals(
    db,
    user: dict[str, Any],
    inbox_row: dict[str, Any],
    items: list[ParsedInboxItem],
    *,
    is_single_item: bool,
    llm_client_instance: Optional[LLMClient],
) -> dict[int, dict[str, Any]]:
    if is_student_mode(user):
        return {}
    meal_indices = [idx for idx, it in enumerate(items) if it.kind == "meal_log"]
    if len(meal_indices) < 2:
        return {}

    vocab = await _get_user_food_vocab(db, int(user["id"]), is_student=False)

    async def _pre_parse(it: ParsedInboxItem) -> dict[str, Any]:
        raw_q, _, th_q = _build_meal_raw_for_parse(
            inbox_row,
            source_quote=it.source_quote,
            title_hint=it.title,
            is_single_item=is_single_item,
        )
        if vocab:
            raw_q, _ = normalize_text_with_vocab(raw_q, vocab)
            th_q, _ = normalize_text_with_vocab(th_q, vocab)
        return await fitness_nutrition.parse_meal_input(
            raw_text=raw_q,
            llm_client_instance=llm_client_instance,
            db=db,
            user_id=int(user["id"]),
            allow_clarification=True,
            allow_web_lookup=True,
            title_hint=th_q,
            meal_slot_hint=it.category,
        )

    results = await asyncio.gather(
        *(_pre_parse(items[idx]) for idx in meal_indices),
        return_exceptions=True,
    )
    pre_parsed: dict[int, dict[str, Any]] = {}
    for idx, res in zip(meal_indices, results):
        if isinstance(res, dict):
            pre_parsed[idx] = res
    return pre_parsed


async def _persist_task_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    task_date = _resolve_task_plan_date(item, ctx.local_date, ctx.now, ctx.tz_user)
    item_id = await repo.add_day_plan_item(
        ctx.db,
        ctx.user["id"],
        task_date,
        item.title,
        category="inbox",
        is_important=False,
    )
    await day_agent_service.invalidate_planned_day_blocks(ctx.db, ctx.user["id"], task_date)
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="task",
        target_table="day_plan_items",
        target_id=item_id,
        title=item.title,
        source_quote=item.source_quote,
        payload={
            "plan_date": task_date,
            "created_date": ctx.local_date,
            "model_note": item.model_note,
            "tags": item.tags,
        },
        status="active",
    )


async def _persist_shopping_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    shop_id = await repo.create_shopping_item(
        ctx.db,
        ctx.user["id"],
        item.title,
        qty=item.quantity,
        unit=item.unit,
        category="food",
        scope="household",
    )
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="shopping",
        target_table="shopping_list",
        target_id=shop_id,
        title=item.title,
        source_quote=item.source_quote,
        payload={"quantity": item.quantity, "unit": item.unit, "model_note": item.model_note},
        status="active",
    )


async def _persist_expense_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    amt = float(item.amount or 0.0)
    cat = (item.category or item.title or "другое").strip().lower()
    if amt <= 0:
        entry_id = await repo.create_journal_entry(
            ctx.db,
            user_id=ctx.user["id"],
            entry_type="diary",
            entry_date=ctx.local_date,
            source=ctx.source,
            user_text=item.source_quote,
            title=item.title,
            model_note=item.model_note,
            tags=item.tags,
            inbox_message_id=ctx.inbox_id,
        )
        return await repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="diary",
            target_table="journal_entries",
            target_id=entry_id,
            title=item.title,
            source_quote=item.source_quote,
            payload={"model_note": item.model_note, "tags": item.tags},
            status="active",
        )

    exp_id = await repo.add_expense(ctx.db, ctx.user["id"], amt, cat)
    limit_payload: dict[str, Any] = {}
    try:
        cats = await repo.list_budget_categories(ctx.db, ctx.user["id"])
        match_cat = next(
            (dict(c) for c in cats if str(c["category"] or "").strip().casefold() == cat.casefold()),
            None,
        )
        if match_cat and float(match_cat.get("limit_amount") or 0) > 0:
            cat_lim = float(match_cat["limit_amount"])
            spent_30 = float(await repo.category_expense_sum(ctx.db, ctx.user["id"], cat, days=30))
            if spent_30 > cat_lim:
                limit_payload = {
                    "limit_exceeded": True,
                    "cat_limit": cat_lim,
                    "spent_month": spent_30,
                }
    except Exception:
        pass
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="expense",
        target_table="expenses",
        target_id=exp_id,
        title=item.title or cat.capitalize(),
        source_quote=item.source_quote,
        payload={"amount": amt, "category": cat, "model_note": item.model_note, **limit_payload},
        status="active",
    )


async def _persist_shopping_remove_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    removed = await repo.find_and_delete_shopping_item_by_name(
        ctx.db, ctx.user["id"], item.title or item.source_quote, scope="household"
    )
    if removed:
        removed_name = str(removed.get("item_name") or item.title)
        return await repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="shopping_remove",
            target_table="shopping_list_removed",
            target_id=int(removed["id"]) if removed.get("id") else None,
            title=removed_name,
            source_quote=item.source_quote,
            payload={"removed_item": dict(removed), "model_note": item.model_note},
            status="active",
        )
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="shopping_remove",
        target_table="shopping_list_removed",
        target_id=None,
        title=item.title,
        source_quote=item.source_quote,
        payload={"not_found": True, "model_note": item.model_note},
        status="skipped",
    )


async def _persist_pantry_add_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    qty, unit = _resolve_pantry_qty_unit(
        float(item.quantity or 1.0),
        str(item.unit or "шт"),
        item.source_quote or "",
    )
    cat = (item.category or "").strip()
    if not cat or cat.lower() in {"продукты", "прочее", "misc", "food"}:
        cat = kitchen_ai.guess_pantry_category(item.title)
    up_res = await repo.upsert_pantry_item_with_meta(
        ctx.db,
        ctx.user["id"],
        item.title,
        amount=qty,
        unit=unit,
        expires_at=None,
        category=cat,
    )
    pantry_id = int(up_res["id"])
    synced_shop = await repo.find_and_delete_shopping_item_by_name(
        ctx.db, ctx.user["id"], item.title, scope="household"
    )
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="pantry_add",
        target_table="pantry_items",
        target_id=pantry_id,
        title=item.title,
        source_quote=item.source_quote,
        payload={
            "quantity": qty,
            "unit": unit,
            "merged": bool(up_res.get("merged")),
            "prev_amount": up_res.get("prev_amount"),
            "prev_unit": up_res.get("prev_unit"),
            "total_amount": up_res.get("new_amount"),
            "total_unit": up_res.get("new_unit"),
            "synced_shopping_item": dict(synced_shop) if synced_shop else None,
            "model_note": item.model_note,
        },
        status="active",
    )


async def _persist_pantry_remove_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    matched_p = await repo.find_pantry_item_by_name(
        ctx.db, ctx.user["id"], item.title or item.source_quote
    )
    if matched_p:
        req_qty, req_unit = kitchen_ai.parse_requested_deduct_qty(
            item.source_quote or item.title or ""
        )
        deduct_amt = kitchen_ai.compute_pantry_deduct_amount(
            matched_p, req_qty, req_unit, default_single=False
        )
        dres = await kitchen_ai.deduct_pantry_entry(
            ctx.db, ctx.user["id"], int(matched_p["id"]), deduct_amt
        )
        removed_p = dres.get("prev_item") or matched_p
        removed_name = str(removed_p.get("name") or item.title)
        return await repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="pantry_remove",
            target_table="pantry_removed",
            target_id=int(removed_p["id"]) if removed_p.get("id") else None,
            title=removed_name,
            source_quote=item.source_quote,
            payload={
                "removed_item": dict(removed_p),
                "partial": not bool(dres.get("deleted", True)),
                "deducted": dres.get("deducted"),
                "remaining": dres.get("remaining"),
                "unit": dres.get("unit"),
                "model_note": item.model_note,
            },
            status="active",
        )
    if _PANTRY_EATEN_FALLBACK_RE.match((item.source_quote or "").strip()):
        return await _persist_meal_item(
            ctx.db,
            ctx.user,
            ctx.inbox_row,
            source_quote=item.source_quote,
            title_hint=item.title,
            local_date=ctx.local_date,
            now_utc=ctx.now,
            llm_client_instance=ctx.llm_client_instance,
            is_single_item=ctx.is_single_item,
        )
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="pantry_remove",
        target_table="pantry_removed",
        target_id=None,
        title=item.title,
        source_quote=item.source_quote,
        payload={"not_found": True, "model_note": item.model_note},
        status="skipped",
    )


async def _persist_recipe_add_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    raw_for_recipe = (item.source_quote or ctx.inbox_row.get("raw_text") or item.title or "").strip()
    wellness_row = await repo.get_wellness(ctx.db, int(ctx.user["id"]))
    raw_prof = str((dict(wellness_row) if wellness_row else {}).get("meal_profile") or "omnivore").strip().lower()
    meal_profile = raw_prof if raw_prof in {"omnivore", "vegetarian", "vegan"} else "omnivore"
    offline_raw = kitchen_ai._parse_recipe_text_offline(raw_for_recipe)  # noqa: SLF001
    parsed_rec: Optional[dict[str, Any]] = None
    if (
        offline_raw
        and len(offline_raw.get("ingredients") or []) >= 2
        and len(offline_raw.get("steps") or []) >= 1
    ):
        parsed_rec = kitchen_ai._normalize_ai_recipe(  # noqa: SLF001
            offline_raw,
            profile=meal_profile,
            eff_slot="lunch",
            source="chat_capture",
        )
    if parsed_rec is None:
        imp = await kitchen_ai.parse_recipe_from_input(
            raw_text=raw_for_recipe,
            profile=meal_profile,
            llm_client_instance=ctx.llm_client_instance,
        )
        if imp.get("ok") and isinstance(imp.get("recipe"), dict):
            parsed_rec = imp["recipe"]

    if parsed_rec:
        saved = await repo.upsert_user_recipe(
            ctx.db,
            int(ctx.user["id"]),
            title=str(parsed_rec.get("title") or item.title or "Рецепт"),
            desc=str(parsed_rec.get("desc") or ""),
            tags=list(parsed_rec.get("tags") or item.tags or []),
            base_servings=int(parsed_rec.get("base_servings") or 2),
            time_minutes=int(parsed_rec.get("time_minutes") or 20),
            ingredients=list(parsed_rec.get("ingredients") or []),
            steps=list(parsed_rec.get("steps") or []),
            nutrition=parsed_rec.get("nutrition") if isinstance(parsed_rec.get("nutrition"), dict) else None,
            source="chat_capture",
            source_label="Из чата",
        )
        recipe_key = str(saved.get("id") or saved.get("recipe_key") or "").strip()
        return await repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="recipe_add",
            target_table="user_recipes",
            target_id=int(saved.get("db_id") or 0) or None,
            title=str(saved.get("title") or item.title or "Рецепт"),
            source_quote=item.source_quote[:500],
            payload={
                "recipe_key": recipe_key,
                "servings": saved.get("base_servings"),
                "time_minutes": saved.get("time_minutes"),
                "ingredients_count": len(saved.get("ingredients") or []),
                "model_note": item.model_note,
            },
            status="active",
        )

    entry_id = await repo.create_journal_entry(
        ctx.db,
        user_id=ctx.user["id"],
        entry_type="diary",
        entry_date=ctx.local_date,
        source=ctx.source,
        user_text=item.source_quote,
        title=item.title or "Рецепт",
        model_note=item.model_note or "Не удалось структурировать рецепт; сохранено заметкой.",
        tags=item.tags or ["рецепт"],
        inbox_message_id=ctx.inbox_id,
    )
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="diary",
        target_table="journal_entries",
        target_id=entry_id,
        title=item.title or "Рецепт",
        source_quote=item.source_quote[:500],
        payload={"model_note": item.model_note},
        status="active",
    )


async def _persist_meal_log_item(ctx: _PersistBatchContext, idx: int, item: ParsedInboxItem) -> int:
    return await _persist_meal_item(
        ctx.db,
        ctx.user,
        ctx.inbox_row,
        source_quote=item.source_quote,
        title_hint=item.title,
        local_date=ctx.local_date,
        now_utc=ctx.now,
        llm_client_instance=ctx.llm_client_instance,
        is_single_item=ctx.is_single_item,
        meal_slot_hint=item.category,
        pre_parsed_meal=ctx.pre_parsed_meals.get(idx),
    )


async def _persist_weight_log_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    scale_res = await fitness_nutrition.parse_smart_scale_input(
        raw_text=item.source_quote or item.title,
        llm_client_instance=ctx.llm_client_instance,
    )
    if scale_res.get("ok"):
        wid = await repo.add_weight(
            ctx.db,
            int(ctx.user["id"]),
            float(scale_res["weight"]),
            body_fat_pct=scale_res.get("body_fat_pct"),
            muscle_mass_kg=scale_res.get("muscle_mass_kg"),
            water_pct=scale_res.get("water_pct"),
            visceral_fat=scale_res.get("visceral_fat"),
            bmi=scale_res.get("bmi"),
            source=str(scale_res.get("source") or ctx.source),
        )
        trend = await repo.body_metrics_trend(ctx.db, int(ctx.user["id"]), days=30)
        t_fb = fitness_nutrition.format_body_trend_feedback(
            trend, str(ctx.user.get("weight_goal") or "loss")
        )
        return await repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="weight_log",
            target_table="weights",
            target_id=wid,
            title=f"{float(scale_res['weight']):.1f} кг",
            source_quote=item.source_quote,
            payload={
                "weight": scale_res["weight"],
                "body_fat_pct": scale_res.get("body_fat_pct"),
                "muscle_mass_kg": scale_res.get("muscle_mass_kg"),
                "trend_note": t_fb,
            },
            status="active",
        )

    entry_id = await repo.create_journal_entry(
        ctx.db,
        user_id=ctx.user["id"],
        entry_type="diary",
        entry_date=ctx.local_date,
        source=ctx.source,
        user_text=item.source_quote,
        title=item.title,
        model_note=item.model_note,
        tags=item.tags,
        inbox_message_id=ctx.inbox_id,
    )
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="diary",
        target_table="journal_entries",
        target_id=entry_id,
        title=item.title,
        source_quote=item.source_quote,
        payload={"model_note": item.model_note},
        status="active",
    )


async def _persist_workout_log_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    raw_w = (item.source_quote or item.title).lower()
    m_dur = _WORKOUT_DUR_MIN_RE.search(raw_w)
    m_hr = _WORKOUT_DUR_HR_RE.search(raw_w)
    if m_dur:
        dur_min = max(2, min(180, int(m_dur.group(1))))
    elif m_hr:
        dur_min = max(5, min(180, int(round(float(m_hr.group(1).replace(",", ".")) * 60))))
    else:
        dur_min = 15
    w_res = await fitness_nutrition.complete_workout(
        ctx.db,
        ctx.user,
        {
            "title": item.title or "Тренировка",
            "duration_min": dur_min,
            "focus_area": "full_body",
            "equipment_used": ", ".join(repo.get_user_equipment(ctx.user)) or "свой вес",
            "intensity": "moderate" if dur_min >= 12 else "easy",
            "kcal_burned": max(20, int(round(dur_min * 6.0))),
        },
        is_lazy_start=(dur_min <= 6),
        now_utc=ctx.now,
    )
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="workout_log",
        target_table="workout_logs",
        target_id=int(w_res["log_id"]),
        title=w_res["title"],
        source_quote=item.source_quote,
        payload={
            "duration_min": w_res["duration_min"],
            "kcal_burned": w_res["kcal_burned"],
            "karma_delta": w_res["karma_delta"],
            "points_delta": 3 if dur_min <= 6 else 5,
            "local_date": ctx.local_date,
        },
        status="active",
    )


async def _persist_pulse_log_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    slot = (item.category or "lunch").strip().lower()
    local_hhmm = format_time_local(ctx.now, ctx.tz_user)
    if slot == "bedtime":
        p_res = await pulse_service.confirm_bedtime(ctx.db, ctx.user, now_utc=ctx.now)
        cid = int((p_res.get("checkin") or {}).get("id") or 0) or None
        karma = p_res.get("karma") or {}
    elif slot in {"water", "teeth"}:
        slot_host = "winddown" if slot == "teeth" and ctx.now.hour >= 15 else "wake"
        dom_host = "tasks" if slot_host == "winddown" else "sleep"
        chk = await repo.get_pulse_checkin(ctx.db, ctx.user["id"], ctx.local_date, slot_host)
        if chk is None:
            chk = await repo.upsert_pulse_checkin(
                ctx.db,
                ctx.user["id"],
                ctx.local_date,
                slot_host,
                dom_host,
                ctx.now.isoformat(),
                ctx.now.isoformat(),
            )
        cid = int(chk["id"])
        p_res = await pulse_service.record_hygiene_tick(ctx.db, ctx.user, cid, slot, now_utc=ctx.now)
        karma = {"delta": p_res.get("delta", 0), "score_after": p_res.get("score_after")}
    else:
        slot_key = slot if slot in {"wake", "breakfast", "lunch", "dinner"} else "lunch"
        dom = "sleep" if slot_key == "wake" else "food"
        chk = await repo.get_pulse_checkin(ctx.db, ctx.user["id"], ctx.local_date, slot_key)
        if chk is None:
            chk = await repo.upsert_pulse_checkin(
                ctx.db,
                ctx.user["id"],
                ctx.local_date,
                slot_key,
                dom,
                ctx.now.isoformat(),
                ctx.now.isoformat(),
            )
        cid = int(chk["id"])
        p_res = await pulse_service.complete_checkin(ctx.db, ctx.user, cid, now_utc=ctx.now)
        karma = p_res.get("karma") or {}
    already_resolved = bool(p_res.get("already_resolved") or p_res.get("already_marked"))
    grace_refunded = bool(p_res.get("grace_refunded"))
    prev_status = str(p_res.get("status") or ("done" if p_res.get("already_marked") else ""))
    late_wake_recorded = bool(p_res.get("late_wake_recorded"))
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="pulse_log",
        target_table="pulse_checkins",
        target_id=cid,
        title=item.title,
        source_quote=item.source_quote,
        payload={
            "slot": slot,
            "delta": int(karma.get("delta") or 0),
            "score_after": karma.get("score_after"),
            "already_resolved": already_resolved,
            "grace_refunded": grace_refunded,
            "prev_status": prev_status,
            "late_wake_recorded": late_wake_recorded,
            "had_early_calendar_event": bool(p_res.get("had_early_calendar_event")),
            "local_time": local_hhmm,
            "model_note": item.model_note,
        },
        status="active",
    )


async def _persist_rollover_tasks_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    plan_items = rows_to_dicts(await repo.list_day_plan_items(ctx.db, ctx.user["id"], ctx.local_date))
    unfinished = [p for p in plan_items if not p.get("done")]
    to_date = (datetime.date.fromisoformat(ctx.local_date) + datetime.timedelta(days=1)).isoformat()
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="rollover_tasks",
        target_table="confirm_pending",
        target_id=None,
        title=f"Перенести хвосты на завтра ({len(unfinished)} шт.)",
        source_quote=item.source_quote,
        payload={
            "kind": "rollover_tasks",
            "from_date": ctx.local_date,
            "to_date": to_date,
            "pending_count": len(unfinished),
            "short_label": f"перенести {len(unfinished)}",
        },
        status="awaiting_confirm",
    )


async def _persist_shift_bedtime_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    target_hhmm = item.schedule.resolved_time if item.schedule else None
    _, _, is_weekend = pulse_service.get_effective_schedule(ctx.user, ctx.local_date)
    if target_hhmm:
        return await repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="shift_bedtime",
            target_table="confirm_pending",
            target_id=None,
            title=f"Сдвинуть отбой на {target_hhmm}",
            source_quote=item.source_quote,
            payload={
                "kind": "shift_bedtime",
                "target_hhmm": target_hhmm,
                "is_weekend": is_weekend,
                "local_date": ctx.local_date,
                "short_label": f"отбой {target_hhmm}",
            },
            status="awaiting_confirm",
        )
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="shift_bedtime",
        target_table="confirm_pending",
        target_id=None,
        title="Уточнить время отбоя (нужен формат HH:MM)",
        source_quote=item.source_quote,
        payload={"not_found": True},
        status="skipped",
    )


async def _persist_shift_wake_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    target_hhmm = item.schedule.resolved_time if item.schedule else None
    if target_hhmm:
        prev_wake = str(ctx.user.get("wake_up_time") or "08:00")
        await repo.update_user_wake(ctx.db, ctx.user["id"], target_hhmm)
        return await repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="shift_wake",
            target_table="user_wake_updated",
            target_id=ctx.user["id"],
            title=f"Подъём обновлён на {target_hhmm}",
            source_quote=item.source_quote,
            payload={"previous_wake": prev_wake, "new_wake": target_hhmm, "model_note": item.model_note},
            status="active",
        )
    if item.category == "no_alarm":
        target_d = (
            (datetime.date.fromisoformat(ctx.local_date) + datetime.timedelta(days=1)).isoformat()
            if "завтра" in (item.source_quote or "").lower()
            else ctx.local_date
        )
        prev_day_off = str(ctx.user.get("day_off_date") or "")
        await repo.set_user_day_off(ctx.db, ctx.user["id"], target_d)
        return await repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="shift_wake",
            target_table="user_day_off",
            target_id=ctx.user["id"],
            title=f"Без будильника на {format_date_display(target_d)}",
            source_quote=item.source_quote,
            payload={"day_off_date": target_d, "previous_day_off": prev_day_off, "model_note": item.model_note},
            status="active",
        )
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="shift_wake",
        target_table="confirm_pending",
        target_id=None,
        title="Режим без будильника на завтра (уточни время подъёма HH:MM, чтобы изменить расписание)",
        source_quote=item.source_quote,
        payload={"no_alarm": False, "model_note": item.model_note},
        status="skipped",
    )


async def _persist_task_delete_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    q_title = item.title or item.source_quote
    matched = await repo.find_open_day_plan_item_by_title(ctx.db, ctx.user["id"], q_title, ctx.local_date)
    if matched is None:
        tom_date = (datetime.date.fromisoformat(ctx.local_date) + datetime.timedelta(days=1)).isoformat()
        matched = await repo.find_open_day_plan_item_by_title(ctx.db, ctx.user["id"], q_title, tom_date)
        matched_date = tom_date if matched else ctx.local_date
    else:
        matched_date = str(matched.get("plan_date") or ctx.local_date)
    if matched:
        await repo.delete_day_plan_item(ctx.db, ctx.user["id"], int(matched["id"]))
        await day_agent_service.sync_removed_day_plan_item(ctx.db, ctx.user["id"], int(matched["id"]), matched_date)
        return await repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="task_delete",
            target_table="day_plan_removed",
            target_id=int(matched["id"]),
            title=str(matched.get("title") or item.title),
            source_quote=item.source_quote,
            payload={"removed_item": dict(matched), "plan_date": matched_date, "model_note": item.model_note},
            status="active",
        )
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="task_delete",
        target_table="day_plan_removed",
        target_id=None,
        title=q_title,
        source_quote=item.source_quote,
        payload={"not_found": True, "model_note": item.model_note},
        status="skipped",
    )


async def _persist_reminder_delete_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    q_title = item.title or item.source_quote
    matched_rem = await repo.find_custom_reminder_by_title(ctx.db, ctx.user["id"], q_title)
    if matched_rem:
        await repo.delete_custom_reminder(ctx.db, ctx.user["id"], int(matched_rem["id"]))
        return await repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="reminder_delete",
            target_table="custom_reminder_removed",
            target_id=int(matched_rem["id"]),
            title=str(matched_rem.get("title") or item.title),
            source_quote=item.source_quote,
            payload={"removed_item": dict(matched_rem), "model_note": item.model_note},
            status="active",
        )
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="reminder_delete",
        target_table="custom_reminder_removed",
        target_id=None,
        title=q_title,
        source_quote=item.source_quote,
        payload={"not_found": True, "model_note": item.model_note},
        status="skipped",
    )


async def _persist_reminder_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    sched = item.schedule
    if sched and not sched.is_ambiguous and sched.resolved_date and sched.resolved_time:
        rem_id = await repo.create_custom_reminder(
            ctx.db,
            user_id=ctx.user["id"],
            title=item.title,
            reminder_time=sched.resolved_time,
            frequency_days=9999,
            target_weekday=None,
        )
        last_sent = compute_one_time_last_sent(sched.resolved_date, ctx.local_date, 9999)
        if last_sent:
            await repo.set_custom_reminder_sent(ctx.db, rem_id, last_sent)
        return await repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="reminder",
            target_table="custom_reminders",
            target_id=rem_id,
            title=item.title,
            source_quote=item.source_quote,
            payload={
                "resolved_date": sched.resolved_date,
                "resolved_time": sched.resolved_time,
                "model_note": item.model_note,
            },
            status="active",
        )
    payload = {
        "title": item.title,
        "resolved_date": sched.resolved_date if sched else None,
        "ambiguity_reason": sched.ambiguity_reason if sched else "vague_when",
        "candidate_times": sched.candidate_times if sched else [],
        "question": sched.question if sched else "На какую дату и время поставить напоминание?",
        "model_note": item.model_note,
    }
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="pending_clarification",
        target_table="pending",
        target_id=None,
        title=item.title,
        source_quote=item.source_quote,
        payload=payload,
        status="clarifying",
    )


async def _persist_calendar_event_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    sched = item.schedule
    if sched and not sched.is_ambiguous and sched.resolved_date and sched.resolved_time:
        st_hhmm = sched.resolved_time
        en_hhmm = _compute_end_hhmm(st_hhmm, item.duration_minutes)
        cal_res = await calendar_service.create_unified_event(
            ctx.db,
            ctx.user,
            title=item.title,
            event_date=sched.resolved_date,
            start_time=st_hhmm,
            end_time=en_hhmm,
            location=item.location,
            category="inbox",
            push_to_google=True,
            now_utc=ctx.now,
        )
        ev_obj = cal_res.get("event") or {}
        ev_id = int(ev_obj["id"]) if ev_obj.get("id") else None
        return await repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="calendar_event",
            target_table="calendar_event_created",
            target_id=ev_id,
            title=item.title,
            source_quote=item.source_quote,
            payload={
                "storage": cal_res.get("storage") or "local",
                "google_synced": bool(cal_res.get("google_synced")),
                "google_event_id": str(cal_res.get("google_event_id") or ""),
                "external_uid": str(ev_obj.get("external_uid") or ""),
                "resolved_date": sched.resolved_date,
                "start_time": st_hhmm,
                "end_time": en_hhmm,
                "location": item.location,
                "model_note": item.model_note,
            },
            status="active",
        )
    payload = {
        "title": item.title,
        "is_calendar_event": True,
        "duration_minutes": int(item.duration_minutes or 60),
        "location": item.location,
        "resolved_date": sched.resolved_date if sched else None,
        "ambiguity_reason": sched.ambiguity_reason if sched else "vague_when",
        "candidate_times": sched.candidate_times if sched else [],
        "question": sched.question if sched else "На какую дату и время добавить событие в календарь?",
        "model_note": item.model_note,
    }
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="pending_clarification",
        target_table="pending",
        target_id=None,
        title=item.title,
        source_quote=item.source_quote,
        payload=payload,
        status="clarifying",
    )


_REGULAR_DONE_HINT_RE = re.compile(
    r"(?iu)(?:\b(?:поменял[аи]?|сменил[аи]?|освежил[аи]?)\s+(?:постельн\w*|бель[её]|полотенц\w*)|"
    r"\bполотенц\w*\s+чист\w*|"
    r"\b(?:помыл[аи]?|вымыл[аи]?|пропылесосил[аи]?)\s+(?:пол\w*|полы|ванн\w*|раковин\w*|унитаз\w*|холодильник\w*|стол\w*)|"
    r"\bразобрал[аи]?\s+(?:аптечк\w*|хаос\w*)|"
    r"\bпрож[её]г(?:ла|ли)?\s+стиралк\w*|"
    r"\bпочистил[аи]?\s+фильтр\w*)"
)

_REGULAR_STEM_PAIRS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("постельн", "бель"), ("постельн",)),
    (("полотенц",), ("полотенц",)),
    (("пол", "полы", "пылесос"), ("полы", "пылесос")),
    (("ванн", "раковин", "унитаз"), ("ванна", "раковина", "унитаз")),
    (("генеральн", "холодильник"), ("генерально", "холодильник")),
    (("проверил", "холодильник"), ("проверить", "холодильник")),
    (("стол", "поверхност", "кухн"), ("стол", "поверхност")),
    (("прож", "стиралк"), ("прожиг", "стиралк")),
    (("фильтр",), ("фильтр",)),
    (("аптечк",), ("аптечк",)),
    (("плинтус", "ручк", "выключател"), ("плинтус", "ручк", "выключател")),
    (("хаос",), ("хаос",)),
)


def _match_regular_task_by_text(tasks: list[dict[str, Any]], text: str) -> Optional[dict[str, Any]]:
    norm = str(text or "").strip().casefold().replace("ё", "е")
    if not norm:
        return None
    best_row: Optional[dict[str, Any]] = None
    best_score = 0
    for rt in tasks:
        rt_title = str(rt.get("title") or "").casefold().replace("ё", "е")
        if not rt_title:
            continue
        score = 0
        for txt_stems, title_stems in _REGULAR_STEM_PAIRS:
            if any(st in norm for st in txt_stems) and any(ts in rt_title for ts in title_stems):
                score += 2
        if "холодильник" in norm and "холодильник" in rt_title:
            score += 2 if "помыл" in norm and "помыть" in rt_title else 1
        if "стиралк" in norm and "стиралк" in rt_title:
            score += 2 if ("фильтр" in norm) == ("фильтр" in rt_title) else 1
        if score > best_score:
            best_score = score
            best_row = rt
    return best_row if best_score >= 2 else None


async def _persist_journal_or_done_item(
    ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem, eff_kind: str
) -> int:
    entry_type = eff_kind if eff_kind in {"diary", "idea", "done"} else "diary"
    action_payload: dict[str, Any] = {
        "model_note": item.model_note,
        "tags": item.tags,
    }
    action_title = item.title
    if entry_type == "done":
        matched_task = await repo.find_open_day_plan_item_by_title(
            ctx.db, ctx.user["id"], item.title or item.source_quote, ctx.local_date
        )
        if matched_task is None and item.source_quote and item.source_quote != item.title:
            matched_task = await repo.find_open_day_plan_item_by_title(
                ctx.db, ctx.user["id"], item.source_quote, ctx.local_date
            )
        if matched_task:
            task_id = int(matched_task["id"])
            task_title = str(matched_task.get("title") or item.title)
            await repo.mark_day_plan_item_done(ctx.db, task_id, done=True, user_id=int(ctx.user["id"]))
            karma_res = await karma_service.record_karma_event(
                ctx.db,
                ctx.user,
                domain="tasks",
                event_type="task_done",
                delta=2,
                reason=f"Выполнена задача «{task_title}»",
                now_utc=ctx.now,
            )
            action_payload["completed_task_id"] = task_id
            action_payload["completed_task_title"] = task_title
            action_payload["karma_delta"] = int(karma_res.get("delta") or 0)
            action_payload["score_after"] = karma_res.get("score_after")
            if not repo._normalize_task_tokens(item.title)[1]:
                action_title = task_title

    reg_probe = f"{item.title} {item.source_quote}".strip()
    if (
        not is_student_mode(ctx.user)
        and is_module_enabled(ctx.user, "home")
        and (entry_type == "done" or (entry_type == "diary" and _REGULAR_DONE_HINT_RE.search(reg_probe)))
    ):
        await repo.ensure_regular_tasks(ctx.db, int(ctx.user["id"]), ctx.local_date)
        reg_tasks = rows_to_dicts(
            await repo.list_regular_tasks(ctx.db, int(ctx.user["id"]), due_only=False, local_date=ctx.local_date)
        )
        matched_reg = _match_regular_task_by_text(reg_tasks, reg_probe)
        if matched_reg and str(matched_reg.get("last_done_date") or "") != ctx.local_date:
            updated_reg = await repo.mark_regular_done(
                ctx.db,
                int(ctx.user["id"]),
                int(matched_reg["id"]),
                ctx.local_date,
                actor_name=str(ctx.user.get("name") or ""),
            )
            if updated_reg:
                action_payload["completed_regular_task_id"] = int(updated_reg["id"])
                action_payload["completed_regular_task_title"] = str(updated_reg.get("title") or "")
                action_payload["completed_regular_next_due"] = str(updated_reg.get("next_due_date") or "")
                if entry_type == "diary":
                    entry_type = "done"

    entry_id = await repo.create_journal_entry(
        ctx.db,
        user_id=ctx.user["id"],
        entry_type=entry_type,
        entry_date=ctx.local_date,
        source=ctx.source,
        user_text=item.source_quote,
        title=action_title,
        model_note=item.model_note,
        tags=item.tags,
        inbox_message_id=ctx.inbox_id,
    )
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind=entry_type,
        target_table="journal_entries",
        target_id=entry_id,
        title=action_title,
        source_quote=item.source_quote,
        payload=action_payload,
        status="active",
    )




async def _find_pantry_item_fuzzy(
    db, user_id: int, query: str
) -> Optional[dict[str, Any]]:
    matched = await repo.find_pantry_item_by_name(db, user_id, query)
    if matched is not None:
        return matched
    raw = str(query or "").strip().casefold().replace("ё", "е")
    if not raw:
        return None
    stripped = _PANTRY_EXPIRY_NUM_UNIT_PREFIX_RE.sub("", raw).strip()
    rows = rows_to_dicts(await repo.list_pantry_items(db, user_id))
    if not rows:
        return None
    q_tokens = _TOKEN_WORD_RE.findall(stripped or raw)
    q_stems = [repo._ru_stem(t) or t for t in q_tokens if len(t) >= 2]  # noqa: SLF001
    best_row: Optional[dict[str, Any]] = None
    best_score = 0.0
    for row in rows:
        name_norm = str(row.get("name") or "").strip().casefold().replace("ё", "е")
        n_tokens = _TOKEN_WORD_RE.findall(name_norm)
        n_stems = [repo._ru_stem(t) or t for t in n_tokens if len(t) >= 2]  # noqa: SLF001
        if q_stems and n_stems and set(q_stems) & set(n_stems):
            return row
        ratio = difflib.SequenceMatcher(None, stripped or raw, name_norm).ratio()
        for qt in q_tokens:
            for nt in n_tokens:
                ratio = max(ratio, difflib.SequenceMatcher(None, qt, nt).ratio())
        if ratio >= 0.72 and ratio > best_score:
            best_score = ratio
            best_row = row
    return best_row


async def _persist_pantry_expiry_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    expires_at = item.schedule.resolved_date if item.schedule else None
    matched = await _find_pantry_item_fuzzy(ctx.db, int(ctx.user["id"]), item.title or item.source_quote)
    if matched and expires_at:
        pid = int(matched["id"])
        p_name = str(matched.get("name") or item.title)
        prev_exp = matched.get("expires_at")
        await repo.update_pantry_item(ctx.db, int(ctx.user["id"]), pid, expires_at=expires_at)
        return await repo.create_inbox_action(
            ctx.db,
            user_id=ctx.user["id"],
            inbox_message_id=ctx.inbox_id,
            item_kind="pantry_expiry",
            target_table="pantry_expiry_updated",
            target_id=pid,
            title=f"{p_name} — до {format_date_display(expires_at)}",
            source_quote=item.source_quote,
            payload={
                "pantry_id": pid,
                "name": p_name,
                "prev_expires_at": prev_exp,
                "new_expires_at": expires_at,
                "model_note": item.model_note,
            },
            status="active",
        )
    return await repo.create_inbox_action(
        ctx.db,
        user_id=ctx.user["id"],
        inbox_message_id=ctx.inbox_id,
        item_kind="pantry_expiry",
        target_table="pantry_expiry_updated",
        target_id=None,
        title=item.title or item.source_quote,
        source_quote=item.source_quote,
        payload={"not_found": True, "expires_at": expires_at, "model_note": item.model_note},
        status="skipped",
    )


async def _persist_profile_update_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    uid = int(ctx.user["id"])
    cat = str(item.category or "").strip().lower()
    if cat.startswith("meal_time:"):
        slot = cat.split(":", 1)[1].strip()
        hhmm = item.schedule.resolved_time if item.schedule else None
        if slot in {"breakfast", "lunch", "dinner"} and hhmm:
            existing_w = await repo.get_wellness(ctx.db, uid)
            prev_times = str((dict(existing_w) if existing_w else {}).get("meal_times") or "13:00,19:00")
            new_times = _merge_meal_times_slot(prev_times, slot, hhmm)
            await repo.upsert_wellness(ctx.db, uid, meal_times=new_times)
            slot_ru = {"breakfast": "Завтрак", "lunch": "Обед", "dinner": "Ужин"}[slot]
            return await repo.create_inbox_action(
                ctx.db,
                user_id=uid,
                inbox_message_id=ctx.inbox_id,
                item_kind="profile_update",
                target_table="wellness_meal_times",
                target_id=uid,
                title=f"{slot_ru} в {hhmm}",
                source_quote=item.source_quote,
                payload={
                    "update_type": "meal_times",
                    "slot": slot,
                    "hhmm": hhmm,
                    "prev_meal_times": prev_times,
                    "new_meal_times": new_times,
                    "model_note": item.model_note,
                },
                status="active",
            )
    if cat.startswith("activity_level:"):
        level = cat.split(":", 1)[1].strip()
        if level in {"sedentary", "light", "moderate", "active"}:
            prev_act = str(ctx.user.get("activity_level") or "")
            await repo.update_user_body(ctx.db, uid, activity_level=level)
            ctx.user["activity_level"] = level
            try:
                await context_builder.refresh_user_portrait_if_needed(
                    ctx.db, ctx.user, now_utc=ctx.now, force=True
                )
            except Exception:
                pass
            lvl_label = fitness_nutrition.ACTIVITY_MULTIPLIERS.get(level, (level, 1.2))[0]
            return await repo.create_inbox_action(
                ctx.db,
                user_id=uid,
                inbox_message_id=ctx.inbox_id,
                item_kind="profile_update",
                target_table="user_activity_level",
                target_id=uid,
                title=f"Активность: {lvl_label}",
                source_quote=item.source_quote,
                payload={
                    "update_type": "activity_level",
                    "activity_level": level,
                    "prev_activity_level": prev_act,
                    "model_note": item.model_note,
                },
                status="active",
            )
    return await _persist_journal_or_done_item(ctx, _idx, item, "diary")


async def _persist_pulse_slot_toggle_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    uid = int(ctx.user["id"])
    slot_key = str(item.category or "").strip().lower()
    if slot_key not in {"breakfast", "lunch", "dinner", "wake", "afternoon", "winddown", "bedtime"}:
        slot_key = "lunch"
    res = await pulse_service.set_pulse_slot_enabled(ctx.db, ctx.user, slot_key, False, now_utc=ctx.now)
    refreshed = await repo.get_user(ctx.db, uid)
    if refreshed:
        ctx.user.update(dict(refreshed))
    slot_title = str(res.get("title") or pulse_service.SLOT_TITLES.get(slot_key, slot_key))
    return await repo.create_inbox_action(
        ctx.db,
        user_id=uid,
        inbox_message_id=ctx.inbox_id,
        item_kind="pulse_slot_toggle",
        target_table="user_pulse_slot",
        target_id=uid,
        title=f"Слот «{slot_title}» отключён",
        source_quote=item.source_quote,
        payload={
            "slot_key": slot_key,
            "enabled": False,
            "model_note": item.model_note,
        },
        status="active",
    )


_PERSIST_ITEM_HANDLERS: dict[str, Callable[..., Any]] = {
    "task": _persist_task_item,
    "shopping": _persist_shopping_item,
    "expense": _persist_expense_item,
    "shopping_remove": _persist_shopping_remove_item,
    "pantry_add": _persist_pantry_add_item,
    "pantry_remove": _persist_pantry_remove_item,
    "pantry_expiry": _persist_pantry_expiry_item,
    "profile_update": _persist_profile_update_item,
    "pulse_slot_toggle": _persist_pulse_slot_toggle_item,
    "recipe_add": _persist_recipe_add_item,
    "meal_log": _persist_meal_log_item,
    "weight_log": _persist_weight_log_item,
    "workout_log": _persist_workout_log_item,
    "pulse_log": _persist_pulse_log_item,
    "rollover_tasks": _persist_rollover_tasks_item,
    "shift_bedtime": _persist_shift_bedtime_item,
    "shift_wake": _persist_shift_wake_item,
    "task_delete": _persist_task_delete_item,
    "reminder_delete": _persist_reminder_delete_item,
    "reminder": _persist_reminder_item,
    "calendar_event": _persist_calendar_event_item,
}


async def _persist_parsed_items(
    db,
    user: dict[str, Any],
    inbox_row: dict[str, Any],
    parsed: InboxParseResult,
    local_date: str,
    now_utc: Optional[datetime.datetime] = None,
    llm_client_instance: Optional[LLMClient] = None,
    extra_items: Optional[list[ParsedInboxItem]] = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    actions: list[dict[str, Any]] = []
    clarifications: list[dict[str, Any]] = []
    now = now_utc or utc_now()
    all_items = list(extra_items or []) + list(parsed.items or [])
    is_single_item = len(all_items) == 1
    pre_parsed_meals = await _pre_parse_batch_meals(
        db,
        user,
        inbox_row,
        all_items,
        is_single_item=is_single_item,
        llm_client_instance=llm_client_instance,
    )
    ctx = _PersistBatchContext(
        db=db,
        user=user,
        inbox_row=inbox_row,
        inbox_id=int(inbox_row["id"]),
        source=str(inbox_row.get("source") or "text"),
        local_date=local_date,
        now=now,
        tz_user=str(user.get("timezone") or "UTC"),
        student_mode=is_student_mode(user),
        is_single_item=is_single_item,
        llm_client_instance=llm_client_instance,
        pre_parsed_meals=pre_parsed_meals,
    )

    for idx, item in enumerate(all_items):
        kind = item.kind
        if ctx.student_mode and kind in _STUDENT_REMAPPED_KINDS:
            kind = "task" if kind == "shopping" else "diary"
        handler = _PERSIST_ITEM_HANDLERS.get(kind)
        if handler is not None:
            action_id = await handler(ctx, idx, item)
        else:
            action_id = await _persist_journal_or_done_item(ctx, idx, item, kind)

        action_row = await repo.get_inbox_action(db, user["id"], action_id)
        if action_row:
            actions.append(action_row)
            if action_row.get("status") == "clarifying":
                clarifications.append(action_row)

    return actions, clarifications


_DIALOG_TTL_SEC = 24 * 3600
_DIALOG_MAX_TURNS = 12
_DIALOG_HISTORY: dict[int, list[dict[str, Any]]] = {}


def clear_dialog_history(user_id: Optional[int] = None) -> None:
    """Очистить краткосрочную историю диалога (для тестов или сброса контекста)."""
    if user_id is None:
        _DIALOG_HISTORY.clear()
    else:
        _DIALOG_HISTORY.pop(int(user_id), None)


def _normalize_utc(dt: Optional[datetime.datetime]) -> datetime.datetime:
    cur = dt or datetime.datetime.now(datetime.timezone.utc)
    if cur.tzinfo is None:
        return cur.replace(tzinfo=datetime.timezone.utc)
    return cur.astimezone(datetime.timezone.utc)


def _naive_utc(dt: Optional[datetime.datetime] = None) -> datetime.datetime:
    cur = dt or utc_now()
    if cur.tzinfo is not None:
        return cur.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return cur


def _get_recent_context(
    user_id: int,
    now_utc: Optional[datetime.datetime] = None,
) -> list[dict[str, Any]]:
    now = _normalize_utc(now_utc)
    turns = _DIALOG_HISTORY.get(int(user_id), [])
    fresh: list[dict[str, Any]] = []
    for t in turns:
        ts = t.get("ts")
        if isinstance(ts, datetime.datetime):
            ts_norm = _normalize_utc(ts)
            if (now - ts_norm).total_seconds() <= _DIALOG_TTL_SEC:
                fresh.append(t)
    fresh = fresh[-_DIALOG_MAX_TURNS:]
    if fresh:
        _DIALOG_HISTORY[int(user_id)] = fresh
    else:
        _DIALOG_HISTORY.pop(int(user_id), None)
    return list(fresh)


async def _load_recent_context(
    db,
    user_id: int,
    now_utc: Optional[datetime.datetime] = None,
) -> list[dict[str, Any]]:
    """Вернуть недавние реплики диалога из кэша или восстановить из БД после рестарта."""
    cached = _get_recent_context(user_id, now_utc)
    if cached or db is None:
        return cached
    try:
        db_turns = await repo.get_dialog_history(
            db,
            int(user_id),
            max_age_sec=_DIALOG_TTL_SEC,
            now_utc=_naive_utc(now_utc),
        )
    except Exception:
        return []
    hydrated: list[dict[str, Any]] = []
    for t in db_turns:
        if not isinstance(t, dict):
            continue
        raw_ts = t.get("ts")
        ts_dt: Optional[datetime.datetime] = None
        if isinstance(raw_ts, datetime.datetime):
            ts_dt = _normalize_utc(raw_ts)
        elif raw_ts:
            try:
                ts_dt = _normalize_utc(datetime.datetime.fromisoformat(str(raw_ts).strip().replace("Z", "+00:00")))
            except Exception:
                ts_dt = None
        if ts_dt is None:
            ts_dt = _normalize_utc(now_utc)
        hydrated.append(
            {
                "role": str(t.get("role") or "user"),
                "text": str(t.get("text") or "").strip(),
                "ts": ts_dt,
                "meta": dict(t.get("meta") or {}) if isinstance(t.get("meta"), dict) else {},
            }
        )
    hydrated = hydrated[-_DIALOG_MAX_TURNS:]
    if hydrated:
        _DIALOG_HISTORY[int(user_id)] = hydrated
    return list(hydrated)


async def _persist_dialog_turns(
    db,
    user_id: int,
    entries: list[tuple[str, str, Optional[dict[str, Any]]]],
    now_utc: Optional[datetime.datetime] = None,
) -> None:
    if not entries:
        return
    now_aware = _normalize_utc(now_utc)
    now_naive = _naive_utc(now_aware)
    for role, text, meta in entries:
        _append_dialog_turn(user_id, role, text, now_aware, meta=meta)
    if db is None:
        return
    payload_turns = [
        {
            "role": role,
            "text": (text or "").strip(),
            "ts": now_naive.isoformat(),
            "meta": dict(meta or {}),
        }
        for role, text, meta in entries
        if (text or "").strip()
    ]
    if not payload_turns:
        return
    try:
        await repo.append_dialog_turns(
            db,
            int(user_id),
            payload_turns,
            max_turns=_DIALOG_MAX_TURNS,
            max_age_sec=_DIALOG_TTL_SEC,
            now_utc=now_naive,
        )
    except Exception:
        pass


def record_active_recipe_context(
    user_id: int,
    recipe: dict[str, Any],
    pantry_match: Optional[dict[str, Any]] = None,
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> None:
    """Запомнить в диалоге карточку открытого рецепта для последующих вопросов в чате."""
    title = str(recipe.get("title") or "Рецепт").strip()
    t_min = int(recipe.get("time_minutes") or 15)
    ing_parts = [
        f"{str(i.get('name') or '').strip()} {i.get('qty', '')} {i.get('unit', '')}".strip()
        for i in (recipe.get("ingredients") or [])[:10]
        if isinstance(i, dict) and i.get("name")
    ]
    have_parts = [
        f"{h.get('name')} (в холодильнике: {h.get('pantry_name')})"
        for h in ((pantry_match or {}).get("have") or [])[:8]
        if h.get("name")
    ]
    steps = [str(s).strip() for s in (recipe.get("steps") or [])[:4] if s]
    summary = f"Открыт рецепт «{title}» ({t_min} мин). Ингредиенты: {', '.join(ing_parts)}."
    if have_parts:
        summary += f" Совпадения дома: {', '.join(have_parts)}."
    if steps:
        summary += f" Шаги: {' '.join(steps)}"
    _append_dialog_turn(
        user_id,
        "assistant",
        summary[:900],
        now_utc=now_utc,
        meta={
            "query_type": "recipe_view",
            "recipe_id": str(recipe.get("id") or ""),
            "recipe_title": title,
        },
    )


def _append_dialog_turn(
    user_id: int,
    role: str,
    text: str,
    now_utc: Optional[datetime.datetime] = None,
    meta: Optional[dict[str, Any]] = None,
) -> None:
    now = _normalize_utc(now_utc)
    history = _get_recent_context(user_id, now)
    history.append(
        {
            "role": role,
            "text": (text or "").strip(),
            "ts": now,
            "meta": dict(meta or {}),
        }
    )
    _DIALOG_HISTORY[int(user_id)] = history[-_DIALOG_MAX_TURNS:]


def _latest_food_meta(recent_context: list[dict[str, Any]]) -> dict[str, Any]:
    for turn in reversed(recent_context):
        if turn.get("role") == "assistant":
            meta = turn.get("meta") if isinstance(turn.get("meta"), dict) else {}
            if meta.get("query_type") == "food":
                return meta
    return {}


def _extract_excluded_terms(text: str) -> list[str]:
    terms: list[str] = []
    for m in _EXCLUDED_TERM_RE.finditer(text or ""):
        raw = m.group(1).strip().lower()
        if len(raw) >= 3:
            terms.append(repo._ru_stem(raw) or raw)
    return terms


def _recipe_matches_exclusion(recipe: dict[str, Any], excluded_stems: list[str]) -> bool:
    if not excluded_stems:
        return False
    parts = [str(recipe.get("title") or ""), str(recipe.get("desc") or "")]
    for ing in recipe.get("ingredients") or []:
        if isinstance(ing, dict):
            parts.append(str(ing.get("name") or ""))
    haystack = " ".join(parts).lower()
    return any(stem in haystack for stem in excluded_stems)


async def _render_food_suggestions_with_meta(
    db,
    user: dict[str, Any],
    *,
    raw_text: str = "",
    more: bool = False,
    query_term: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    record_history: bool = True,
) -> tuple[str, InlineKeyboardMarkup, dict[str, Any]]:
    """Подобрать 3 неповторяющихся рецепта под профиль питания (с LLM-идеями, когда каталог исчерпан)."""
    from handlers import kitchen

    now = _normalize_utc(now_utc)
    uid = int(user["id"])
    recent = await _load_recent_context(db, uid, now)
    prev_meta = _latest_food_meta(recent)

    q_lower = f"{raw_text} {query_term}".lower()
    is_more = bool(
        more
        or query_term.strip().lower() == "more"
        or "ещ" in q_lower
        or "друг" in q_lower
        or "дальше" in q_lower
        or "без " in q_lower
        or "быстр" in q_lower
    )

    already_ids: list[str] = list(prev_meta.get("shown_recipe_ids") or []) if is_more else []
    already_titles: list[str] = list(prev_meta.get("shown_titles") or []) if is_more else []

    profile = await kitchen._get_meal_profile(db, uid)
    tag_pref = (
        "breakfast"
        if "завтрак" in q_lower
        else "lunch"
        if "обед" in q_lower
        else "dinner"
        if "ужин" in q_lower
        else (prev_meta.get("tag_pref") if is_more else None)
    )
    excluded = _extract_excluded_terms(f"{raw_text} {query_term}")
    fast_only = any(w in q_lower for w in ("побыстрее", "быстрее", "до 15", "до 20"))
    max_fast_min = 20 if ("побыстрее" in q_lower or "быстрее" in q_lower) else 30
    energy = (
        "low"
        if (fast_only or any(w in q_lower for w in ("нет сил", "лень", "устал")))
        else ("shop" if "докупить" in q_lower else "normal")
    )

    sug_res = await kitchen_ai.suggest_meals_now(
        db,
        user,
        energy=energy,
        meal_slot=tag_pref,
        exclude_ids=already_ids,
        excluded_terms=excluded,
        limit=(50 if fast_only else 3),
        now_utc=now,
    )
    candidates_info = list(sug_res["suggestions"])
    if fast_only:
        candidates_info = [
            s for s in candidates_info if int(s["recipe"].get("time_minutes") or 999) <= max_fast_min
        ][:3]
    else:
        candidates_info = candidates_info[:3]

    total_allowed = sum(
        1
        for r in kitchen.load_recipes()
        if kitchen._recipe_allowed_for_profile(r, profile)
        and (not excluded or not _recipe_matches_exclusion(r, excluded))
    )

    btn_rows: list[list[InlineKeyboardButton]] = []
    new_meta: dict[str, Any] = {
        "query_type": "food",
        "tag_pref": tag_pref,
        "shown_recipe_ids": list(already_ids),
        "shown_titles": list(already_titles),
    }

    if candidates_info:
        header = (
            "🍳 <b>Ещё подходящие варианты:</b>"
            if is_more
            else (
                f"🍳 <b>Что приготовить ({_esc(sug_res['meal_slot_label'])}, дома {int(sug_res['pantry_count'])} поз.):</b>"
                if sug_res.get("pantry_count")
                else "🍳 <b>Быстрые варианты (до 30 мин):</b>"
            )
        )
        lines = [header]
        for idx, item in enumerate(candidates_info, 1):
            r = item["recipe"]
            t = int(r.get("time_minutes") or 0)
            desc = (r.get("desc") or "").strip()
            title = str(r.get("title") or "Рецепт")
            rid = str(r.get("id") or "")
            have = item.get("have") or []
            missing = item.get("missing") or []

            line = f"{idx}. <b>{_esc(title)}</b> · {t} мин"
            if desc:
                line += f" — {_esc(desc)}"
            lines.append(line)

            if not missing:
                lines.append("   ✅ <i>Всё нужное есть дома</i>")
            elif have:
                have_str = ", ".join(_esc(h["name"]) for h in have[:2])
                miss_str = ", ".join(_esc(m["name"]) for m in missing[:3])
                if len(missing) > 3:
                    miss_str += f" и ещё {len(missing) - 3}"
                lines.append(f"   ✅ дома: {have_str} · 🛒 докупить: {miss_str}")
            elif sug_res.get("pantry_count"):
                miss_str = ", ".join(_esc(m["name"]) for m in missing[:3])
                lines.append(f"   🛒 докупить: {miss_str}")

            short_title = title[:20] + ("…" if len(title) > 20 else "")
            action_btn = (
                InlineKeyboardButton(
                    text=f"🛒 Докупить ({len(missing)})",
                    callback_data=f"kitchen:add_miss:{rid}:2",
                )
                if missing
                else InlineKeyboardButton(
                    text="✅ Приготовил",
                    callback_data=f"kitchen:cook_fast:{rid}:2",
                )
            )
            btn_rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🍳 {short_title} · {t}м",
                        callback_data=f"kitchen:cook_view:{rid}:2:all:0",
                    ),
                    action_btn,
                ]
            )
            if rid and rid not in new_meta["shown_recipe_ids"]:
                new_meta["shown_recipe_ids"].append(rid)
            if title and title not in new_meta["shown_titles"]:
                new_meta["shown_titles"].append(title)
        text = "\n".join(lines)
        btn_rows.append(
            [
                InlineKeyboardButton(text="🔄 Ещё варианты", callback_data="kitchen:more_food"),
                InlineKeyboardButton(text="📅 Меню на 3 дня", callback_data="kitchen:meal_plan"),
            ]
        )
    else:
        client = llm_client_instance or default_llm_client
        if client.is_configured():
            diet_desc = (
                "строго веганские (без мяса, рыбы, яиц и молочных продуктов)"
                if profile == "vegan"
                else "вегетарианские (без мяса и рыбы)"
                if profile == "vegetarian"
                else "обычные домашние"
            )
            meal_word = {"breakfast": "завтрак", "lunch": "обед", "dinner": "ужин"}.get(
                tag_pref or "", "приём пищи"
            )
            avoid_list = ", ".join(already_titles[-12:])
            excl_note = f" Без: {', '.join(excluded)}." if excluded else ""
            sys_prompt = (
                "Ты кулинарный помощник HiDL. Предложи ровно 3 простых домашних блюда по-русски "
                "в формате короткого нумерованного списка (1., 2., 3.) на 2 порции, время готовки до 30 минут, "
                "по 1 строке на блюдо (Название · время — короткая суть). Без лишнего вступления и мед. советов."
            )
            usr_prompt = (
                f"Подбери 3 идеи на {meal_word}. Питание: {diet_desc}.{excl_note}\n"
                + (f"Не повторяй эти блюда: {avoid_list}." if avoid_list else "")
            )
            res = await client.complete_text(sys_prompt, usr_prompt, temperature=0.5, max_tokens=320)
            if res.ok and res.text.strip():
                raw_ideas = res.text.strip()
                for line in raw_ideas.splitlines():
                    cleaned = _IDEA_LINE_NUM_PREFIX_RE.sub("", line).strip()
                    name_part = _IDEA_NAME_SPLIT_RE.split(cleaned, maxsplit=1)[0].strip(" *•_")
                    if name_part and name_part not in new_meta["shown_titles"]:
                        new_meta["shown_titles"].append(name_part)
                text = f"🍳 <b>Новые идеи:</b>\n{_esc(raw_ideas)}"
                btn_rows.append(
                    [
                        InlineKeyboardButton(text="🔄 Ещё варианты", callback_data="kitchen:more_food"),
                        InlineKeyboardButton(text="📅 Меню на 3 дня", callback_data="kitchen:meal_plan"),
                    ]
                )
            else:
                new_meta["shown_recipe_ids"] = []
                text = "🍳 Варианты из книги рецептов закончились — можешь начать круг заново или открыть всю книгу."
                btn_rows.append(
                    [
                        InlineKeyboardButton(text="🔄 Показать сначала", callback_data="kitchen:more_food"),
                        InlineKeyboardButton(text="📅 Меню на 3 дня", callback_data="kitchen:meal_plan"),
                    ]
                )
        else:
            new_meta["shown_recipe_ids"] = []
            text = (
                f"🍳 Все подходящие рецепты из книги ({total_allowed}) уже показаны — "
                "можешь открыть всю книгу или начать круг заново."
            )
            btn_rows.append(
                [
                    InlineKeyboardButton(text="🔄 Показать сначала", callback_data="kitchen:more_food"),
                    InlineKeyboardButton(text="📅 Меню на 3 дня", callback_data="kitchen:meal_plan"),
                ]
            )

    btn_rows.append(
        [
            InlineKeyboardButton(text="📖 Все рецепты", callback_data="kitchen:recipes"),
            InlineKeyboardButton(text="⬅️ Меню", callback_data="main:menu"),
        ]
    )
    kb = InlineKeyboardMarkup(inline_keyboard=btn_rows)

    if record_history:
        await _persist_dialog_turns(
            db,
            uid,
            [
                ("user", raw_text or ("Ещё варианты блюд" if is_more else "Что приготовить?"), None),
                ("assistant", text, new_meta),
            ],
            now_utc=now,
        )

    return text, kb, new_meta


async def render_food_suggestions(
    db,
    user: dict[str, Any],
    *,
    raw_text: str = "",
    more: bool = False,
    query_term: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    record_history: bool = True,
) -> tuple[str, InlineKeyboardMarkup]:
    """Подобрать 3 неповторяющихся рецепта под профиль питания."""
    text, kb, _ = await _render_food_suggestions_with_meta(
        db,
        user,
        raw_text=raw_text,
        more=more,
        query_term=query_term,
        llm_client_instance=llm_client_instance,
        now_utc=now_utc,
        record_history=record_history,
    )
    return text, kb


def _latest_advice_ids(recent_context: Optional[list[dict[str, Any]]]) -> set[str]:
    out: set[str] = set()
    for turn in recent_context or []:
        if turn.get("role") == "assistant":
            meta = turn.get("meta") if isinstance(turn.get("meta"), dict) else {}
            for cid in meta.get("shown_advice_ids") or []:
                if cid:
                    out.add(str(cid))
    return out


_KBJU_STATUS_ONLY_RE = re.compile(
    r"^\s*(?:покажи\s+)?(?:мой\s+|мои\s+)?(?:кбжу|калории|норм[уа]\s+кбжу)(?:\s+на\s+сегодня)?\s*[?!.]*\s*$"
    r"|^\s*сколько\s+(?:у\s+меня\s+)?(?:калорий|ккал|белка|жиров|углеводов|кбжу)\s+осталось(?:\s+на\s+сегодня)?\s*[?!.]*\s*$"
    r"|^\s*(?:что|сколько)\s+(?:мне\s+)?(?:можно\s+)?добрать\s+по\s+(?:белку|кбжу|калориям)\s*[?!.]*\s*$"
)

_KBJU_COACHING_KEYWORDS = (
    "толсте",
    "похуде",
    "надо есть",
    "нужно есть",
    "нельзя",
    "можно ли",
    "если будет",
    "если перее",
    "почему",
    "зачем",
    "объясни",
    "как работа",
    "что значит",
    "дефицит",
    "профицит",
    "поддержан",
    "базовый обмен",
    "минимум",
    "максимум",
    "или это",
    "сжиг",
)


def _is_kbju_coaching_question(raw_text: str) -> bool:
    """Отличить содержательный вопрос тренеру про калории/вес от короткого запроса карточки КБЖУ."""
    clean = str(raw_text or "").strip().lower().replace("ё", "е")
    if not clean:
        return False
    if _KBJU_STATUS_ONLY_RE.match(clean):
        return False
    if any(kw in clean for kw in _KBJU_COACHING_KEYWORDS):
        return True
    if "?" in clean and len(clean.split()) >= 6 and "сколько" not in clean:
        return True
    return False


async def _render_query_today(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    if not is_student_mode(user) and _TODAY_FOOD_MORNING_RE.search(raw_text or ""):
        now = now_utc or utc_now()
        tz = user.get("timezone") or "UTC"
        d_today = local_date_str(now, tz)
        uid_i = int(user["id"])
        events = await calendar_service.get_unified_events_range(db, uid_i, d_today, d_today)
        plan_items = rows_to_dicts(await repo.list_day_plan_items(db, uid_i, d_today))
        open_tasks = [t for t in plan_items if not t.get("done")]
        meal_slot = "breakfast" if "завтрак" in (raw_text or "").casefold() else "normal"
        picked = await kitchen_ai.suggest_meals_now(
            db,
            user,
            meal_slot=(meal_slot if meal_slot == "breakfast" else None),
            limit=2,
            now_utc=now,
        )
        lines = [f"☀️ <b>Утренний брифинг на {format_date_display(d_today)}</b>"]
        if events:
            lines.append("\n🗓 <b>Встречи и слоты:</b>")
            for ev in events[:5]:
                when = "Весь день" if ev.get("is_all_day") else f"{ev.get('start_time')}–{ev.get('end_time')}"
                lines.append(f"• {when} — {_esc(ev.get('title'))}")
        if open_tasks:
            lines.append(f"\n🎯 <b>Главное по плану ({len(open_tasks)} откр.):</b>")
            for t in open_tasks[:3]:
                lines.append(f"• {'❗️ ' if t.get('is_important') else ''}{_esc(t.get('title'))}")
        elif not events:
            lines.append("\n🗓 На сегодня свободный день и открытых задач пока нет.")

        suggs = picked.get("suggestions") or []
        slot_lbl = "На завтрак из холодильника" if meal_slot == "breakfast" else "Быстро поесть из холодильника"
        if suggs:
            lines.append(f"\n🍳 <b>{slot_lbl}:</b>")
            for s in suggs:
                rec = s.get("recipe") or {}
                miss_n = len(s.get("missing") or [])
                miss_txt = "✅ всё дома" if miss_n == 0 else f"не хватает {miss_n}"
                lines.append(
                    f"• <b>{_esc(rec.get('title'))}</b> · {int(rec.get('time_minutes') or 15)} мин ({miss_txt})"
                )
        kb_rows: list[list[InlineKeyboardButton]] = [
            [
                InlineKeyboardButton(text="📅 Полный /today", callback_data="today:menu"),
                InlineKeyboardButton(text="🍳 Что приготовить?", callback_data="kitchen:quick_pick"),
            ],
            [InlineKeyboardButton(text="❄️ Холодильник", callback_data="kitchen:fridge")],
        ]
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb_rows), {"query_type": "today"}

    from utils.today import render_today

    txt, kb = await render_today(db, user)
    return txt, kb, {"query_type": "today"}


async def _render_query_calendar(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    now = now_utc or utc_now()
    tz = user.get("timezone") or "UTC"
    d_today = local_date_str(now, tz)
    d_tomorrow = (datetime.date.fromisoformat(d_today) + datetime.timedelta(days=1)).isoformat()
    events = await calendar_service.get_unified_events_range(db, int(user["id"]), d_today, d_tomorrow)
    today_evs = [e for e in events if e.get("event_date") == d_today]
    tom_evs = [e for e in events if e.get("event_date") == d_tomorrow]
    lines = [f"🗓 <b>Календарь на {format_date_display(d_today)} и завтра</b>"]
    if not events:
        lines.append("\nНа ближайшие два дня событий не запланировано.")
    if today_evs:
        lines.append("\n<b>Сегодня:</b>")
        for ev in today_evs[:8]:
            when = "Весь день" if ev.get("is_all_day") else f"{ev.get('start_time')}–{ev.get('end_time')}"
            lines.append(f"• {when} — {_esc(ev.get('title'))}")
    if tom_evs:
        lines.append("\n<b>Завтра:</b>")
        for ev in tom_evs[:8]:
            when = "Весь день" if ev.get("is_all_day") else f"{ev.get('start_time')}–{ev.get('end_time')}"
            lines.append(f"• {when} — {_esc(ev.get('title'))}")
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🗓 Расписание", callback_data="sched:home"),
                InlineKeyboardButton(text="🔄 Синхр.", callback_data="sched:sync"),
            ],
            [InlineKeyboardButton(text="⬅️ Меню", callback_data="main:menu")],
        ]
    )
    return "\n".join(lines), kb, {"query_type": "calendar"}


async def _render_query_karma(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    now = now_utc or utc_now()
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    state = await repo.get_or_create_karma_state(db, int(user["id"]))
    events = await repo.list_karma_events(db, int(user["id"]), limit=5)
    checkins = await repo.list_pulse_checkins_for_date(db, int(user["id"]), local_date)
    eff = pulse_service.get_effective_schedule(user, local_date)
    txt = karma_service.format_karma_screen(
        user, state, events, checkins, now_utc=now, effective_schedule=eff
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🌙 Открыть «Сон и карма»", callback_data="pulse:hub"),
                InlineKeyboardButton(text="🧠 Портрет привычек", callback_data="pulse:portrait"),
            ],
            [InlineKeyboardButton(text="💡 Совет сейчас", callback_data="advice:more")],
        ]
    )
    return txt, kb, {"query_type": "karma"}


async def _render_query_pantry(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    items = rows_to_dicts(await repo.list_pantry_items(db, user["id"]))
    if not items:
        text = (
            "❄️ <b>Холодильник</b>\nПока пусто. Можешь просто написать или надиктовать: "
            "«купил тофу, гречку и огурцы»."
        )
    else:
        lines = [f"❄️ <b>В холодильнике сейчас ({len(items)}):</b>"]
        for idx, it in enumerate(items[:20], 1):
            qty_s = format_quantity(it.get("amount"), it.get("unit"))
            exp = f" · до {format_date_display(it['expires_at'])}" if it.get("expires_at") else ""
            lines.append(f"{idx}. {_esc(it.get('name'))} ({_esc(qty_s)}){exp}")
        text = "\n".join(lines)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🍳 Что приготовить?", callback_data="kitchen:quick_pick"),
                InlineKeyboardButton(text="❄️ Открыть холодильник", callback_data="kitchen:fridge"),
            ],
            [InlineKeyboardButton(text="⬅️ Меню", callback_data="main:menu")],
        ]
    )
    return text, kb, {"query_type": "pantry"}


async def _render_query_advice(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    is_more = parsed.query_term.strip().lower() == "more"
    prev_ids = _latest_advice_ids(recent_context) if is_more else set()
    reply_html, meta = await advice_service.build_situational_advice_reply(
        db,
        user,
        user_text="" if is_more else raw_text,
        reply_context="" if is_more else reply_context,
        recent_context=None if is_more else recent_context,
        llm_client_instance=llm_client_instance,
        exclude_ids=prev_ids,
        now_utc=now_utc,
    )
    card = meta.get("card") or {}
    if card.get("id"):
        prev_ids.add(str(card["id"]))
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💡 Ещё совет", callback_data="advice:more"),
                InlineKeyboardButton(text="📅 Сегодня", callback_data="today:menu"),
            ],
            [InlineKeyboardButton(text="🌙 Сон и карма", callback_data="pulse:hub")],
        ]
    )
    return reply_html, kb, {"query_type": "advice", "shown_advice_ids": sorted(prev_ids)}


async def _render_query_shopping(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    from handlers import kitchen

    items = rows_to_dicts(await repo.list_shopping_items(db, user["id"], scope="household"))
    gap_query = bool(_SHOPPING_GAP_QUERY_RE.search(raw_text or ""))
    lines: list[str] = []
    if gap_query and not is_student_mode(user):
        now = now_utc or utc_now()
        tz = user.get("timezone") or "UTC"
        d_today = local_date_str(now, tz)
        pantry = rows_to_dicts(await repo.list_pantry_items(db, int(user["id"])))
        expired = [
            str(p.get("name") or "")
            for p in pantry
            if p.get("expires_at") and str(p["expires_at"]) <= d_today and p.get("name")
        ]
        plan_view = await kitchen_ai.get_meal_plan_view(
            db, user, days=2, start_date=d_today, auto_generate=False, now_utc=now
        )
        missing_names: list[str] = []
        seen_miss: set[str] = set()
        for m in plan_view.get("missing_shopping") or []:
            nm = str(m.get("name") or "").strip()
            key = nm.casefold()
            if nm and key not in seen_miss:
                seen_miss.add(key)
                missing_names.append(nm)
        lines.append("🛍 <b>Что стоит докупить в магазине (на 2 дня):</b>")
        if missing_names:
            lines.append("• 📅 По меню не хватает: " + ", ".join(_esc(x) for x in missing_names[:10]))
        if expired:
            lines.append(f"• ❌ Истекло / обновить ({len(expired)}): " + ", ".join(_esc(x) for x in expired[:6]))
        if not missing_names and not expired:
            lines.append("• ✅ По ближайшему меню и свежести холодильника всё ок.")
        lines.append("")

    if not items:
        if lines:
            lines.append("🛒 <b>Список покупок</b> сейчас пуст — можешь надиктовать, что взять.")
        else:
            lines.append("🛒 <b>Список покупок</b>\nПока пусто. Можешь просто написать или надиктовать, что купить.")
        text = "\n".join(lines)
    else:
        bought_cnt = sum(1 for i in items if i.get("is_bought"))
        lines.append(f"🛒 <b>Список покупок</b> (всего: {len(items)}, отмечено: {bought_cnt}):")
        for idx, it in enumerate(items[:15], 1):
            mark = "✅" if it.get("is_bought") else "⭕️"
            lines.append(
                f"{idx}. {mark} {_esc(it['item_name'])} ({_esc(format_quantity(it.get('quantity'), it.get('unit')))})"
            )
        text = "\n".join(lines)
    return text, kitchen.shopping_list_keyboard(items, scope="household"), {"query_type": "shopping"}


async def _render_query_food(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    return await _render_food_suggestions_with_meta(
        db,
        user,
        raw_text=raw_text,
        more=(parsed.query_term.strip().lower() == "more"),
        query_term=parsed.query_term,
        llm_client_instance=llm_client_instance,
        now_utc=now_utc,
        record_history=False,
    )


async def _render_query_diary(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    term = (parsed.query_term or "").strip()
    notes = await repo.search_user_notes(db, user["id"], term, limit=8)
    header = (
        f"🔍 <b>Нашла по запросу «{_esc(term)}»:</b>"
        if term
        else "📓 <b>Последние записи дневника:</b>"
    )
    lines = [header]
    if not notes:
        lines.append("Пока ничего похожего не нашла.")
    else:
        for idx, item in enumerate(notes, 1):
            d = format_date_display(item.get("entry_date") or "")
            src_icon = "🎙" if item.get("source") == "voice" else "💬"
            txt = (item.get("user_text") or item.get("title") or "").strip()
            if len(txt) > 160:
                txt = txt[:157] + "..."
            lines.append(f"{idx}. {d} {src_icon} {_esc(txt)}")
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📓 Открыть дневник", callback_data="diary:tab:diary")],
            [InlineKeyboardButton(text="⬅️ Меню", callback_data="main:menu")],
        ]
    )
    return "\n".join(lines), kb, {"query_type": "diary", "query_term": term}


async def _render_query_kbju(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    if is_student_mode(user):
        return (
            "В режиме «Ученик» подсчёт калорий отключён — ориентируйся на спокойный ритм и самочувствие.",
            None,
            {"query_type": "kbju"},
        )
    if _is_kbju_coaching_question(raw_text):
        reply_html, _meta = await advice_service.build_situational_advice_reply(
            db,
            user,
            user_text=raw_text,
            reply_context=reply_context,
            recent_context=recent_context,
            llm_client_instance=llm_client_instance,
            now_utc=now_utc,
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today"),
                    InlineKeyboardButton(text="⚖ Тело и весы", callback_data="fit:body"),
                ]
            ]
        )
        return reply_html, kb, {"query_type": "advice", "routed_from": "kbju"}
    from handlers import nutrition

    txt, kb = await nutrition.render_kbju_card(db, user, now_utc=now_utc)
    return txt, kb, {"query_type": "kbju"}


async def _render_query_meal_check(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    if is_student_mode(user):
        return (
            "В режиме «Ученик» мы не считаем калории. Ешь спокойно по голоду и настроению — всё ок!",
            None,
            {"query_type": "meal_check"},
        )
    now = now_utc or utc_now()
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    cand = (parsed.query_term or raw_text).strip()
    chk = await fitness_nutrition.evaluate_meal_check(
        db,
        user,
        cand,
        now_utc=now,
        llm_client_instance=llm_client_instance,
    )
    if not chk.get("ok"):
        return (
            "Не совсем поняла блюдо для примерки — назови чуть конкретнее (например: «пицца 2 куска» или «блин в Теремке»).",
            None,
            {"query_type": "meal_check"},
        )
    dish = chk["dish"]
    pid = await repo.create_pending_meal_clarification(
        db,
        int(user["id"]),
        0,
        local_date,
        cand,
        str(dish["title"]),
        str(dish.get("meal_slot") or "snack"),
        dish,
        "",
        status="check",
        source="meal_check",
        auto_commit_minutes=60,
        now_utc=now,
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Съел(а)", callback_data=f"kbju:pcommit:{pid}:1"),
                InlineKeyboardButton(text="🍽 Полпорции", callback_data=f"kbju:pcommit:{pid}:0.5"),
            ],
            [
                InlineKeyboardButton(text="❌ Не буду", callback_data=f"kbju:pdrop:{pid}"),
                InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today"),
            ],
            [
                InlineKeyboardButton(text="🧊 Что из холодильника?", callback_data="kitchen:quick_pick"),
            ],
        ]
    )
    return chk["advice_html"], kb, {"query_type": "meal_check", "pending_id": pid}


async def _render_query_wardrobe(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    if is_student_mode(user):
        return (
            "Режим «Ученик» сейчас сфокусирован на учёбе — раздел гардероба доступен в основном режиме.",
            None,
            {"query_type": "wardrobe"},
        )
    res = await wardrobe_service.suggest_daily_outfit(
        db, user, occasion=raw_text, llm_client_instance=llm_client_instance, now_utc=now_utc
    )
    if not res.get("ok"):
        err = res.get("error")
        msg = (
            "🧺 Все вещи сейчас в стирке! Отметь постиранные в Гардеробе."
            if err == "laundry_only"
            else "👗 В гардеробе пока нет вещей. Пришли фото одежды в чат с подписью «гардероб» или открой раздел."
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="➕ Добавить вещь", callback_data="wardrobe:add"),
                    InlineKeyboardButton(text="👗 Гардероб", callback_data="wardrobe:hub"),
                ],
            ]
        )
        return msg, kb, {"query_type": "wardrobe"}

    items = list(res["items"])
    photo_ids = [
        str(it["telegram_file_id"]) for it in items if str(it.get("telegram_file_id") or "").strip()
    ][:6]
    lines = [
        f"✨ <b>Образ дня</b> ({_esc(res['weather']['label'])})",
        _esc(res["reason"]),
        "",
    ]
    for it in items:
        c_emoji = wardrobe_service.WARDROBE_CAT_LABELS.get(it["category"], "👕").split(" ")[0]
        ph_tag = " 📸" if it.get("telegram_file_id") else ""
        lines.append(f"• {c_emoji} <b>{_esc(it['title'])}</b>{ph_tag}")
    tok = "-".join(str(int(it["id"])) for it in items[:6])
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="👕 Надеваю это", callback_data=f"wardrobe:wear:{tok}"),
                InlineKeyboardButton(text="🔄 Другой вариант", callback_data=f"wardrobe:outfit_alt:{tok}"),
            ],
            [InlineKeyboardButton(text="👗 Открыть гардероб", callback_data="wardrobe:hub")],
        ]
    )
    return "\n".join(lines), kb, {"query_type": "wardrobe", "media_file_ids": photo_ids}


async def _render_query_vault(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    res = await life_vault_service.answer_vault_query(db, user, raw_text)
    kind_hint = str(res.get("kind_hint") or "place")
    rows_kb = [
        [
            InlineKeyboardButton(text="🧠 Открыть раздел", callback_data=f"vault:list:{kind_hint}:0"),
            InlineKeyboardButton(text="🔎 Поиск", callback_data="vault:search"),
        ],
    ]
    if not res.get("found"):
        rows_kb.append([InlineKeyboardButton(text="➕ Запомнить сейчас", callback_data=f"vault:add:{kind_hint}")])
    rows_kb.append([InlineKeyboardButton(text="🏠 Память дома", callback_data="vault:hub")])
    top_fid = str(res.get("top_file_id") or "").strip()
    return (
        res["text"],
        InlineKeyboardMarkup(inline_keyboard=rows_kb),
        {"query_type": "vault", "media_file_ids": ([top_fid] if top_fid else [])},
    )


async def _render_query_culture(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    from handlers import day_agent as day_agent_handler

    txt, kb = await day_agent_handler.render_culture_picks(
        db, user, now_utc=now_utc, user_request=raw_text
    )
    return txt, kb, {"query_type": "culture"}


async def _render_query_agent(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    from handlers import day_agent as day_agent_handler

    adj = day_agent_service.parse_agent_adjustment(raw_text)
    if adj:
        op = adj.get("op")
        adj_note = ""
        if op == "shift":
            res = await day_agent_service.shift_blocks_from(
                db,
                user,
                delta_minutes=int(adj.get("delta_minutes") or 30),
                from_hhmm=adj.get("from_hhmm"),
                now_utc=now_utc,
            )
            cnt = int(res.get("shifted_count") or 0)
            delta = int(res.get("delta_minutes") or 0)
            sign = "+" if delta >= 0 else ""
            adj_note = (
                f"⏰ <i>Сдвинула блоков: {cnt} ({sign}{delta} мин) — обновлённый график ниже:</i>\n\n"
                if cnt
                else "ℹ️ <i>Подходящих открытых блоков для сдвига не нашлось — показываю текущий график:</i>\n\n"
            )
        elif op == "replace":
            res = await day_agent_service.skip_or_replace_block_by_query(
                db,
                user,
                target_kind=adj.get("target_kind"),
                query=str(adj.get("query") or ""),
                replace_with_rest=bool(adj.get("replace_with_rest")),
                now_utc=now_utc,
            )
            if res.get("ok"):
                old_t = _esc(res.get("old_title") or "блок")
                adj_note = (
                    f"🛋 <i>Заменила «{old_t}» на отдых и восстановление:</i>\n\n"
                    if res.get("mode") == "replaced_rest"
                    else f"⏭ <i>Пропустила блок «{old_t}»:</i>\n\n"
                )
            else:
                adj_note = "ℹ️ <i>Такой открытый блок не найден в расписании на сегодня — график ниже:</i>\n\n"
        elif op == "add":
            res = await day_agent_service.add_quick_block_from_text(
                db,
                user,
                title=str(adj.get("title") or "Дело"),
                start_hhmm=str(adj.get("start_hhmm") or "18:00"),
                duration_min=int(adj.get("duration_min") or 60),
                block_kind=str(adj.get("block_kind") or "task"),
                now_utc=now_utc,
            )
            blk = res.get("block") or {}
            adj_note = f"✅ <i>Добавила в график {blk.get('start_time')}–{blk.get('end_time')}: {_esc(blk.get('title'))}</i>\n\n"

        txt, kb = await day_agent_handler.render_agent_hub(db, user, now_utc=now_utc, force_rebuild=False)
        return clamp_telegram_text(adj_note + txt), kb, {"query_type": "agent", "adjustment": op}

    low_q = (raw_text or "").casefold()
    want_rebuild = any(k in low_q for k in ("остаток дня", "до сна", "на остаток", "на вечер", "пересобер"))
    want_full_hub = want_rebuild or any(k in low_q for k in ("расписан", "весь день", "график", "агент дня"))
    tz_str = str(user.get("timezone") or "UTC")
    local_d = local_date_str(now_utc, tz_str)
    now_hhmm = format_time_local(now_utc, tz_str)
    local_hour = int(now_hhmm.split(":")[0]) if ":" in now_hhmm else 12
    if not want_full_hub and local_hour >= 5:
        plan = await day_agent_service.build_day_schedule(db, user, local_date=local_d, now_utc=now_utc)
        active_blk, _, _ = day_agent_service.get_current_and_next_block(plan["blocks"], now_hhmm)
        if active_blk:
            card = await day_agent_handler.render_block_playbook_card(db, user, int(active_blk["id"]))
            if card:
                return card[0], card[1], {"query_type": "agent", "block_id": int(active_blk["id"])}
    txt, kb = await day_agent_handler.render_agent_hub(
        db, user, now_utc=now_utc, force_rebuild=want_rebuild
    )
    if 0 <= local_hour < 5:
        txt = (
            f"🌙 <i>Сейчас {now_hhmm} ночи — лучше отдохнуть и поспать; на наступивший день график готов ниже:</i>\n\n"
            + txt
        )
    return clamp_telegram_text(txt), kb, {"query_type": "agent"}


async def _render_query_fallback(
    _db,
    _user: dict[str, Any],
    parsed: InboxParseResult,
    _raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    fallback_reply = _esc(parsed.reply_text) if parsed.reply_text else (
        "Не совсем поняла, где искать. Могу открыть план на сегодня или дневник."
    )
    return (
        fallback_reply,
        InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="📓 Открыть дневник", callback_data="diary:tab:diary")],
                [InlineKeyboardButton(text="⬅️ Меню", callback_data="main:menu")],
            ]
        ),
        {"query_type": "none"},
    )


_QUERY_RENDERERS: dict[str, Callable[..., Any]] = {
    "today": _render_query_today,
    "calendar": _render_query_calendar,
    "karma": _render_query_karma,
    "pantry": _render_query_pantry,
    "advice": _render_query_advice,
    "shopping": _render_query_shopping,
    "food": _render_query_food,
    "diary": _render_query_diary,
    "kbju": _render_query_kbju,
    "meal_check": _render_query_meal_check,
    "wardrobe": _render_query_wardrobe,
    "vault": _render_query_vault,
    "culture": _render_query_culture,
    "agent": _render_query_agent,
}


async def _build_query_response(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    qt = parsed.query_type
    if is_student_mode(user) and qt in {"shopping", "pantry", "food"}:
        return (
            "В режиме «Ученик» бытовые списки скрыты. Если это идея или дело для себя, напиши её обычным сообщением — я сохраню в дневник или план.",
            None,
            {"query_type": "hidden_household"},
        )
    renderer = _QUERY_RENDERERS.get(qt, _render_query_fallback)
    return await renderer(
        db,
        user,
        parsed,
        raw_text,
        reply_context=reply_context,
        llm_client_instance=llm_client_instance,
        now_utc=now_utc,
        recent_context=recent_context,
    )


_MEAL_HABITUAL_PHRASES: frozenset[str] = frozenset(
    {
        "я так всегда ем",
        "обычная порция",
        "как всегда",
        "как обычно",
        "стандартная порция",
        "все как обычно",
        "да обычная",
        "обычно так и ем",
    }
)
_MEAL_AFFIRMATIVE_PHRASES: frozenset[str] = frozenset(
    {
        "да",
        "конечно",
        "именно",
        "ага",
        "ага да",
        "да конечно",
        "да именно",
        "беру",
        "подтверждаю",
        "записывай",
        "запиши",
    }
)
_MEAL_CHECK_COMMIT_PHRASES: frozenset[str] = frozenset(
    {
        "ок съел", "ок съела", "ок я съел", "ок я съела", "съел", "съела",
        "я съел", "я съела", "ок беру", "ок буду", "ем", "буду", "поел", "поела",
    }
)
_MEAL_CHECK_HALF_PHRASES: frozenset[str] = frozenset(
    {
        "ок полпорции", "полпорции", "половину", "половина", "съем половину", "возьму половину",
    }
)
_MEAL_CHECK_CANCEL_PHRASES: frozenset[str] = frozenset(
    {
        "не буду", "не буду есть", "передумал", "передумала", "пропущу",
    }
)


def _norm_reply_phrase(raw: str) -> str:
    cleaned = _PUNCT_ONLY_STRIP_RE.sub(" ", str(raw or "").lower().replace("ё", "е"))
    return _WHITESPACE_COLLAPSE_RE.sub(" ", cleaned).strip()


async def _handle_pending_meal_reply(
    db,
    user: dict[str, Any],
    inbox_row: dict[str, Any],
    raw_text: str,
    now_utc: datetime.datetime,
    llm_client_instance: Optional[LLMClient],
) -> tuple[Optional[InboxProcessOutcome], str]:
    """Обработать ответ на активное уточнение еды (или авто-зафиксировать при смене темы)."""
    if is_student_mode(user):
        return None, ""
    uid = int(user["id"])
    inbox_id = int(inbox_row["id"])
    norm_txt = _norm_reply_phrase(raw_text)
    pending = await repo.get_active_pending_meal(db, uid, now_utc=now_utc)
    if pending is None:
        check_pending = await repo.get_latest_meal_check(db, uid, now_utc=now_utc)
        if check_pending is not None and norm_txt in (
            _MEAL_AFFIRMATIVE_PHRASES
            | _MEAL_CHECK_COMMIT_PHRASES
            | _MEAL_CHECK_HALF_PHRASES
            | _MEAL_CHECK_CANCEL_PHRASES
        ):
            if norm_txt in _MEAL_CHECK_CANCEL_PHRASES or fitness_nutrition.is_meal_cancel_reply(raw_text):
                await repo.resolve_pending_meal(db, int(check_pending["id"]), status="cancelled")
                await repo.update_inbox_message(db, inbox_id, status="processed")
                updated_row = await repo.get_inbox_message(db, uid, inbox_id) or inbox_row
                body = f"Окей, «{_esc(check_pending.get('title') or 'блюдо')}» не записываю 👍"
                await _persist_dialog_turns(
                    db, uid, [("user", raw_text, None), ("assistant", body, {"query_type": "none"})], now_utc=now_utc
                )
                return (
                    InboxProcessOutcome(
                        inbox_id=inbox_id,
                        status="processed",
                        is_duplicate=False,
                        source=updated_row.get("source") or "text",
                        raw_text=raw_text,
                        actions=[],
                        clarifications=[],
                        used_llm=False,
                        reply_text=body,
                        reply_markup=None,
                    ),
                    "",
                )
            mult = 0.5 if norm_txt in _MEAL_CHECK_HALF_PHRASES else 1.0
            committed = await commit_pending_meal(
                db, user, check_pending, mult=mult, status="committed", now_utc=now_utc
            )
            await repo.update_inbox_message(db, inbox_id, status="processed")
            updated_row = await repo.get_inbox_message(db, uid, inbox_id) or inbox_row
            rem_txt = ""
            if not committed["advice"]["targets"].get("mindful_mode"):
                rem = committed["advice"]["remaining"]
                rem_txt = f"\nОстаток на сегодня: <b>{rem['kcal']} ккал</b> · белок {rem['protein_g']} г"
            reply_body = (
                f"🍽 Записала: <b>{_esc(committed['title'])}</b> — ~{committed['kcal']} ккал "
                f"(Б {committed['protein_g']:g} / Ж {committed['fat_g']:g} / У {committed['carbs_g']:g}){rem_txt}"
            )
            await _persist_dialog_turns(
                db, uid, [("user", raw_text, None), ("assistant", reply_body, {"query_type": "none"})], now_utc=now_utc
            )
            return (
                InboxProcessOutcome(
                    inbox_id=inbox_id,
                    status="processed",
                    is_duplicate=False,
                    source=updated_row.get("source") or "text",
                    raw_text=raw_text,
                    actions=[],
                    clarifications=[],
                    used_llm=False,
                    reply_text=reply_body,
                    reply_markup=None,
                ),
                "",
            )
        return None, ""

    if fitness_nutrition.is_meal_cancel_reply(raw_text):
        await repo.resolve_pending_meal(db, int(pending["id"]), status="cancelled")
        await repo.update_inbox_message(db, inbox_id, status="processed")
        updated_row = await repo.get_inbox_message(db, uid, inbox_id) or inbox_row
        v_line = _voice_prefix_line(updated_row)
        body = "👌 Ок, не записываю этот приём."
        await _persist_dialog_turns(
            db, uid, [("user", raw_text, None), ("assistant", body, {"query_type": "none"})], now_utc=now_utc
        )
        return (
            InboxProcessOutcome(
                inbox_id=inbox_id,
                status="processed",
                is_duplicate=False,
                source=updated_row.get("source") or "text",
                raw_text=raw_text,
                actions=[],
                clarifications=[],
                used_llm=False,
                reply_text=(f"{v_line}\n\n{body}" if v_line else body),
                reply_markup=None,
            ),
            "",
        )

    is_habitual = norm_txt in _MEAL_HABITUAL_PHRASES
    is_affirm = norm_txt in _MEAL_AFFIRMATIVE_PHRASES
    if is_habitual or is_affirm or fitness_nutrition.is_lazy_accept_reply(raw_text):
        committed = await commit_pending_meal(
            db, user, pending, mult=1.0, status="committed", now_utc=now_utc
        )
        await repo.update_inbox_message(db, inbox_id, status="processed")
        updated_row = await repo.get_inbox_message(db, uid, inbox_id) or inbox_row
        v_line = _voice_prefix_line(updated_row)
        rem_txt = ""
        if not committed["advice"]["targets"].get("mindful_mode"):
            rem = committed["advice"]["remaining"]
            rem_txt = f"\nОстаток на сегодня: <b>{rem['kcal']} ккал</b> · белок +{rem['protein_g']} г"
        lead = (
            "👌 Поняла, записала привычную порцию:"
            if is_habitual
            else ("👌 Записала:" if is_affirm else "👌 Без заморочек — записала примерно:")
        )
        reply_body = (
            f"{lead} <b>{_esc(committed['title'])}</b>\n"
            f"🔥 ~<b>{committed['kcal']} ккал</b> (Б {committed['protein_g']:g}/Ж {committed['fat_g']:g}/У {committed['carbs_g']:g}){rem_txt}"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="✏️ Уточнить", callback_data=f"kbju:refine:{committed['meal_id']}"),
                    InlineKeyboardButton(text="🗑 Удалить", callback_data=f"kbju:del:{committed['meal_id']}"),
                ],
                [InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today")],
            ]
        )
        await _persist_dialog_turns(
            db, uid, [("user", raw_text, None), ("assistant", reply_body, {"query_type": "none"})], now_utc=now_utc
        )
        return (
            InboxProcessOutcome(
                inbox_id=inbox_id,
                status="processed",
                is_duplicate=False,
                source=updated_row.get("source") or "text",
                raw_text=raw_text,
                actions=[],
                clarifications=[],
                used_llm=False,
                reply_text=(f"{v_line}\n\n{reply_body}" if v_line else reply_body),
                reply_markup=kb,
            ),
            "",
        )

    if fitness_nutrition.looks_like_meal_clarification(raw_text):
        vocab = await _get_user_food_vocab(db, uid, is_student=False)
        norm_reply_txt, _ = normalize_text_with_vocab(raw_text, vocab) if vocab else (raw_text, [])
        combined = f"{pending['raw_text']} ({norm_reply_txt})"
        refined = await fitness_nutrition.parse_meal_input(
            raw_text=combined,
            llm_client_instance=llm_client_instance,
            db=db,
            user_id=uid,
            allow_clarification=False,
            allow_web_lookup=True,
        )
        committed = await commit_pending_meal(
            db,
            user,
            pending,
            mult=1.0,
            status="refined",
            refined_meal=(refined if refined.get("ok") else None),
            now_utc=now_utc,
        )
        await repo.update_inbox_message(db, inbox_id, status="processed")
        updated_row = await repo.get_inbox_message(db, uid, inbox_id) or inbox_row
        v_line = _voice_prefix_line(updated_row)
        rem_txt = ""
        if not committed["advice"]["targets"].get("mindful_mode"):
            rem = committed["advice"]["remaining"]
            rem_txt = f"\nОстаток на сегодня: <b>{rem['kcal']} ккал</b> · белок +{rem['protein_g']} г"
        reply_body = (
            f"✅ Уточнила и записала: <b>{_esc(committed['title'])}</b>\n"
            f"🔥 <b>{committed['kcal']} ккал</b> (Б {committed['protein_g']:g}/Ж {committed['fat_g']:g}/У {committed['carbs_g']:g}){rem_txt}"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="✏️ Поправить", callback_data=f"kbju:refine:{committed['meal_id']}"),
                    InlineKeyboardButton(text="🗑 Удалить", callback_data=f"kbju:del:{committed['meal_id']}"),
                ],
                [InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today")],
            ]
        )
        await _persist_dialog_turns(
            db, uid, [("user", raw_text, None), ("assistant", reply_body, {"query_type": "none"})], now_utc=now_utc
        )
        return (
            InboxProcessOutcome(
                inbox_id=inbox_id,
                status="processed",
                is_duplicate=False,
                source=updated_row.get("source") or "text",
                raw_text=raw_text,
                actions=[],
                clarifications=[],
                used_llm=bool(refined.get("used_llm")),
                reply_text=(f"{v_line}\n\n{reply_body}" if v_line else reply_body),
                reply_markup=kb,
            ),
            "",
        )

    # Пользователь переключился на другую тему — тихо фиксируем прошлый приём примерно
    auto_res = await commit_pending_meal(
        db, user, pending, mult=1.0, status="auto_committed", now_utc=now_utc
    )
    preface = (
        f"📌 Прошлый приём записала примерно: <i>{_esc(auto_res['title'])}</i> (~{auto_res['kcal']} ккал)\n\n"
    )
    return None, preface


async def _handle_query_intent(
    db,
    user: dict[str, Any],
    inbox_row: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str,
    llm_client_instance: Optional[LLMClient],
    now_utc: datetime.datetime,
    recent_ctx: list[dict[str, Any]],
    preface_note: str,
) -> InboxProcessOutcome:
    uid = int(user["id"])
    inbox_id = int(inbox_row["id"])
    await repo.update_inbox_message(
        db,
        inbox_id,
        status="answered",
        llm_provider=parsed.llm_provider,
        llm_model=parsed.llm_model,
        llm_raw_json=parsed.llm_raw_json,
        llm_error=parsed.llm_error or "",
    )
    updated_row = await repo.get_inbox_message(db, user["id"], inbox_id) or inbox_row
    body_text, reply_markup, query_meta = await _build_query_response(
        db,
        user,
        parsed,
        raw_text,
        reply_context=reply_context,
        llm_client_instance=llm_client_instance,
        now_utc=now_utc,
        recent_context=recent_ctx,
    )
    voice_line = _voice_prefix_line(updated_row)
    reply_text = f"{voice_line}\n\n{body_text}" if voice_line else body_text
    if preface_note:
        reply_text = preface_note + reply_text
    await _persist_dialog_turns(
        db,
        uid,
        [("user", raw_text, None), ("assistant", body_text, query_meta)],
        now_utc=now_utc,
    )
    return InboxProcessOutcome(
        inbox_id=inbox_id,
        status="answered",
        is_duplicate=False,
        source=updated_row.get("source") or "text",
        raw_text=raw_text,
        actions=[],
        clarifications=[],
        llm_error=parsed.llm_error,
        used_llm=parsed.used_llm,
        reply_text=reply_text,
        reply_markup=reply_markup,
        media_file_ids=list((query_meta or {}).get("media_file_ids") or []),
    )


async def _handle_chat_intent(
    db,
    user: dict[str, Any],
    inbox_row: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    now_utc: datetime.datetime,
    preface_note: str,
) -> InboxProcessOutcome:
    uid = int(user["id"])
    inbox_id = int(inbox_row["id"])
    await repo.update_inbox_message(
        db,
        inbox_id,
        status="replied",
        llm_provider=parsed.llm_provider,
        llm_model=parsed.llm_model,
        llm_raw_json=parsed.llm_raw_json,
        llm_error=parsed.llm_error or "",
    )
    updated_row = await repo.get_inbox_message(db, user["id"], inbox_id) or inbox_row
    chat_msg = _esc(parsed.reply_text or "Я здесь. Как ты сегодня?")
    voice_line = _voice_prefix_line(updated_row)
    reply_text = f"{voice_line}\n\n{chat_msg}" if voice_line else chat_msg
    if preface_note:
        reply_text = preface_note + reply_text
    await _persist_dialog_turns(
        db,
        uid,
        [("user", raw_text, None), ("assistant", chat_msg, {"query_type": "none"})],
        now_utc=now_utc,
    )
    chat_kb = build_inbox_keyboard(
        inbox_id,
        [],
        llm_error=parsed.llm_error,
        intent="chat",
        raw_text=raw_text,
        user=user,
    )
    return InboxProcessOutcome(
        inbox_id=inbox_id,
        status="replied",
        is_duplicate=False,
        source=updated_row.get("source") or "text",
        raw_text=raw_text,
        actions=[],
        clarifications=[],
        llm_error=parsed.llm_error,
        used_llm=parsed.used_llm,
        reply_text=reply_text,
        reply_markup=(chat_kb if chat_kb.inline_keyboard else None),
    )


async def _append_wrapup_priorities_or_support(
    db,
    uid: int,
    raw_text: str,
    parsed: InboxParseResult,
    snapshot: dict[str, Any],
    now_utc: datetime.datetime,
    tz: str,
) -> str:
    support_reply = parsed.reply_text
    if _WRAPUP_MARKER_RE.search(raw_text or "") and _TOMORROW_PRIO_MARKER_RE.search(raw_text or ""):
        d_today = local_date_str(now_utc, tz)
        d_tomorrow = (datetime.date.fromisoformat(d_today) + datetime.timedelta(days=1)).isoformat()
        tom_tasks = [t for t in rows_to_dicts(await repo.list_day_plan_items(db, uid, d_tomorrow)) if not t.get("done")]
        if len(tom_tasks) < 3:
            today_open = [t for t in rows_to_dicts(await repo.list_day_plan_items(db, uid, d_today)) if not t.get("done")]
            seen_t = {str(t.get("title") or "").strip().casefold() for t in tom_tasks}
            for t in today_open:
                nm = str(t.get("title") or "").strip().casefold()
                if nm and nm not in seen_t:
                    tom_tasks.append(t)
                    seen_t.add(nm)
        tom_evs = await calendar_service.get_unified_events_range(db, uid, d_tomorrow, d_tomorrow)
        prio_lines: list[str] = []
        if tom_tasks:
            prio_lines.append("На завтра предлагаю 3 фокуса из твоих дел:")
            for idx, t in enumerate(tom_tasks[:3], 1):
                prio_lines.append(f"{idx}. {t.get('title')}")
        if tom_evs:
            ev_s = ", ".join(
                f"{e.get('start_time') or 'день'} {e.get('title')}" for e in tom_evs[:3]
            )
            prio_lines.append(f"По календарю завтра: {ev_s}.")
        if prio_lines:
            extra = "\n".join(prio_lines)
            support_reply = f"{support_reply}\n\n{extra}".strip() if support_reply else extra
            if parsed.intent != "support":
                parsed.intent = "support"
    elif parsed.intent == "support" and (not parsed.used_llm or not (support_reply or "").strip()):
        card = advice_service.pick_situational_advice(snapshot, raw_text)
        micro = str(card.get("micro_step") or "").strip()
        tone_line = str(card.get("selected_tone_text") or "").strip()
        if tone_line and micro:
            support_reply = f"{tone_line}\nМикро-шаг сейчас: {micro}"
    return support_reply




async def _try_handle_pulse_slot_preference(
    db,
    user: dict[str, Any],
    inbox_row: dict[str, Any],
    raw_text: str,
    now_utc: datetime.datetime,
) -> tuple[Optional[InboxProcessOutcome], list[ParsedInboxItem], str]:
    """Обработать фразу вроде «я не обедаю» и сразу выключить слот Пульса и плана дня."""
    if is_student_mode(user):
        return None, [], raw_text
    slots = _extract_habitual_disabled_meal_slots(raw_text)
    if not slots:
        return None, [], raw_text

    disabled_names: list[str] = []
    applied_items: list[ParsedInboxItem] = []
    first_slot = slots[0]
    for slot_key in slots:
        res = await pulse_service.set_pulse_slot_enabled(db, user, slot_key, False, now_utc=now_utc)
        if res.get("ok"):
            s_title = str(res.get("title") or pulse_service.SLOT_TITLES.get(slot_key, slot_key))
            disabled_names.append(s_title)
            applied_items.append(
                ParsedInboxItem(
                    kind="pulse_slot_toggle",
                    title=f"Слот «{s_title}» отключён",
                    source_quote=raw_text,
                    category=slot_key,
                )
            )
    if not disabled_names:
        return None, [], raw_text

    refreshed_user = await repo.get_user(db, int(user["id"]))
    if refreshed_user:
        user.update(dict(refreshed_user))

    remaining_text = _strip_slot_pref_clauses(raw_text)
    names_txt = ", ".join(f"«{_esc(n)}»" for n in disabled_names)
    is_pure_pref = not remaining_text or bool(_SLOT_META_ONLY_RE.fullmatch(remaining_text))
    if not is_pure_pref and remaining_text:
        return None, applied_items, remaining_text

    inbox_id = int(inbox_row["id"])
    uid = int(user["id"])
    await repo.update_inbox_message(db, inbox_id, status="processed")
    updated_row = await repo.get_inbox_message(db, uid, inbox_id) or inbox_row
    v_line = _voice_prefix_line(updated_row)
    body = (
        f"👌 Поняла! Отключила слот {names_txt} в Пульсе и плане дня — "
        "больше не буду присылать чек-ины и списывать карму за него."
    )
    first_lbl = pulse_service.SLOT_TITLES.get(first_slot, first_slot)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=f"↩️ Вернуть «{first_lbl}»", callback_data=f"pulse:slot_toggle:{first_slot}"),
                InlineKeyboardButton(text="⚙️ Слоты дня", callback_data="pulse:slots_menu"),
            ]
        ]
    )
    await _persist_dialog_turns(
        db,
        uid,
        [("user", raw_text, None), ("assistant", body, {"query_type": "none"})],
        now_utc=now_utc,
    )
    return (
        InboxProcessOutcome(
            inbox_id=inbox_id,
            status="processed",
            is_duplicate=False,
            source=updated_row.get("source") or "text",
            raw_text=raw_text,
            actions=[],
            clarifications=[],
            used_llm=False,
            reply_text=(f"{v_line}\n\n{body}" if v_line else body),
            reply_markup=kb,
        ),
        [],
        "",
    )


async def _analyze_and_persist_inner(
    db,
    user: dict[str, Any],
    inbox_row: dict[str, Any],
    raw_text: str,
    now_utc: datetime.datetime,
    llm_client_instance: Optional[LLMClient] = None,
    reply_context: str = "",
) -> InboxProcessOutcome:
    tz = user.get("timezone") or "UTC"
    local_date = inbox_row.get("local_date") or local_date_str(now_utc, tz)
    uid = int(user["id"])
    inbox_id = int(inbox_row["id"])

    early_outcome, preface_note = await _handle_pending_meal_reply(
        db, user, inbox_row, raw_text, now_utc, llm_client_instance
    )
    if early_outcome is not None:
        return early_outcome

    slot_outcome, applied_slot_items, effective_text = await _try_handle_pulse_slot_preference(
        db, user, inbox_row, raw_text, now_utc
    )
    if slot_outcome is not None:
        return slot_outcome

    recent_ctx = await _load_recent_context(db, uid, now_utc)
    ctx_for_parser = list(recent_ctx)
    if str(reply_context or "").strip():
        ctx_for_parser.append(
            {"role": "assistant", "text": str(reply_context).strip()[:400], "is_reply_context": True}
        )

    # Sprint 30: многошаговые EA-поручения идут в bounded tool-calling агент,
    # при ошибке/таймауте/пустом ответе (если ничего ещё не создано) мягко откатываемся на классический пайплайн.
    ea_client = llm_client_instance or default_llm_client
    if (
        not is_explicit_recipe_capture(effective_text)
        and not applied_slot_items
        and ea_client.is_configured()
        and hasattr(ea_client, "complete_with_tools")
        and ea_agent_service.should_use_ea_agent(effective_text)
    ):
        ea_reply, ea_actions, ea_err = await ea_agent_service.run_ea_agent(
            db,
            user,
            effective_text,
            inbox_id=inbox_id,
            dialog_history=ctx_for_parser,
            llm_client_instance=ea_client,
            now_utc=now_utc,
        )
        if (not ea_err and ea_reply.strip()) or ea_actions:
            if not ea_reply.strip():
                ea_reply = "Я подготовила часть шагов — проверь ниже и подтверди, если всё ок."
            has_awaiting = any(a.get("status") == "awaiting_confirm" for a in ea_actions)
            ea_status = "processed" if ea_actions else "replied"
            await repo.update_inbox_message(
                db,
                inbox_id,
                status=ea_status,
                llm_provider="ea_agent",
                llm_model="",
                llm_raw_json="",
                llm_error="",
            )
            updated_row = await repo.get_inbox_message(db, user["id"], inbox_id) or inbox_row
            ea_kb = build_inbox_keyboard(
                inbox_id,
                ea_actions,
                intent="capture" if ea_actions else "chat",
                raw_text=raw_text,
                user=user,
            )
            voice_line = _voice_prefix_line(updated_row)
            final_reply = _esc(ea_reply.strip())
            if voice_line:
                final_reply = f"{voice_line}\n\n{final_reply}"
            if preface_note:
                final_reply = preface_note + final_reply
            if has_awaiting:
                awaiting_lines = [_format_action_line(a) for a in ea_actions if a.get("status") == "awaiting_confirm"]
                if awaiting_lines:
                    final_reply = final_reply + "\n\n" + "\n".join(awaiting_lines)
            final_reply = clamp_telegram_text(final_reply, limit=3900)
            await _persist_dialog_turns(
                db,
                uid,
                [("user", raw_text, None), ("assistant", final_reply, {"query_type": "none"})],
                now_utc=now_utc,
            )
            return InboxProcessOutcome(
                inbox_id=inbox_id,
                status=ea_status,
                is_duplicate=False,
                source=updated_row.get("source") or "text",
                raw_text=raw_text,
                actions=ea_actions,
                clarifications=[],
                llm_error=None,
                used_llm=True,
                reply_text=final_reply,
                reply_markup=(ea_kb if ea_kb.inline_keyboard else None),
            )

    snapshot = await context_builder.build_user_day_snapshot(db, user, now_utc=now_utc)
    if is_explicit_recipe_capture(effective_text):
        parsed = InboxParseResult(
            items=[
                ParsedInboxItem(
                    kind="recipe_add",
                    title="Рецепт",
                    source_quote=effective_text,
                )
            ],
            used_llm=False,
            intent="capture",
        )
    else:
        ctx_for_llm = context_builder.format_context_for_llm(snapshot)
        food_vocab = await _get_user_food_vocab(db, uid, is_student=is_student_mode(user))
        already_applied = [
            f"pulse_slot:{it.category}=off"
            for it in applied_slot_items
            if it.category
        ]
        parsed = await analyze_inbox_text(
            effective_text,
            now_utc=now_utc,
            tz_str=tz,
            llm_client_instance=llm_client_instance,
            recent_context=ctx_for_parser,
            user_context_block=ctx_for_llm,
            already_applied=already_applied or None,
            food_vocab=food_vocab or None,
        )

    if parsed.intent == "query" and not applied_slot_items:
        return await _handle_query_intent(
            db,
            user,
            inbox_row,
            parsed,
            raw_text,
            reply_context=reply_context,
            llm_client_instance=llm_client_instance,
            now_utc=now_utc,
            recent_ctx=recent_ctx,
            preface_note=preface_note,
        )

    if parsed.intent == "chat" and not parsed.items and not applied_slot_items:
        return await _handle_chat_intent(
            db,
            user,
            inbox_row,
            parsed,
            raw_text,
            now_utc=now_utc,
            preface_note=preface_note,
        )

    if applied_slot_items and parsed.intent in {"chat", "query"}:
        parsed.intent = "capture"

    actions, clarifications = await _persist_parsed_items(
        db,
        user,
        inbox_row,
        parsed,
        local_date,
        now_utc=now_utc,
        llm_client_instance=llm_client_instance,
        extra_items=applied_slot_items or None,
    )
    support_reply = await _append_wrapup_priorities_or_support(
        db, uid, raw_text, parsed, snapshot, now_utc, tz
    )

    new_status = "needs_clarification" if clarifications else "processed"
    await repo.update_inbox_message(
        db,
        inbox_id,
        status=new_status,
        llm_provider=parsed.llm_provider,
        llm_model=parsed.llm_model,
        llm_raw_json=parsed.llm_raw_json,
        llm_error=parsed.llm_error or "",
    )
    updated_row = await repo.get_inbox_message(db, user["id"], inbox_id) or inbox_row
    reply_text, reply_markup = render_inbox_summary(
        updated_row,
        actions,
        llm_error=parsed.llm_error,
        intent=parsed.intent,
        support_reply=support_reply,
        user=user,
    )
    if preface_note:
        reply_text = preface_note + reply_text
    await _persist_dialog_turns(
        db,
        uid,
        [("user", raw_text, None), ("assistant", reply_text, {"query_type": "none"})],
        now_utc=now_utc,
    )
    return InboxProcessOutcome(
        inbox_id=inbox_id,
        status=new_status,
        is_duplicate=False,
        source=updated_row.get("source") or "text",
        raw_text=raw_text,
        actions=actions,
        clarifications=clarifications,
        llm_error=parsed.llm_error,
        used_llm=parsed.used_llm,
        reply_text=reply_text,
        reply_markup=reply_markup,
    )


async def _analyze_and_persist(
    db,
    user: dict[str, Any],
    inbox_row: dict[str, Any],
    raw_text: str,
    now_utc: datetime.datetime,
    llm_client_instance: Optional[LLMClient] = None,
    reply_context: str = "",
) -> InboxProcessOutcome:
    uid = int(user["id"])
    inbox_id = int(inbox_row["id"])
    try:
        return await _analyze_and_persist_inner(
            db,
            user,
            inbox_row,
            raw_text,
            now_utc,
            llm_client_instance=llm_client_instance,
            reply_context=reply_context,
        )
    except Exception as exc:  # noqa: BLE001
        err_msg = f"{exc.__class__.__name__}: {str(exc)[:300]}"
        log_error(f"[inbox] analyze_and_persist failed inbox_id={inbox_id} uid={uid}: {err_msg}")
        try:
            await repo.mark_inbox_message_failed(db, inbox_id, err_msg, user_id=uid)
        except Exception:
            pass
        retry_kb = (
            InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="🔁 Переразобрать", callback_data=f"inbox:retry_llm:{inbox_id}")]
                ]
            )
            if str(raw_text or "").strip()
            else None
        )
        return InboxProcessOutcome(
            inbox_id=inbox_id,
            status="failed",
            is_duplicate=False,
            source=str(inbox_row.get("source") or "text"),
            raw_text=str(raw_text or ""),
            llm_error=err_msg,
            reply_text="⚠️ Не удалось разобрать сообщение — я сохранила исходный текст. Можно нажать «🔁 Переразобрать».",
            reply_markup=retry_kb,
        )


async def capture_and_process_text(
    db,
    user: dict[str, Any],
    *,
    chat_id: int,
    message_id: Optional[int],
    text: str,
    reply_context: str = "",
    now_utc: Optional[datetime.datetime] = None,
    llm_client_instance: Optional[LLMClient] = None,
) -> InboxProcessOutcome:
    now = now_utc or utc_now()
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    clean_text = (text or "").strip()

    row, created = await repo.create_inbox_message_if_new(
        db,
        user_id=user["id"],
        chat_id=chat_id,
        telegram_message_id=message_id,
        source="text",
        local_date=local_date,
        raw_text=clean_text,
        status="received",
    )
    if not created:
        return InboxProcessOutcome(
            inbox_id=int(row.get("id") or 0),
            status=str(row.get("status") or "processed"),
            is_duplicate=True,
            source="text",
            raw_text=str(row.get("raw_text") or clean_text),
            reply_text="Это сообщение я уже сохранила, дубликаты не создавала.",
        )

    return await _analyze_and_persist(
        db,
        user,
        row,
        clean_text,
        now,
        llm_client_instance=llm_client_instance,
        reply_context=reply_context,
    )


async def capture_and_process_voice(
    db,
    bot,
    user: dict[str, Any],
    *,
    chat_id: int,
    message_id: Optional[int],
    voice,
    reply_context: str = "",
    now_utc: Optional[datetime.datetime] = None,
    stt_fn: Optional[Callable[..., Any]] = None,
    llm_client_instance: Optional[LLMClient] = None,
) -> InboxProcessOutcome:
    now = now_utc or utc_now()
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    file_id = getattr(voice, "file_id", None)
    file_unique_id = getattr(voice, "file_unique_id", None)
    duration = getattr(voice, "duration", None)

    row, created = await repo.create_inbox_message_if_new(
        db,
        user_id=user["id"],
        chat_id=chat_id,
        telegram_message_id=message_id,
        source="voice",
        local_date=local_date,
        raw_text=None,
        telegram_file_id=file_id,
        telegram_file_unique_id=file_unique_id,
        duration_sec=duration,
        status="received",
    )
    if not created:
        return InboxProcessOutcome(
            inbox_id=int(row.get("id") or 0),
            status=str(row.get("status") or "processed"),
            is_duplicate=True,
            source="voice",
            raw_text=str(row.get("raw_text") or ""),
            reply_text="Это голосовое я уже сохранила, дубликаты не создавала.",
        )

    inbox_id = int(row["id"])
    max_sec = stt.max_voice_duration_sec()
    if duration is not None and int(duration) > max_sec:
        await repo.update_inbox_message(
            db, inbox_id, status="failed_stt", stt_error="too_long"
        )
        return InboxProcessOutcome(
            inbox_id=inbox_id,
            status="failed_stt",
            is_duplicate=False,
            source="voice",
            stt_error="too_long",
            reply_text=(
                f"Голосовое длиннее {max_sec} сек — запись сохранила, но не смогла расшифровать. "
                "Пришли покороче или текстом."
            ),
        )

    if stt_fn is None and not stt.stt_enabled():
        await repo.update_inbox_message(
            db, inbox_id, status="failed_stt", stt_error="stt_not_configured"
        )
        return InboxProcessOutcome(
            inbox_id=inbox_id,
            status="failed_stt",
            is_duplicate=False,
            source="voice",
            stt_error="stt_not_configured",
            reply_text=(
                "Голосовое сохранила, но сервис расшифровки (STT) пока не подключён. "
                "Напиши это же текстом — сразу разберу и запишу."
            ),
        )

    audio_bytes, dl_err = await stt.download_telegram_voice(bot, voice)
    if not audio_bytes:
        await repo.update_inbox_message(
            db, inbox_id, status="failed_stt", stt_error=dl_err or "download_failed"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🔁 Повторить расшифровку", callback_data=f"inbox:retry_stt:{inbox_id}")]
            ]
        )
        return InboxProcessOutcome(
            inbox_id=inbox_id,
            status="failed_stt",
            is_duplicate=False,
            source="voice",
            stt_error=dl_err or "download_failed",
            reply_text="Запись сохранила, но не смогла скачать аудио из Telegram. Можем повторить или напиши текстом.",
            reply_markup=kb,
        )

    mime_type = getattr(voice, "mime_type", None) or "audio/ogg"
    filename = "voice.mp4" if "mp4" in mime_type else "voice.ogg"
    prompt_hint = await _build_stt_prompt_hint(
        db, int(user["id"]), local_date=local_date, is_student=is_student_mode(user)
    )
    if stt_fn is not None:
        raw_res = await _invoke_stt_callable(
            stt_fn,
            audio_bytes,
            filename=filename,
            mime_type=mime_type,
            prompt_hint=prompt_hint,
        )
        if isinstance(raw_res, stt.STTResult):
            stt_res = raw_res
        elif isinstance(raw_res, str) and raw_res.strip():
            stt_res = stt.STTResult(ok=True, text=raw_res.strip(), provider="custom")
        else:
            stt_res = stt.STTResult(ok=False, error="empty_transcript")
    else:
        stt_res = await _invoke_stt_callable(
            stt.transcribe_voice,
            audio_bytes,
            filename=filename,
            mime_type=mime_type,
            prompt_hint=prompt_hint,
        )

    if not stt_res.ok or not stt_res.text.strip():
        await repo.update_inbox_message(
            db,
            inbox_id,
            status="failed_stt",
            stt_provider=stt_res.provider,
            stt_error=stt_res.error or "stt_failed",
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🔁 Повторить расшифровку", callback_data=f"inbox:retry_stt:{inbox_id}")]
            ]
        )
        return InboxProcessOutcome(
            inbox_id=inbox_id,
            status="failed_stt",
            is_duplicate=False,
            source="voice",
            stt_error=stt_res.error or "stt_failed",
            reply_text=(
                "Голосовое сохранила, но расшифровать сейчас не получилось. "
                "Можно нажать «Повторить» или прислать текстом."
            ),
            reply_markup=kb,
        )

    transcript = stt_res.text.strip()
    await repo.update_inbox_message(
        db,
        inbox_id,
        raw_text=transcript,
        stt_provider=stt_res.provider,
        stt_error="",
        status="transcribed",
    )
    updated_row = await repo.get_inbox_message(db, user["id"], inbox_id) or row
    return await _analyze_and_persist(
        db,
        user,
        updated_row,
        transcript,
        now,
        llm_client_instance=llm_client_instance,
        reply_context=reply_context,
    )




async def confirm_inbox_action(
    db,
    user: dict[str, Any],
    action_id: int,
    now_utc: Optional[datetime.datetime] = None,
) -> tuple[bool, str]:
    """Подтвердить крупное голосовое/текстовое действие (перенос хвостов или сдвиг отбоя)."""
    action = await repo.get_inbox_action(db, user["id"], action_id)
    if not action or action.get("status") != "awaiting_confirm":
        return False, "Это действие уже обработано или отменено."

    now = now_utc or utc_now()
    payload = _load_payload(action)
    kind = str(payload.get("kind") or action.get("item_kind") or "")
    inbox_id = int(action["inbox_message_id"])

    if kind == "rollover_tasks":
        from_date = str(payload.get("from_date") or local_date_str(now, user.get("timezone") or "UTC"))
        to_date = str(
            payload.get("to_date")
            or (datetime.date.fromisoformat(from_date) + datetime.timedelta(days=1)).isoformat()
        )
        moved = await repo.rollover_unfinished_day_plan_items(db, user["id"], from_date, to_date)
        if moved > 0:
            await karma_service.record_karma_event(
                db,
                user,
                domain="tasks",
                event_type="rollover",
                delta=2,
                reason=f"Перенесены хвосты на завтра ({moved} шт.)",
                now_utc=now,
            )
        payload["moved"] = moved
        await repo.update_inbox_action(
            db,
            user["id"],
            action_id,
            status="active",
            title=f"Перенесены хвосты на завтра ({moved} шт.)",
            payload_json=json.dumps(payload, ensure_ascii=False),
        )
        await _sync_parent_inbox_status(db, user["id"], inbox_id)
        if moved > 0:
            return True, f"➡️ Перенесла на завтра незавершённых дел: <b>{moved}</b> (+2 кармы)."
        return True, "✅ Незавершённых дел на сегодня не нашлось — переносить было нечего."

    if kind == "shift_bedtime":
        target_hhmm = str(payload.get("target_hhmm") or "").strip()
        if not target_hhmm:
            return False, "Не удалось определить время отбоя."
        local_date = str(payload.get("local_date") or local_date_str(now, user.get("timezone") or "UTC"))
        await repo.set_user_sleep_override(db, user["id"], local_date, target_hhmm)

        refreshed_user_row = await repo.get_user(db, user["id"])
        refreshed_user = dict(refreshed_user_row) if refreshed_user_row else dict(user)
        wellness = await repo.get_wellness(db, user["id"])
        slots = pulse_service.compute_daily_slots(
            refreshed_user, dict(wellness) if wellness else None, local_date
        )
        for s_key in ("winddown", "bedtime"):
            slot_spec = next((s for s in slots if s["slot_key"] == s_key), None)
            existing_chk = await repo.get_pulse_checkin(db, user["id"], local_date, s_key)
            if slot_spec and existing_chk and existing_chk.get("status") in {"pending", "snoozed"}:
                sched_iso = slot_spec["scheduled_at_utc"].isoformat()
                await repo.update_pulse_checkin(
                    db,
                    int(existing_chk["id"]),
                    scheduled_at_utc=sched_iso,
                    next_ping_at_utc=sched_iso,
                )

        await repo.update_inbox_action(
            db,
            user["id"],
            action_id,
            status="active",
            title=f"Отбой сдвинут на {target_hhmm}",
            payload_json=json.dumps(payload, ensure_ascii=False),
        )
        await _sync_parent_inbox_status(db, user["id"], inbox_id)
        return True, f"🌙 Отбой сдвинут на <b>{target_hhmm}</b>, Пульс на вечер обновлён."

    if kind in ea_agent_service.EA_CONFIRM_KINDS:
        return await ea_agent_service.execute_confirmed_ea_action(db, user, action, now_utc=now)

    return False, "Неизвестный тип подтверждения."


async def reject_inbox_action(db, user: dict[str, Any], action_id: int) -> bool:
    """Отменить ожидающее подтверждения действие."""
    action = await repo.get_inbox_action(db, user["id"], action_id)
    if not action or action.get("status") != "awaiting_confirm":
        return False
    payload = _load_payload(action)
    kind = str(payload.get("kind") or action.get("item_kind") or "")
    if kind in ea_agent_service.EA_CONFIRM_KINDS:
        return await ea_agent_service.reject_ea_action(db, user, action)
    await repo.update_inbox_action(db, user["id"], action_id, status="undone")
    await _sync_parent_inbox_status(db, user["id"], int(action["inbox_message_id"]))
    return True


async def undo_inbox_message(db, user: dict[str, Any], inbox_id: int) -> int:
    actions = await repo.list_inbox_actions(db, user["id"], inbox_id, include_undone=False)
    undone_count = 0
    for act in actions:
        await _delete_action_target(db, user["id"], act)
        await repo.update_inbox_action(db, user["id"], act["id"], status="undone")
        undone_count += 1
    await repo.update_inbox_message(db, inbox_id, status="undone")
    return undone_count


async def delete_inbox_action(db, user: dict[str, Any], action_id: int) -> Optional[dict[str, Any]]:
    action = await repo.get_inbox_action(db, user["id"], action_id)
    if not action or action.get("status") == "undone":
        return None
    await _delete_action_target(db, user["id"], action)
    await repo.update_inbox_action(db, user["id"], action_id, status="undone")
    await _sync_parent_inbox_status(db, user["id"], int(action["inbox_message_id"]))
    return action


async def rename_inbox_action(
    db, user: dict[str, Any], action_id: int, new_title: str
) -> Optional[dict[str, Any]]:
    clean_title = (new_title or "").strip()
    if not clean_title:
        return None
    action = await repo.get_inbox_action(db, user["id"], action_id)
    if not action or action.get("status") == "undone":
        return None

    table = action.get("target_table")
    tid = action.get("target_id")
    if tid:
        tid_int = int(tid)
        if table == "day_plan_items":
            await repo.update_day_plan_item_title(db, user["id"], tid_int, clean_title)
        elif table == "shopping_list":
            await repo.update_shopping_item_name(db, user["id"], tid_int, clean_title, scope="household")
        elif table == "custom_reminders":
            await repo.update_custom_reminder_title(db, user["id"], tid_int, clean_title)
        elif table == "journal_entries":
            await repo.update_journal_entry(db, user["id"], tid_int, title=clean_title)
        elif table == "pantry_items":
            await repo.update_pantry_item_name(db, user["id"], tid_int, clean_title)
        elif table == "meal_logs":
            await repo.update_meal_log(db, user["id"], tid_int, title=clean_title)
        elif table == "workout_logs":
            await repo.update_workout_log_title(db, user["id"], tid_int, clean_title)
        elif table == "expenses":
            await repo.update_expense_category(db, user["id"], tid_int, clean_title.lower())

    payload = _load_payload(action)
    if "title" in payload:
        payload["title"] = clean_title
    await repo.update_inbox_action(
        db,
        user["id"],
        action_id,
        title=clean_title,
        payload_json=json.dumps(payload, ensure_ascii=False),
    )
    return await repo.get_inbox_action(db, user["id"], action_id)


async def reclassify_inbox_action(
    db,
    user: dict[str, Any],
    action_id: int,
    new_kind: str,
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> Optional[dict[str, Any]]:
    if is_student_mode(user) and new_kind == "shopping":
        return None
    if new_kind not in {"task", "shopping", "diary", "idea", "done"}:
        return None
    action = await repo.get_inbox_action(db, user["id"], action_id)
    if not action or action.get("status") == "undone":
        return None

    now = now_utc or utc_now()
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    inbox_row = await repo.get_inbox_message(db, user["id"], int(action["inbox_message_id"]))
    source = (inbox_row or {}).get("source") or "text"
    payload = _load_payload(action)

    await _delete_action_target(db, user["id"], action)

    if new_kind == "task":
        new_id = await repo.add_day_plan_item(
            db, user["id"], local_date, action["title"], category="inbox", is_important=False
        )
        new_table = "day_plan_items"
    elif new_kind == "shopping":
        qty = float(payload.get("quantity") or 1.0)
        unit = str(payload.get("unit") or "шт")
        new_id = await repo.create_shopping_item(
            db, user["id"], action["title"], qty=qty, unit=unit, category="food", scope="household"
        )
        new_table = "shopping_list"
    else:
        new_id = await repo.create_journal_entry(
            db,
            user_id=user["id"],
            entry_type=new_kind,
            entry_date=local_date,
            source=source,
            user_text=action["source_quote"],
            title=action["title"],
            model_note=str(payload.get("model_note") or ""),
            tags=payload.get("tags") if isinstance(payload.get("tags"), list) else [],
            inbox_message_id=int(action["inbox_message_id"]),
        )
        new_table = "journal_entries"

    await repo.update_inbox_action(
        db,
        user["id"],
        action_id,
        item_kind=new_kind,
        target_table=new_table,
        target_id=new_id,
        status="active",
    )
    await _sync_parent_inbox_status(db, user["id"], int(action["inbox_message_id"]))
    return await repo.get_inbox_action(db, user["id"], action_id)


async def resolve_clarification_action(
    db,
    user: dict[str, Any],
    action_id: int,
    *,
    resolved_date: Optional[str] = None,
    resolved_time: Optional[str] = None,
    as_task: bool = False,
    drop: bool = False,
    now_utc: Optional[datetime.datetime] = None,
) -> Optional[dict[str, Any]]:
    action = await repo.get_inbox_action(db, user["id"], action_id)
    if not action or action.get("status") != "clarifying":
        return None

    now = now_utc or utc_now()
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    inbox_id = int(action["inbox_message_id"])

    if drop:
        await repo.update_inbox_action(db, user["id"], action_id, status="undone")
        await _sync_parent_inbox_status(db, user["id"], inbox_id)
        return await repo.get_inbox_action(db, user["id"], action_id)

    payload = _load_payload(action)
    title = payload.get("title") or action.get("title") or "Напоминание"

    if as_task:
        target_date = resolved_date or payload.get("resolved_date") or local_date
        item_id = await repo.add_day_plan_item(
            db, user["id"], target_date, title, category="inbox", is_important=False
        )
        await day_agent_service.invalidate_planned_day_blocks(db, user["id"], target_date)
        await repo.update_inbox_action(
            db,
            user["id"],
            action_id,
            item_kind="task",
            target_table="day_plan_items",
            target_id=item_id,
            title=title,
            payload_json=json.dumps({"plan_date": target_date}, ensure_ascii=False),
            status="active",
        )
        await _sync_parent_inbox_status(db, user["id"], inbox_id)
        return await repo.get_inbox_action(db, user["id"], action_id)

    eff_date = resolved_date or payload.get("resolved_date") or local_date
    eff_time = resolved_time
    if not eff_time:
        return None

    if payload.get("is_calendar_event"):
        en_hhmm = _compute_end_hhmm(eff_time, int(payload.get("duration_minutes") or 60))
        loc = str(payload.get("location") or "")
        cal_res = await calendar_service.create_unified_event(
            db,
            user,
            title=title,
            event_date=eff_date,
            start_time=eff_time,
            end_time=en_hhmm,
            location=loc,
            category="inbox",
            push_to_google=True,
            now_utc=now,
        )
        ev_obj = cal_res.get("event") or {}
        ev_id = int(ev_obj["id"]) if ev_obj.get("id") else None
        new_payload = {
            "storage": cal_res.get("storage") or "local",
            "google_synced": bool(cal_res.get("google_synced")),
            "google_event_id": str(cal_res.get("google_event_id") or ""),
            "external_uid": str(ev_obj.get("external_uid") or ""),
            "resolved_date": eff_date,
            "start_time": eff_time,
            "end_time": en_hhmm,
            "location": loc,
            "model_note": payload.get("model_note", ""),
        }
        await repo.update_inbox_action(
            db,
            user["id"],
            action_id,
            item_kind="calendar_event",
            target_table="calendar_event_created",
            target_id=ev_id,
            title=title,
            payload_json=json.dumps(new_payload, ensure_ascii=False),
            status="active",
        )
        await _sync_parent_inbox_status(db, user["id"], inbox_id)
        return await repo.get_inbox_action(db, user["id"], action_id)

    rem_id = await repo.create_custom_reminder(
        db,
        user_id=user["id"],
        title=title,
        reminder_time=eff_time,
        frequency_days=9999,
        target_weekday=None,
    )
    last_sent = compute_one_time_last_sent(eff_date, local_date, 9999)
    if last_sent:
        await repo.set_custom_reminder_sent(db, rem_id, last_sent)

    new_payload = {
        "resolved_date": eff_date,
        "resolved_time": eff_time,
        "model_note": payload.get("model_note", ""),
    }
    await repo.update_inbox_action(
        db,
        user["id"],
        action_id,
        item_kind="reminder",
        target_table="custom_reminders",
        target_id=rem_id,
        title=title,
        payload_json=json.dumps(new_payload, ensure_ascii=False),
        status="active",
    )
    await _sync_parent_inbox_status(db, user["id"], inbox_id)
    return await repo.get_inbox_action(db, user["id"], action_id)


async def retry_inbox_stt(
    db,
    bot,
    user: dict[str, Any],
    inbox_id: int,
    *,
    now_utc: Optional[datetime.datetime] = None,
    stt_fn: Optional[Callable[..., Any]] = None,
    llm_client_instance: Optional[LLMClient] = None,
) -> InboxProcessOutcome:
    row = await repo.get_inbox_message(db, user["id"], inbox_id)
    if not row:
        return InboxProcessOutcome(
            inbox_id=inbox_id,
            status="missing",
            is_duplicate=False,
            source="voice",
            reply_text="Не нашла эту запись.",
        )
    if row.get("raw_text"):
        return await retry_inbox_parse(
            db, user, inbox_id, now_utc=now_utc, llm_client_instance=llm_client_instance
        )
    file_id = row.get("telegram_file_id")
    if not file_id:
        return InboxProcessOutcome(
            inbox_id=inbox_id,
            status="failed_stt",
            is_duplicate=False,
            source="voice",
            stt_error="missing_file_id",
            reply_text="У записи нет аудиофайла — пришли текстом.",
        )

    retry_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔁 Повторить расшифровку", callback_data=f"inbox:retry_stt:{inbox_id}")]
        ]
    )
    voice_stub = SimpleNamespace(
        file_id=file_id,
        file_unique_id=row.get("telegram_file_unique_id"),
        duration=row.get("duration_sec"),
        mime_type="audio/ogg",
    )
    audio_bytes, dl_err = await stt.download_telegram_voice(bot, voice_stub)
    if not audio_bytes:
        return InboxProcessOutcome(
            inbox_id=inbox_id,
            status="failed_stt",
            is_duplicate=False,
            source="voice",
            stt_error=dl_err or "download_failed",
            reply_text="Не смогла скачать аудио. Попробуй ещё раз или напиши текстом.",
            reply_markup=retry_kb,
        )

    prompt_hint = await _build_stt_prompt_hint(
        db,
        int(user["id"]),
        local_date=str(row.get("local_date") or "") or None,
        is_student=is_student_mode(user),
    )
    if stt_fn is not None:
        raw_res = await _invoke_stt_callable(
            stt_fn,
            audio_bytes,
            filename="voice.ogg",
            mime_type="audio/ogg",
            prompt_hint=prompt_hint,
        )
        stt_res = (
            raw_res
            if isinstance(raw_res, stt.STTResult)
            else stt.STTResult(ok=bool(raw_res), text=str(raw_res or "").strip())
        )
    else:
        stt_res = await _invoke_stt_callable(
            stt.transcribe_voice,
            audio_bytes,
            filename="voice.ogg",
            mime_type="audio/ogg",
            prompt_hint=prompt_hint,
        )

    if not stt_res.ok or not stt_res.text.strip():
        await repo.update_inbox_message(
            db, inbox_id, status="failed_stt", stt_error=stt_res.error or "stt_failed"
        )
        return InboxProcessOutcome(
            inbox_id=inbox_id,
            status="failed_stt",
            is_duplicate=False,
            source="voice",
            stt_error=stt_res.error or "stt_failed",
            reply_text="Пока всё ещё не удалось расшифровать аудио. Пришли текстом — я сразу запишу.",
            reply_markup=retry_kb,
        )

    transcript = stt_res.text.strip()
    await repo.update_inbox_message(
        db,
        inbox_id,
        raw_text=transcript,
        stt_provider=stt_res.provider,
        stt_error="",
        status="transcribed",
    )
    updated_row = await repo.get_inbox_message(db, user["id"], inbox_id) or row
    now = now_utc or utc_now()
    return await _analyze_and_persist(
        db, user, updated_row, transcript, now, llm_client_instance=llm_client_instance
    )


async def retry_inbox_parse(
    db,
    user: dict[str, Any],
    inbox_id: int,
    *,
    now_utc: Optional[datetime.datetime] = None,
    llm_client_instance: Optional[LLMClient] = None,
) -> InboxProcessOutcome:
    row = await repo.get_inbox_message(db, user["id"], inbox_id)
    if not row or not row.get("raw_text"):
        return InboxProcessOutcome(
            inbox_id=inbox_id,
            status="missing",
            is_duplicate=False,
            source="text",
            reply_text="Не нашла исходный текст для переразбора.",
        )
    await undo_inbox_message(db, user, inbox_id)
    now = now_utc or utc_now()
    return await _analyze_and_persist(
        db, user, row, str(row["raw_text"]), now, llm_client_instance=llm_client_instance
    )


async def _sync_parent_inbox_status(db, user_id: int, inbox_id: int) -> None:
    actions = await repo.list_inbox_actions(db, user_id, inbox_id, include_undone=False)
    if not actions:
        await repo.update_inbox_message(db, inbox_id, status="undone")
    elif any(a.get("status") == "clarifying" for a in actions):
        await repo.update_inbox_message(db, inbox_id, status="needs_clarification")
    else:
        await repo.update_inbox_message(db, inbox_id, status="processed")
