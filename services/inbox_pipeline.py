"""Основной пайплайн обработки текстовых и голосовых входящих сообщений."""

from __future__ import annotations

import datetime
import re
from typing import TYPE_CHECKING, Any, Callable, Optional

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from services.inbox_dialog import _load_recent_context, _persist_dialog_turns
from services.inbox_formatting import (
    _esc,
    _format_action_line,
    _voice_prefix_line,
    build_inbox_keyboard,
    render_inbox_summary,
)
from services.inbox_meal_stt import (
    _WHITESPACE_COLLAPSE_RE,
    _build_stt_prompt_hint,
    _get_user_food_vocab,
    _invoke_stt_callable,
    commit_pending_meal,
)
from services.inbox_pantry_helpers import (
    _SLOT_META_ONLY_RE,
    _extract_habitual_disabled_meal_slots,
    _strip_slot_pref_clauses,
)
from services.inbox_parser import (
    InboxParseResult,
    ParsedInboxItem,
    is_explicit_recipe_capture,
    normalize_text_with_vocab,
)
from utils.logger import log_error
from utils.profile import is_student_mode
from utils.rows import rows_to_dicts
from utils.sender import clamp_telegram_text
from utils.time import local_date_str

if TYPE_CHECKING:
    from llm_client import LLMClient
    from services.inbox_service import InboxProcessOutcome

_PUNCT_ONLY_STRIP_RE = re.compile(r"[^\w\s]+")
_WRAPUP_MARKER_RE = re.compile(r"(?iu)(?:\bитог\w*|\bдень\s+был|\bподвест\w*\s+итог)")
_TOMORROW_PRIO_MARKER_RE = re.compile(r"(?iu)(?:\bна\s+завтра\b|\bприоритет\w*|\bглавн\w*\s+дел)")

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


def _hub():
    import services.inbox_service as _mod
    return _mod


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
    h = _hub()
    uid = int(user["id"])
    inbox_id = int(inbox_row["id"])
    norm_txt = _norm_reply_phrase(raw_text)
    pending = await h.repo.get_active_pending_meal(db, uid, now_utc=now_utc)
    if pending is None:
        check_pending = await h.repo.get_latest_meal_check(db, uid, now_utc=now_utc)
        if check_pending is not None and norm_txt in (
            _MEAL_AFFIRMATIVE_PHRASES
            | _MEAL_CHECK_COMMIT_PHRASES
            | _MEAL_CHECK_HALF_PHRASES
            | _MEAL_CHECK_CANCEL_PHRASES
        ):
            if norm_txt in _MEAL_CHECK_CANCEL_PHRASES or h.fitness_nutrition.is_meal_cancel_reply(raw_text):
                await h.repo.resolve_pending_meal(db, int(check_pending["id"]), status="cancelled")
                await h.repo.update_inbox_message(db, inbox_id, status="processed")
                updated_row = await h.repo.get_inbox_message(db, uid, inbox_id) or inbox_row
                body = f"Окей, «{_esc(check_pending.get('title') or 'блюдо')}» не записываю 👍"
                await _persist_dialog_turns(
                    db, uid, [("user", raw_text, None), ("assistant", body, {"query_type": "none"})], now_utc=now_utc
                )
                return (
                    h.InboxProcessOutcome(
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
            await h.repo.update_inbox_message(db, inbox_id, status="processed")
            updated_row = await h.repo.get_inbox_message(db, uid, inbox_id) or inbox_row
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
                h.InboxProcessOutcome(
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

    if h.fitness_nutrition.is_meal_cancel_reply(raw_text):
        await h.repo.resolve_pending_meal(db, int(pending["id"]), status="cancelled")
        await h.repo.update_inbox_message(db, inbox_id, status="processed")
        updated_row = await h.repo.get_inbox_message(db, uid, inbox_id) or inbox_row
        v_line = _voice_prefix_line(updated_row)
        body = "👌 Ок, не записываю этот приём."
        await _persist_dialog_turns(
            db, uid, [("user", raw_text, None), ("assistant", body, {"query_type": "none"})], now_utc=now_utc
        )
        return (
            h.InboxProcessOutcome(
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
    if is_habitual or is_affirm or h.fitness_nutrition.is_lazy_accept_reply(raw_text):
        committed = await commit_pending_meal(
            db, user, pending, mult=1.0, status="committed", now_utc=now_utc
        )
        await h.repo.update_inbox_message(db, inbox_id, status="processed")
        updated_row = await h.repo.get_inbox_message(db, uid, inbox_id) or inbox_row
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
            h.InboxProcessOutcome(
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

    if h.fitness_nutrition.looks_like_meal_clarification(raw_text):
        vocab = await _get_user_food_vocab(db, uid, is_student=False)
        norm_reply_txt, _ = normalize_text_with_vocab(raw_text, vocab) if vocab else (raw_text, [])
        combined = f"{pending['raw_text']} ({norm_reply_txt})"
        refined = await h.fitness_nutrition.parse_meal_input(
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
        await h.repo.update_inbox_message(db, inbox_id, status="processed")
        updated_row = await h.repo.get_inbox_message(db, uid, inbox_id) or inbox_row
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
            h.InboxProcessOutcome(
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
    h = _hub()
    uid = int(user["id"])
    inbox_id = int(inbox_row["id"])
    await h.repo.update_inbox_message(
        db,
        inbox_id,
        status="answered",
        llm_provider=parsed.llm_provider,
        llm_model=parsed.llm_model,
        llm_raw_json=parsed.llm_raw_json,
        llm_error=parsed.llm_error or "",
    )
    updated_row = await h.repo.get_inbox_message(db, user["id"], inbox_id) or inbox_row
    body_text, reply_markup, query_meta = await h._build_query_response(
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
    return h.InboxProcessOutcome(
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
    h = _hub()
    uid = int(user["id"])
    inbox_id = int(inbox_row["id"])
    await h.repo.update_inbox_message(
        db,
        inbox_id,
        status="replied",
        llm_provider=parsed.llm_provider,
        llm_model=parsed.llm_model,
        llm_raw_json=parsed.llm_raw_json,
        llm_error=parsed.llm_error or "",
    )
    updated_row = await h.repo.get_inbox_message(db, user["id"], inbox_id) or inbox_row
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
    return h.InboxProcessOutcome(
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
    h = _hub()
    support_reply = parsed.reply_text
    if _WRAPUP_MARKER_RE.search(raw_text or "") and _TOMORROW_PRIO_MARKER_RE.search(raw_text or ""):
        d_today = local_date_str(now_utc, tz)
        d_tomorrow = (datetime.date.fromisoformat(d_today) + datetime.timedelta(days=1)).isoformat()
        tom_tasks = [t for t in rows_to_dicts(await h.repo.list_day_plan_items(db, uid, d_tomorrow)) if not t.get("done")]
        if len(tom_tasks) < 3:
            today_open = [t for t in rows_to_dicts(await h.repo.list_day_plan_items(db, uid, d_today)) if not t.get("done")]
            seen_t = {str(t.get("title") or "").strip().casefold() for t in tom_tasks}
            for t in today_open:
                nm = str(t.get("title") or "").strip().casefold()
                if nm and nm not in seen_t:
                    tom_tasks.append(t)
                    seen_t.add(nm)
        tom_evs = await h.calendar_service.get_unified_events_range(db, uid, d_tomorrow, d_tomorrow)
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
        card = h.advice_service.pick_situational_advice(snapshot, raw_text)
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

    h = _hub()
    disabled_names: list[str] = []
    applied_items: list[ParsedInboxItem] = []
    first_slot = slots[0]
    for slot_key in slots:
        res = await h.pulse_service.set_pulse_slot_enabled(db, user, slot_key, False, now_utc=now_utc)
        if res.get("ok"):
            s_title = str(res.get("title") or h.pulse_service.SLOT_TITLES.get(slot_key, slot_key))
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

    refreshed_user = await h.repo.get_user(db, int(user["id"]))
    if refreshed_user:
        user.update(dict(refreshed_user))

    remaining_text = _strip_slot_pref_clauses(raw_text)
    names_txt = ", ".join(f"«{_esc(n)}»" for n in disabled_names)
    is_pure_pref = not remaining_text or bool(_SLOT_META_ONLY_RE.fullmatch(remaining_text))
    if not is_pure_pref and remaining_text:
        return None, applied_items, remaining_text

    inbox_id = int(inbox_row["id"])
    uid = int(user["id"])
    await h.repo.update_inbox_message(db, inbox_id, status="processed")
    updated_row = await h.repo.get_inbox_message(db, uid, inbox_id) or inbox_row
    v_line = _voice_prefix_line(updated_row)
    body = (
        f"👌 Поняла! Отключила слот {names_txt} в Пульсе и плане дня — "
        "больше не буду присылать чек-ины и списывать карму за него."
    )
    first_lbl = h.pulse_service.SLOT_TITLES.get(first_slot, first_slot)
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
        h.InboxProcessOutcome(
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
    h = _hub()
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
    ea_client = llm_client_instance or h.default_llm_client
    if (
        not is_explicit_recipe_capture(effective_text)
        and not applied_slot_items
        and ea_client.is_configured()
        and hasattr(ea_client, "complete_with_tools")
        and h.ea_agent_service.should_use_ea_agent(effective_text)
    ):
        ea_reply, ea_actions, ea_err = await h.ea_agent_service.run_ea_agent(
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
            await h.repo.update_inbox_message(
                db,
                inbox_id,
                status=ea_status,
                llm_provider="ea_agent",
                llm_model="",
                llm_raw_json="",
                llm_error="",
            )
            updated_row = await h.repo.get_inbox_message(db, user["id"], inbox_id) or inbox_row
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
            return h.InboxProcessOutcome(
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

    snapshot = await h.context_builder.build_user_day_snapshot(db, user, now_utc=now_utc)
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
        ctx_for_llm = h.context_builder.format_context_for_llm(snapshot)
        food_vocab = await _get_user_food_vocab(db, uid, is_student=is_student_mode(user))
        already_applied = [
            f"pulse_slot:{it.category}=off"
            for it in applied_slot_items
            if it.category
        ]
        parsed = await h.analyze_inbox_text(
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

    actions, clarifications = await h._persist_parsed_items(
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
    await h.repo.update_inbox_message(
        db,
        inbox_id,
        status=new_status,
        llm_provider=parsed.llm_provider,
        llm_model=parsed.llm_model,
        llm_raw_json=parsed.llm_raw_json,
        llm_error=parsed.llm_error or "",
    )
    updated_row = await h.repo.get_inbox_message(db, user["id"], inbox_id) or inbox_row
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
    return h.InboxProcessOutcome(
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
    h = _hub()
    uid = int(user["id"])
    inbox_id = int(inbox_row["id"])
    try:
        return await h._analyze_and_persist_inner(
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
            await h.repo.mark_inbox_message_failed(db, inbox_id, err_msg, user_id=uid)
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
        return h.InboxProcessOutcome(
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
    h = _hub()
    now = now_utc or h.utc_now()
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    clean_text = (text or "").strip()

    row, created = await h.repo.create_inbox_message_if_new(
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
        return h.InboxProcessOutcome(
            inbox_id=int(row.get("id") or 0),
            status=str(row.get("status") or "processed"),
            is_duplicate=True,
            source="text",
            raw_text=str(row.get("raw_text") or clean_text),
            reply_text="Это сообщение я уже сохранила, дубликаты не создавала.",
        )

    return await h._analyze_and_persist(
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
    h = _hub()
    now = now_utc or h.utc_now()
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    file_id = getattr(voice, "file_id", None)
    file_unique_id = getattr(voice, "file_unique_id", None)
    duration = getattr(voice, "duration", None)

    row, created = await h.repo.create_inbox_message_if_new(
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
        return h.InboxProcessOutcome(
            inbox_id=int(row.get("id") or 0),
            status=str(row.get("status") or "processed"),
            is_duplicate=True,
            source="voice",
            raw_text=str(row.get("raw_text") or ""),
            reply_text="Это голосовое я уже сохранила, дубликаты не создавала.",
        )

    inbox_id = int(row["id"])
    max_sec = h.stt.max_voice_duration_sec()
    if duration is not None and int(duration) > max_sec:
        await h.repo.update_inbox_message(
            db, inbox_id, status="failed_stt", stt_error="too_long"
        )
        return h.InboxProcessOutcome(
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

    if stt_fn is None and not h.stt.stt_enabled():
        await h.repo.update_inbox_message(
            db, inbox_id, status="failed_stt", stt_error="stt_not_configured"
        )
        return h.InboxProcessOutcome(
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

    audio_bytes, dl_err = await h.stt.download_telegram_voice(bot, voice)
    if not audio_bytes:
        await h.repo.update_inbox_message(
            db, inbox_id, status="failed_stt", stt_error=dl_err or "download_failed"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🔁 Повторить расшифровку", callback_data=f"inbox:retry_stt:{inbox_id}")]
            ]
        )
        return h.InboxProcessOutcome(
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
        if isinstance(raw_res, h.stt.STTResult):
            stt_res = raw_res
        elif isinstance(raw_res, str) and raw_res.strip():
            stt_res = h.stt.STTResult(ok=True, text=raw_res.strip(), provider="custom")
        else:
            stt_res = h.stt.STTResult(ok=False, error="empty_transcript")
    else:
        stt_res = await _invoke_stt_callable(
            h.stt.transcribe_voice,
            audio_bytes,
            filename=filename,
            mime_type=mime_type,
            prompt_hint=prompt_hint,
        )

    if not stt_res.ok or not stt_res.text.strip():
        await h.repo.update_inbox_message(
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
        return h.InboxProcessOutcome(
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
    await h.repo.update_inbox_message(
        db,
        inbox_id,
        raw_text=transcript,
        stt_provider=stt_res.provider,
        stt_error="",
        status="transcribed",
    )
    updated_row = await h.repo.get_inbox_message(db, user["id"], inbox_id) or row
    return await h._analyze_and_persist(
        db,
        user,
        updated_row,
        transcript,
        now,
        llm_client_instance=llm_client_instance,
        reply_context=reply_context,
    )
