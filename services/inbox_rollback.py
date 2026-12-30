"""Обработчики отката (Undo) действий входящих сообщений."""

from __future__ import annotations

from typing import Any, Callable

from db import repositories as repo
from services import calendar_service, context_builder, day_agent_service, pulse_service
from services.inbox_formatting import _load_payload
from utils.rows import rows_to_dicts
from utils.time import local_date_str, utc_now

async def _rollback_karma_score(db, user_id: int, delta: int) -> None:
    if delta <= 0:
        return
    k_state = await repo.get_or_create_karma_state(db, user_id)
    old_score = int(k_state.get("score") if k_state.get("score") is not None else 70)
    await repo.update_karma_state(db, user_id, score=max(0, old_score - delta))


async def _rollback_shopping_list_removed(db, user_id: int, action: dict[str, Any], payload: dict[str, Any]) -> None:
    if action.get("status") == "skipped":
        return
    removed = payload.get("removed_item")
    if isinstance(removed, dict) and removed.get("item_name"):
        await repo.create_shopping_item(
            db,
            user_id,
            str(removed["item_name"]),
            qty=float(removed.get("quantity") or 1.0),
            unit=str(removed.get("unit") or "шт"),
            category=str(removed.get("category") or "food"),
            scope=str(removed.get("scope") or "household"),
        )


async def _rollback_pantry_removed(db, user_id: int, action: dict[str, Any], payload: dict[str, Any]) -> None:
    if action.get("status") == "skipped":
        return
    removed = payload.get("removed_item")
    if isinstance(removed, dict) and removed.get("name"):
        if payload.get("partial") and action.get("target_id") and removed.get("amount") is not None:
            pantry_rows = rows_to_dicts(await repo.list_pantry_items(db, user_id))
            if any(int(r["id"]) == int(action["target_id"]) for r in pantry_rows):
                await repo.update_pantry_item(
                    db, user_id, int(action["target_id"]), amount=float(removed["amount"])
                )
                return
        await repo.restore_pantry_item(db, user_id, removed)


async def _rollback_day_plan_removed(db, user_id: int, action: dict[str, Any], payload: dict[str, Any]) -> None:
    if action.get("status") == "skipped":
        return
    removed = payload.get("removed_item")
    if isinstance(removed, dict) and removed.get("title"):
        plan_date = str(payload.get("plan_date") or removed.get("plan_date") or "")
        if not plan_date:
            plan_date = local_date_str(utc_now(), "UTC")
        await repo.add_day_plan_item(
            db,
            user_id,
            plan_date,
            str(removed["title"]),
            category=str(removed.get("category") or "inbox"),
            is_important=bool(removed.get("is_important")),
        )


async def _rollback_custom_reminder_removed(db, user_id: int, action: dict[str, Any], payload: dict[str, Any]) -> None:
    if action.get("status") == "skipped":
        return
    removed = payload.get("removed_item")
    if isinstance(removed, dict) and removed.get("title"):
        new_rem_id = await repo.create_custom_reminder(
            db,
            user_id=user_id,
            title=str(removed["title"]),
            reminder_time=str(removed.get("reminder_time") or "12:00"),
            frequency_days=int(removed.get("frequency_days") or 1),
            target_weekday=removed.get("target_weekday"),
        )
        if removed.get("last_sent_date"):
            await repo.set_custom_reminder_sent(db, new_rem_id, str(removed["last_sent_date"]))


async def _rollback_user_wake_updated(db, user_id: int, action: dict[str, Any], payload: dict[str, Any]) -> None:
    if action.get("status") == "skipped":
        return
    prev_wake = str(payload.get("previous_wake") or "").strip()
    if prev_wake:
        await repo.update_user_wake(db, user_id, prev_wake)


async def _rollback_user_day_off(db, user_id: int, action: dict[str, Any], payload: dict[str, Any]) -> None:
    if action.get("status") == "skipped":
        return
    await repo.set_user_day_off(db, user_id, str(payload.get("previous_day_off") or ""))


async def _rollback_user_recipe(db, user_id: int, _action: dict[str, Any], payload: dict[str, Any]) -> None:
    recipe_key = str(payload.get("recipe_key") or "").strip()
    if recipe_key:
        await repo.delete_user_recipe_by_key(db, user_id, recipe_key)


async def _rollback_pantry_added(db, user_id: int, action: dict[str, Any], payload: dict[str, Any]) -> None:
    tid = action.get("target_id")
    if tid:
        if payload.get("merged") and payload.get("prev_amount") is not None:
            await repo.update_pantry_item(
                db,
                user_id,
                int(tid),
                amount=float(payload["prev_amount"]),
                unit=str(payload.get("prev_unit") or "шт"),
            )
        else:
            await repo.delete_pantry_item(db, user_id, int(tid))
    synced_shop = payload.get("synced_shopping_item")
    if isinstance(synced_shop, dict) and synced_shop.get("item_name"):
        await repo.create_shopping_item(
            db,
            user_id,
            str(synced_shop["item_name"]),
            qty=float(synced_shop.get("quantity") or 1.0),
            unit=str(synced_shop.get("unit") or "шт"),
            category=str(synced_shop.get("category") or "food"),
            scope=str(synced_shop.get("scope") or "household"),
        )


async def _rollback_calendar_event(db, user_id: int, action: dict[str, Any], payload: dict[str, Any]) -> None:
    tid = action.get("target_id")
    user_row = await repo.get_user(db, user_id)
    await calendar_service.delete_unified_event(
        db,
        dict(user_row) if user_row else {"id": user_id},
        storage=str(payload.get("storage") or "local"),
        event_id=int(tid) if tid else None,
        google_event_id=str(payload.get("google_event_id") or ""),
        external_uid=str(payload.get("external_uid") or ""),
        event_date=str(payload.get("resolved_date") or ""),
        start_time=str(payload.get("start_time") or ""),
    )


async def _rollback_pantry_expiry(db, user_id: int, action: dict[str, Any], payload: dict[str, Any]) -> None:
    if action.get("status") == "skipped":
        return
    pid = payload.get("pantry_id") or action.get("target_id")
    if not pid:
        return
    prev_exp = payload.get("prev_expires_at")
    if prev_exp:
        await repo.update_pantry_item(db, user_id, int(pid), expires_at=str(prev_exp))
    else:
        await repo.update_pantry_item(db, user_id, int(pid), clear_expires=True)


async def _rollback_wellness_meal_times(db, user_id: int, action: dict[str, Any], payload: dict[str, Any]) -> None:
    if action.get("status") == "skipped":
        return
    prev_mt = str(payload.get("prev_meal_times") or "").strip()
    if prev_mt:
        await repo.upsert_wellness(db, user_id, meal_times=prev_mt)


async def _rollback_user_activity_level(db, user_id: int, action: dict[str, Any], payload: dict[str, Any]) -> None:
    if action.get("status") == "skipped":
        return
    if "prev_activity_level" not in payload:
        return
    prev_act = str(payload.get("prev_activity_level") or "").strip().lower()
    await repo.update_user_body(db, user_id, activity_level=prev_act)
    user_row = await repo.get_user(db, user_id)
    if user_row:
        await context_builder.refresh_user_portrait_if_needed(db, dict(user_row), force=True)


async def _rollback_user_pulse_slot(db, user_id: int, action: dict[str, Any], payload: dict[str, Any]) -> None:
    if action.get("status") == "skipped":
        return
    slot_key = str(payload.get("slot_key") or "").strip().lower()
    if not slot_key:
        return
    user_row = await repo.get_user(db, user_id)
    if user_row:
        await pulse_service.set_pulse_slot_enabled(db, dict(user_row), slot_key, True)


async def _rollback_journal_entry(db, user_id: int, tid_int: int, payload: dict[str, Any]) -> None:
    await repo.delete_journal_entry(db, user_id, tid_int, hard=False)
    completed_task_id = payload.get("completed_task_id")
    if completed_task_id:
        await repo.mark_day_plan_item_done(db, int(completed_task_id), done=False, user_id=int(user_id))
        await _rollback_karma_score(db, user_id, int(payload.get("karma_delta") or 2))


async def _rollback_pulse_checkin(db, user_id: int, tid_int: int, payload: dict[str, Any]) -> None:
    if not payload.get("already_resolved"):
        await repo.update_pulse_checkin(db, tid_int, status="pending", resolved_at_utc=None)
        await _rollback_karma_score(db, user_id, int(payload.get("delta") or 0))


async def _rollback_workout_log(db, user_id: int, tid_int: int, payload: dict[str, Any]) -> None:
    deleted_w = await repo.delete_workout_log(db, user_id, tid_int)
    if deleted_w:
        await _rollback_karma_score(db, user_id, int(payload.get("karma_delta") or 0))
        p_delta = int(payload.get("points_delta") or 0)
        if p_delta > 0:
            await repo.add_points(
                db,
                user_id,
                -p_delta,
                local_date=str(payload.get("local_date") or "") or None,
            )


_ROLLBACK_NO_ID_HANDLERS: dict[str, Callable[..., Any]] = {
    "shopping_list_removed": _rollback_shopping_list_removed,
    "pantry_removed": _rollback_pantry_removed,
    "pantry_expiry_updated": _rollback_pantry_expiry,
    "wellness_meal_times": _rollback_wellness_meal_times,
    "user_activity_level": _rollback_user_activity_level,
    "user_pulse_slot": _rollback_user_pulse_slot,
    "day_plan_removed": _rollback_day_plan_removed,
    "custom_reminder_removed": _rollback_custom_reminder_removed,
    "user_wake_updated": _rollback_user_wake_updated,
    "user_day_off": _rollback_user_day_off,
    "user_recipes": _rollback_user_recipe,
    "pantry_items": _rollback_pantry_added,
    "calendar_event_created": _rollback_calendar_event,
}

async def _rollback_day_plan_added(db, user_id: int, tid_int: int, payload: dict[str, Any]) -> None:
    await repo.delete_day_plan_item(db, user_id, tid_int)
    p_date = str(payload.get("plan_date") or "").strip()
    if p_date:
        await day_agent_service.sync_removed_day_plan_item(db, user_id, tid_int, p_date)


_ROLLBACK_BY_ID_HANDLERS: dict[str, Callable[..., Any]] = {
    "day_plan_items": _rollback_day_plan_added,
    "shopping_list": lambda db, uid, tid, _p: repo.delete_shopping_item(db, uid, tid, scope="household"),
    "custom_reminders": lambda db, uid, tid, _p: repo.delete_custom_reminder(db, uid, tid),
    "journal_entries": _rollback_journal_entry,
    "pulse_checkins": _rollback_pulse_checkin,
    "expenses": lambda db, uid, tid, _p: repo.delete_expense(db, uid, tid),
    "meal_logs": lambda db, uid, tid, _p: repo.delete_meal_log(db, uid, tid),
    "weights": lambda db, uid, tid, _p: repo.delete_weight_entry(db, uid, tid),
    "workout_logs": _rollback_workout_log,
    "pending_meal_clarifications": lambda db, _uid, tid, _p: repo.resolve_pending_meal(db, tid, status="cancelled"),
}


async def _delete_action_target(db, user_id: int, action: dict[str, Any]) -> None:
    table = str(action.get("target_table") or "")
    payload = _load_payload(action)
    no_id_handler = _ROLLBACK_NO_ID_HANDLERS.get(table)
    if no_id_handler is not None:
        await no_id_handler(db, user_id, action, payload)
        return
    tid = action.get("target_id")
    if not tid:
        return
    id_handler = _ROLLBACK_BY_ID_HANDLERS.get(table)
    if id_handler is not None:
        await id_handler(db, user_id, int(tid), payload)
