"""Действия над элементами входящих: подтверждение, отмена, правка, уточнение, повтор."""

from __future__ import annotations

import datetime
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Callable, Optional

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from services.inbox_formatting import _load_payload
from services.inbox_meal_stt import _build_stt_prompt_hint, _invoke_stt_callable
from services.inbox_pantry_helpers import _compute_end_hhmm
from services.inbox_parser import compute_one_time_last_sent
from services.inbox_rollback import _delete_action_target
from utils.profile import is_student_mode
from utils.time import local_date_str

if TYPE_CHECKING:
    from llm_client import LLMClient
    from services.inbox_service import InboxProcessOutcome


def _hub():
    import services.inbox_service as _mod
    return _mod


async def _sync_parent_inbox_status(db, user_id: int, inbox_id: int) -> None:
    h = _hub()
    actions = await h.repo.list_inbox_actions(db, user_id, inbox_id, include_undone=False)
    if not actions:
        await h.repo.update_inbox_message(db, inbox_id, status="undone")
    elif any(a.get("status") == "clarifying" for a in actions):
        await h.repo.update_inbox_message(db, inbox_id, status="needs_clarification")
    else:
        await h.repo.update_inbox_message(db, inbox_id, status="processed")


async def confirm_inbox_action(
    db,
    user: dict[str, Any],
    action_id: int,
    now_utc: Optional[datetime.datetime] = None,
) -> tuple[bool, str]:
    """Подтвердить крупное голосовое/текстовое действие (перенос хвостов или сдвиг отбоя)."""
    h = _hub()
    action = await h.repo.get_inbox_action(db, user["id"], action_id)
    if not action or action.get("status") != "awaiting_confirm":
        return False, "Это действие уже обработано или отменено."

    now = now_utc or h.utc_now()
    payload = _load_payload(action)
    kind = str(payload.get("kind") or action.get("item_kind") or "")
    inbox_id = int(action["inbox_message_id"])

    if kind == "rollover_tasks":
        from_date = str(payload.get("from_date") or local_date_str(now, user.get("timezone") or "UTC"))
        to_date = str(
            payload.get("to_date")
            or (datetime.date.fromisoformat(from_date) + datetime.timedelta(days=1)).isoformat()
        )
        moved = await h.repo.rollover_unfinished_day_plan_items(db, user["id"], from_date, to_date)
        if moved > 0:
            await h.karma_service.record_karma_event(
                db,
                user,
                domain="tasks",
                event_type="rollover",
                delta=2,
                reason=f"Перенесены хвосты на завтра ({moved} шт.)",
                now_utc=now,
            )
        payload["moved"] = moved
        await h.repo.update_inbox_action(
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
        await h.repo.set_user_sleep_override(db, user["id"], local_date, target_hhmm)

        refreshed_user_row = await h.repo.get_user(db, user["id"])
        refreshed_user = dict(refreshed_user_row) if refreshed_user_row else dict(user)
        wellness = await h.repo.get_wellness(db, user["id"])
        slots = h.pulse_service.compute_daily_slots(
            refreshed_user, dict(wellness) if wellness else None, local_date
        )
        for s_key in ("winddown", "bedtime"):
            slot_spec = next((s for s in slots if s["slot_key"] == s_key), None)
            existing_chk = await h.repo.get_pulse_checkin(db, user["id"], local_date, s_key)
            if slot_spec and existing_chk and existing_chk.get("status") in {"pending", "snoozed"}:
                sched_iso = slot_spec["scheduled_at_utc"].isoformat()
                await h.repo.update_pulse_checkin(
                    db,
                    int(existing_chk["id"]),
                    scheduled_at_utc=sched_iso,
                    next_ping_at_utc=sched_iso,
                )

        await h.repo.update_inbox_action(
            db,
            user["id"],
            action_id,
            status="active",
            title=f"Отбой сдвинут на {target_hhmm}",
            payload_json=json.dumps(payload, ensure_ascii=False),
        )
        await _sync_parent_inbox_status(db, user["id"], inbox_id)
        return True, f"🌙 Отбой сдвинут на <b>{target_hhmm}</b>, Пульс на вечер обновлён."

    if kind in h.ea_agent_service.EA_CONFIRM_KINDS:
        return await h.ea_agent_service.execute_confirmed_ea_action(db, user, action, now_utc=now)

    return False, "Неизвестный тип подтверждения."


async def reject_inbox_action(db, user: dict[str, Any], action_id: int) -> bool:
    """Отменить ожидающее подтверждения действие."""
    h = _hub()
    action = await h.repo.get_inbox_action(db, user["id"], action_id)
    if not action or action.get("status") != "awaiting_confirm":
        return False
    payload = _load_payload(action)
    kind = str(payload.get("kind") or action.get("item_kind") or "")
    if kind in h.ea_agent_service.EA_CONFIRM_KINDS:
        return await h.ea_agent_service.reject_ea_action(db, user, action)
    await h.repo.update_inbox_action(db, user["id"], action_id, status="undone")
    await _sync_parent_inbox_status(db, user["id"], int(action["inbox_message_id"]))
    return True


async def undo_inbox_message(db, user: dict[str, Any], inbox_id: int) -> int:
    h = _hub()
    actions = await h.repo.list_inbox_actions(db, user["id"], inbox_id, include_undone=False)
    undone_count = 0
    for act in actions:
        await _delete_action_target(db, user["id"], act)
        await h.repo.update_inbox_action(db, user["id"], act["id"], status="undone")
        undone_count += 1
    await h.repo.update_inbox_message(db, inbox_id, status="undone")
    return undone_count


async def delete_inbox_action(db, user: dict[str, Any], action_id: int) -> Optional[dict[str, Any]]:
    h = _hub()
    action = await h.repo.get_inbox_action(db, user["id"], action_id)
    if not action or action.get("status") == "undone":
        return None
    await _delete_action_target(db, user["id"], action)
    await h.repo.update_inbox_action(db, user["id"], action_id, status="undone")
    await _sync_parent_inbox_status(db, user["id"], int(action["inbox_message_id"]))
    return action


async def rename_inbox_action(
    db, user: dict[str, Any], action_id: int, new_title: str
) -> Optional[dict[str, Any]]:
    h = _hub()
    clean_title = (new_title or "").strip()
    if not clean_title:
        return None
    action = await h.repo.get_inbox_action(db, user["id"], action_id)
    if not action or action.get("status") == "undone":
        return None

    table = action.get("target_table")
    tid = action.get("target_id")
    if tid:
        tid_int = int(tid)
        if table == "day_plan_items":
            await h.repo.update_day_plan_item_title(db, user["id"], tid_int, clean_title)
        elif table == "shopping_list":
            await h.repo.update_shopping_item_name(db, user["id"], tid_int, clean_title, scope="household")
        elif table == "custom_reminders":
            await h.repo.update_custom_reminder_title(db, user["id"], tid_int, clean_title)
        elif table == "journal_entries":
            await h.repo.update_journal_entry(db, user["id"], tid_int, title=clean_title)
        elif table == "pantry_items":
            await h.repo.update_pantry_item_name(db, user["id"], tid_int, clean_title)
        elif table == "meal_logs":
            await h.repo.update_meal_log(db, user["id"], tid_int, title=clean_title)
        elif table == "workout_logs":
            await h.repo.update_workout_log_title(db, user["id"], tid_int, clean_title)
        elif table == "expenses":
            await h.repo.update_expense_category(db, user["id"], tid_int, clean_title.lower())

    payload = _load_payload(action)
    if "title" in payload:
        payload["title"] = clean_title
    await h.repo.update_inbox_action(
        db,
        user["id"],
        action_id,
        title=clean_title,
        payload_json=json.dumps(payload, ensure_ascii=False),
    )
    return await h.repo.get_inbox_action(db, user["id"], action_id)


async def reclassify_inbox_action(
    db,
    user: dict[str, Any],
    action_id: int,
    new_kind: str,
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> Optional[dict[str, Any]]:
    h = _hub()
    if is_student_mode(user) and new_kind == "shopping":
        return None
    if new_kind not in {"task", "shopping", "diary", "idea", "done"}:
        return None
    action = await h.repo.get_inbox_action(db, user["id"], action_id)
    if not action or action.get("status") == "undone":
        return None

    now = now_utc or h.utc_now()
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    inbox_row = await h.repo.get_inbox_message(db, user["id"], int(action["inbox_message_id"]))
    source = (inbox_row or {}).get("source") or "text"
    payload = _load_payload(action)

    await _delete_action_target(db, user["id"], action)

    if new_kind == "task":
        new_id = await h.repo.add_day_plan_item(
            db, user["id"], local_date, action["title"], category="inbox", is_important=False
        )
        new_table = "day_plan_items"
    elif new_kind == "shopping":
        qty = float(payload.get("quantity") or 1.0)
        unit = str(payload.get("unit") or "шт")
        new_id = await h.repo.create_shopping_item(
            db, user["id"], action["title"], qty=qty, unit=unit, category="food", scope="household"
        )
        new_table = "shopping_list"
    else:
        new_id = await h.repo.create_journal_entry(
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

    await h.repo.update_inbox_action(
        db,
        user["id"],
        action_id,
        item_kind=new_kind,
        target_table=new_table,
        target_id=new_id,
        status="active",
    )
    await _sync_parent_inbox_status(db, user["id"], int(action["inbox_message_id"]))
    return await h.repo.get_inbox_action(db, user["id"], action_id)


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
    h = _hub()
    action = await h.repo.get_inbox_action(db, user["id"], action_id)
    if not action or action.get("status") != "clarifying":
        return None

    now = now_utc or h.utc_now()
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    inbox_id = int(action["inbox_message_id"])

    if drop:
        await h.repo.update_inbox_action(db, user["id"], action_id, status="undone")
        await _sync_parent_inbox_status(db, user["id"], inbox_id)
        return await h.repo.get_inbox_action(db, user["id"], action_id)

    payload = _load_payload(action)
    title = payload.get("title") or action.get("title") or "Напоминание"

    if as_task:
        target_date = resolved_date or payload.get("resolved_date") or local_date
        item_id = await h.repo.add_day_plan_item(
            db, user["id"], target_date, title, category="inbox", is_important=False
        )
        await h.day_agent_service.invalidate_planned_day_blocks(db, user["id"], target_date)
        await h.repo.update_inbox_action(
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
        return await h.repo.get_inbox_action(db, user["id"], action_id)

    eff_date = resolved_date or payload.get("resolved_date") or local_date
    eff_time = resolved_time
    if not eff_time:
        return None

    if payload.get("is_calendar_event"):
        en_hhmm = _compute_end_hhmm(eff_time, int(payload.get("duration_minutes") or 60))
        loc = str(payload.get("location") or "")
        cal_res = await h.calendar_service.create_unified_event(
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
        await h.repo.update_inbox_action(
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
        return await h.repo.get_inbox_action(db, user["id"], action_id)

    rem_id = await h.repo.create_custom_reminder(
        db,
        user_id=user["id"],
        title=title,
        reminder_time=eff_time,
        frequency_days=9999,
        target_weekday=None,
    )
    last_sent = compute_one_time_last_sent(eff_date, local_date, 9999)
    if last_sent:
        await h.repo.set_custom_reminder_sent(db, rem_id, last_sent)

    new_payload = {
        "resolved_date": eff_date,
        "resolved_time": eff_time,
        "model_note": payload.get("model_note", ""),
    }
    await h.repo.update_inbox_action(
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
    return await h.repo.get_inbox_action(db, user["id"], action_id)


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
    h = _hub()
    row = await h.repo.get_inbox_message(db, user["id"], inbox_id)
    if not row:
        return h.InboxProcessOutcome(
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
        return h.InboxProcessOutcome(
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
    audio_bytes, dl_err = await h.stt.download_telegram_voice(bot, voice_stub)
    if not audio_bytes:
        return h.InboxProcessOutcome(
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
            if isinstance(raw_res, h.stt.STTResult)
            else h.stt.STTResult(ok=bool(raw_res), text=str(raw_res or "").strip())
        )
    else:
        stt_res = await _invoke_stt_callable(
            h.stt.transcribe_voice,
            audio_bytes,
            filename="voice.ogg",
            mime_type="audio/ogg",
            prompt_hint=prompt_hint,
        )

    if not stt_res.ok or not stt_res.text.strip():
        await h.repo.update_inbox_message(
            db, inbox_id, status="failed_stt", stt_error=stt_res.error or "stt_failed"
        )
        return h.InboxProcessOutcome(
            inbox_id=inbox_id,
            status="failed_stt",
            is_duplicate=False,
            source="voice",
            stt_error=stt_res.error or "stt_failed",
            reply_text="Пока всё ещё не удалось расшифровать аудио. Пришли текстом — я сразу запишу.",
            reply_markup=retry_kb,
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
    now = now_utc or h.utc_now()
    return await h._analyze_and_persist(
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
    h = _hub()
    row = await h.repo.get_inbox_message(db, user["id"], inbox_id)
    if not row or not row.get("raw_text"):
        return h.InboxProcessOutcome(
            inbox_id=inbox_id,
            status="missing",
            is_duplicate=False,
            source="text",
            reply_text="Не нашла исходный текст для переразбора.",
        )
    await undo_inbox_message(db, user, inbox_id)
    now = now_utc or h.utc_now()
    return await h._analyze_and_persist(
        db, user, row, str(row["raw_text"]), now, llm_client_instance=llm_client_instance
    )
