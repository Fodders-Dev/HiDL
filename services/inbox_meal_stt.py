"""Словарь еды для STT/нормализации, батчевый контекст и сохранение meal_logs."""

from __future__ import annotations

import asyncio
import datetime
import inspect
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Optional

from services.inbox_pantry_helpers import _build_meal_raw_for_parse, _text_mentions_vocab
from services.inbox_parser import ParsedInboxItem, normalize_text_with_vocab
from utils.logger import log_debug
from utils.profile import is_student_mode
from utils.rows import rows_to_dicts
from utils.time import local_date_str

if TYPE_CHECKING:
    from llm_client import LLMClient

_WHITESPACE_COLLAPSE_RE = re.compile(r"\s+")


def _hub():
    import services.inbox_service as _mod
    return _mod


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
    h = _hub()
    now = now_utc or h.utc_now()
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

    meal_id = await h.repo.add_meal_log(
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
    await h.repo.resolve_pending_meal(db, int(pending["id"]), status=status, resolved_meal_id=meal_id)

    # Закрываем возможный clarifying-action от исходного сообщения
    if pending.get("inbox_message_id"):
        old_acts = await h.repo.list_inbox_actions(
            db, uid, int(pending["inbox_message_id"]), include_undone=False
        )
        for act in old_acts:
            if act.get("item_kind") == "pending_meal" and act.get("status") == "clarifying":
                await h.repo.update_inbox_action(
                    db,
                    uid,
                    int(act["id"]),
                    item_kind="meal_log",
                    target_table="meal_logs",
                    target_id=meal_id,
                    title=title,
                    status="active",
                )
        await h._sync_parent_inbox_status(db, uid, int(pending["inbox_message_id"]))

    advice = await h.fitness_nutrition.get_daily_nutrition_advice(db, user, now_utc=now)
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
    h = _hub()
    terms: list[str] = []
    seen: set[str] = set()
    try:
        pantry_rows = rows_to_dicts(await h.repo.list_pantry_items(db, int(user_id)))
        for row in pantry_rows[:30]:
            nm = str(row.get("name") or "").strip()
            k = nm.casefold().replace("ё", "е")
            if nm and k not in seen:
                seen.add(k)
                terms.append(nm)
    except Exception as exc:
        log_debug(f"[inbox_meal_stt] pantry vocab skipped uid={user_id}: {exc.__class__.__name__}")
    try:
        recipes = await h.repo.list_user_recipes(db, int(user_id), limit=20)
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
    except Exception as exc:
        log_debug(f"[inbox_meal_stt] recipe vocab skipped uid={user_id}: {exc.__class__.__name__}")
    return terms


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
    h = _hub()
    uid = int(user_id)
    eff_date = local_date
    eff_student = is_student
    if eff_date is None or eff_student is None:
        try:
            u_row = await h.repo.get_user(db, uid)
            u_dict = dict(u_row) if u_row else {}
            if eff_student is None:
                eff_student = is_student_mode(u_dict)
            if eff_date is None:
                tz = str(u_dict.get("timezone") or "UTC")
                eff_date = local_date_str(h.utc_now(), tz)
        except Exception as exc:
            log_debug(f"[inbox_meal_stt] user lookup fallback uid={uid}: {exc.__class__.__name__}")
            eff_date = eff_date or local_date_str(h.utc_now(), "UTC")
            eff_student = bool(eff_student)

    candidates: list[str] = []
    if not eff_student:
        try:
            pantry_rows = rows_to_dicts(await h.repo.list_pantry_items(db, uid))
            candidates.extend(str(p.get("name") or "").strip() for p in pantry_rows[:14])
        except Exception as exc:
            log_debug(f"[inbox_meal_stt] pantry hint skipped uid={uid}: {exc.__class__.__name__}")
        try:
            recipes = await h.repo.list_user_recipes(db, uid, limit=12)
            candidates.extend(str(r.get("title") or "").strip() for r in recipes[:10])
        except Exception as exc:
            log_debug(f"[inbox_meal_stt] recipe hint skipped uid={uid}: {exc.__class__.__name__}")
    try:
        plan_rows = rows_to_dicts(await h.repo.list_day_plan_items(db, uid, str(eff_date)))
        candidates.extend(str(p.get("title") or "").strip() for p in plan_rows if not p.get("done"))
    except Exception as exc:
        log_debug(f"[inbox_meal_stt] day plan hint skipped uid={uid}: {exc.__class__.__name__}")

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
    sig = None
    try:
        sig = inspect.signature(fn)
        accepts_hint = "prompt_hint" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
    except (TypeError, ValueError):
        accepts_hint = bool(prompt_hint)
    if accepts_hint and (prompt_hint or (sig is not None and "prompt_hint" in sig.parameters)):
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
    h = _hub()
    uid = int(user["id"])
    inbox_id = int(inbox_row["id"])
    source = str(inbox_row.get("source") or "text")
    chat_id = int(inbox_row.get("chat_id") or 0)
    raw_for_parse, _sq, th = _build_meal_raw_for_parse(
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
        parsed_meal = await h.fitness_nutrition.parse_meal_input(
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
            "meal_slot": h.fitness_nutrition.infer_meal_slot(raw_for_parse, category_hint=meal_slot_hint),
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
        meal_slot = h.fitness_nutrition.infer_meal_slot(raw_for_parse, category_hint=meal_slot_hint, default="snack")
    if allow_clarification and parsed_meal.get("needs_clarification") and parsed_meal.get("clarification_question"):
        pending_id = await h.repo.create_pending_meal_clarification(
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
        return await h.repo.create_inbox_action(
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
    meal_id = await h.repo.add_meal_log(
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
    await h.pulse_service.close_open_food_pulse_slot(db, user, meal_slot, now_utc=now_utc)
    advice = await h.fitness_nutrition.get_daily_nutrition_advice(db, user, now_utc=now_utc)
    rem_line = ""
    if not advice["targets"].get("mindful_mode"):
        rem = advice["remaining"]
        rem_line = f"Остаток: {rem['kcal']} ккал · Б +{rem['protein_g']} г"
    pantry_matches = []
    if str(user.get("profile_mode") or "adult") != "student":
        pantry_rows = rows_to_dicts(await h.repo.list_pantry_items(db, uid))
        pantry_matches = h.kitchen_ai.find_pantry_matches_for_meal_text(
            pantry_rows, f"{raw_for_parse} {meal_title}", limit=3
        )
    return await h.repo.create_inbox_action(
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

    h = _hub()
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
        return await h.fitness_nutrition.parse_meal_input(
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
