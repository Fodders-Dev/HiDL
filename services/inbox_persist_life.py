"""Сохранение элементов холодильника, рецептов, питания, тела, тренировок, пульса и профиля."""

from __future__ import annotations

import difflib
import re
from typing import TYPE_CHECKING, Any, Optional

from services.inbox_meal_stt import _persist_meal_item
from services.inbox_pantry_helpers import (
    _TOKEN_WORD_RE,
    _merge_meal_times_slot,
    _resolve_pantry_qty_unit,
)
from services.inbox_parser import ParsedInboxItem
from utils.rows import rows_to_dicts
from utils.time import format_date_display, format_time_local

if TYPE_CHECKING:
    from services.inbox_meal_stt import _PersistBatchContext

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


def _hub():
    import services.inbox_service as _mod
    return _mod


async def _persist_pantry_add_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    h = _hub()
    qty, unit = _resolve_pantry_qty_unit(
        float(item.quantity or 1.0),
        str(item.unit or "шт"),
        item.source_quote or "",
    )
    cat = (item.category or "").strip()
    if not cat or cat.lower() in {"продукты", "прочее", "misc", "food"}:
        cat = h.kitchen_ai.guess_pantry_category(item.title)
    up_res = await h.repo.upsert_pantry_item_with_meta(
        ctx.db,
        ctx.user["id"],
        item.title,
        amount=qty,
        unit=unit,
        expires_at=None,
        category=cat,
    )
    pantry_id = int(up_res["id"])
    synced_shop = await h.repo.find_and_delete_shopping_item_by_name(
        ctx.db, ctx.user["id"], item.title, scope="household"
    )
    return await h.repo.create_inbox_action(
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
    h = _hub()
    matched_p = await h.repo.find_pantry_item_by_name(
        ctx.db, ctx.user["id"], item.title or item.source_quote
    )
    if matched_p:
        req_qty, req_unit = h.kitchen_ai.parse_requested_deduct_qty(
            item.source_quote or item.title or ""
        )
        deduct_amt = h.kitchen_ai.compute_pantry_deduct_amount(
            matched_p, req_qty, req_unit, default_single=False
        )
        dres = await h.kitchen_ai.deduct_pantry_entry(
            ctx.db, ctx.user["id"], int(matched_p["id"]), deduct_amt
        )
        removed_p = dres.get("prev_item") or matched_p
        removed_name = str(removed_p.get("name") or item.title)
        return await h.repo.create_inbox_action(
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
    return await h.repo.create_inbox_action(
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
    h = _hub()
    raw_for_recipe = (item.source_quote or ctx.inbox_row.get("raw_text") or item.title or "").strip()
    wellness_row = await h.repo.get_wellness(ctx.db, int(ctx.user["id"]))
    raw_prof = str((dict(wellness_row) if wellness_row else {}).get("meal_profile") or "omnivore").strip().lower()
    meal_profile = raw_prof if raw_prof in {"omnivore", "vegetarian", "vegan"} else "omnivore"
    offline_raw = h.kitchen_ai._parse_recipe_text_offline(raw_for_recipe)  # noqa: SLF001
    parsed_rec: Optional[dict[str, Any]] = None
    if (
        offline_raw
        and len(offline_raw.get("ingredients") or []) >= 2
        and len(offline_raw.get("steps") or []) >= 1
    ):
        parsed_rec = h.kitchen_ai._normalize_ai_recipe(  # noqa: SLF001
            offline_raw,
            profile=meal_profile,
            eff_slot="lunch",
            source="chat_capture",
        )
    if parsed_rec is None:
        imp = await h.kitchen_ai.parse_recipe_from_input(
            raw_text=raw_for_recipe,
            profile=meal_profile,
            llm_client_instance=ctx.llm_client_instance,
        )
        if imp.get("ok") and isinstance(imp.get("recipe"), dict):
            parsed_rec = imp["recipe"]

    if parsed_rec:
        saved = await h.repo.upsert_user_recipe(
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
        return await h.repo.create_inbox_action(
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

    entry_id = await h.repo.create_journal_entry(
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
    return await h.repo.create_inbox_action(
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
    h = _hub()
    scale_res = await h.fitness_nutrition.parse_smart_scale_input(
        raw_text=item.source_quote or item.title,
        llm_client_instance=ctx.llm_client_instance,
    )
    if scale_res.get("ok"):
        wid = await h.repo.add_weight(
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
        trend = await h.repo.body_metrics_trend(ctx.db, int(ctx.user["id"]), days=30)
        t_fb = h.fitness_nutrition.format_body_trend_feedback(
            trend, str(ctx.user.get("weight_goal") or "loss")
        )
        return await h.repo.create_inbox_action(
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

    entry_id = await h.repo.create_journal_entry(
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
    return await h.repo.create_inbox_action(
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
    h = _hub()
    raw_w = (item.source_quote or item.title).lower()
    m_dur = _WORKOUT_DUR_MIN_RE.search(raw_w)
    m_hr = _WORKOUT_DUR_HR_RE.search(raw_w)
    if m_dur:
        dur_min = max(2, min(180, int(m_dur.group(1))))
    elif m_hr:
        dur_min = max(5, min(180, int(round(float(m_hr.group(1).replace(",", ".")) * 60))))
    else:
        dur_min = 15
    w_res = await h.fitness_nutrition.complete_workout(
        ctx.db,
        ctx.user,
        {
            "title": item.title or "Тренировка",
            "duration_min": dur_min,
            "focus_area": "full_body",
            "equipment_used": ", ".join(h.repo.get_user_equipment(ctx.user)) or "свой вес",
            "intensity": "moderate" if dur_min >= 12 else "easy",
            "kcal_burned": max(20, int(round(dur_min * 6.0))),
        },
        is_lazy_start=(dur_min <= 6),
        now_utc=ctx.now,
    )
    return await h.repo.create_inbox_action(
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
    h = _hub()
    slot = (item.category or "lunch").strip().lower()
    local_hhmm = format_time_local(ctx.now, ctx.tz_user)
    if slot == "bedtime":
        p_res = await h.pulse_service.confirm_bedtime(ctx.db, ctx.user, now_utc=ctx.now)
        cid = int((p_res.get("checkin") or {}).get("id") or 0) or None
        karma = p_res.get("karma") or {}
    elif slot in {"water", "teeth"}:
        slot_host = "winddown" if slot == "teeth" and ctx.now.hour >= 15 else "wake"
        dom_host = "tasks" if slot_host == "winddown" else "sleep"
        chk = await h.repo.get_pulse_checkin(ctx.db, ctx.user["id"], ctx.local_date, slot_host)
        if chk is None:
            chk = await h.repo.upsert_pulse_checkin(
                ctx.db,
                ctx.user["id"],
                ctx.local_date,
                slot_host,
                dom_host,
                ctx.now.isoformat(),
                ctx.now.isoformat(),
            )
        cid = int(chk["id"])
        p_res = await h.pulse_service.record_hygiene_tick(ctx.db, ctx.user, cid, slot, now_utc=ctx.now)
        karma = {"delta": p_res.get("delta", 0), "score_after": p_res.get("score_after")}
    else:
        slot_key = slot if slot in {"wake", "breakfast", "lunch", "dinner"} else "lunch"
        dom = "sleep" if slot_key == "wake" else "food"
        chk = await h.repo.get_pulse_checkin(ctx.db, ctx.user["id"], ctx.local_date, slot_key)
        if chk is None:
            chk = await h.repo.upsert_pulse_checkin(
                ctx.db,
                ctx.user["id"],
                ctx.local_date,
                slot_key,
                dom,
                ctx.now.isoformat(),
                ctx.now.isoformat(),
            )
        cid = int(chk["id"])
        p_res = await h.pulse_service.complete_checkin(ctx.db, ctx.user, cid, now_utc=ctx.now)
        karma = p_res.get("karma") or {}
    already_resolved = bool(p_res.get("already_resolved") or p_res.get("already_marked"))
    grace_refunded = bool(p_res.get("grace_refunded"))
    prev_status = str(p_res.get("status") or ("done" if p_res.get("already_marked") else ""))
    late_wake_recorded = bool(p_res.get("late_wake_recorded"))
    return await h.repo.create_inbox_action(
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


async def _find_pantry_item_fuzzy(
    db, user_id: int, query: str
) -> Optional[dict[str, Any]]:
    h = _hub()
    matched = await h.repo.find_pantry_item_by_name(db, user_id, query)
    if matched is not None:
        return matched
    raw = str(query or "").strip().casefold().replace("ё", "е")
    if not raw:
        return None
    stripped = _PANTRY_EXPIRY_NUM_UNIT_PREFIX_RE.sub("", raw).strip()
    rows = rows_to_dicts(await h.repo.list_pantry_items(db, user_id))
    if not rows:
        return None
    q_tokens = _TOKEN_WORD_RE.findall(stripped or raw)
    q_stems = [h.repo._ru_stem(t) or t for t in q_tokens if len(t) >= 2]  # noqa: SLF001
    best_row: Optional[dict[str, Any]] = None
    best_score = 0.0
    for row in rows:
        name_norm = str(row.get("name") or "").strip().casefold().replace("ё", "е")
        n_tokens = _TOKEN_WORD_RE.findall(name_norm)
        n_stems = [h.repo._ru_stem(t) or t for t in n_tokens if len(t) >= 2]  # noqa: SLF001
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
    h = _hub()
    expires_at = item.schedule.resolved_date if item.schedule else None
    matched = await _find_pantry_item_fuzzy(ctx.db, int(ctx.user["id"]), item.title or item.source_quote)
    if matched and expires_at:
        pid = int(matched["id"])
        p_name = str(matched.get("name") or item.title)
        prev_exp = matched.get("expires_at")
        await h.repo.update_pantry_item(ctx.db, int(ctx.user["id"]), pid, expires_at=expires_at)
        return await h.repo.create_inbox_action(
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
    return await h.repo.create_inbox_action(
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
    h = _hub()
    uid = int(ctx.user["id"])
    cat = str(item.category or "").strip().lower()
    if cat.startswith("meal_time:"):
        slot = cat.split(":", 1)[1].strip()
        hhmm = item.schedule.resolved_time if item.schedule else None
        if slot in {"breakfast", "lunch", "dinner"} and hhmm:
            existing_w = await h.repo.get_wellness(ctx.db, uid)
            prev_times = str((dict(existing_w) if existing_w else {}).get("meal_times") or "13:00,19:00")
            new_times = _merge_meal_times_slot(prev_times, slot, hhmm)
            await h.repo.upsert_wellness(ctx.db, uid, meal_times=new_times)
            slot_ru = {"breakfast": "Завтрак", "lunch": "Обед", "dinner": "Ужин"}[slot]
            return await h.repo.create_inbox_action(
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
            await h.repo.update_user_body(ctx.db, uid, activity_level=level)
            ctx.user["activity_level"] = level
            try:
                await h.context_builder.refresh_user_portrait_if_needed(
                    ctx.db, ctx.user, now_utc=ctx.now, force=True
                )
            except Exception:
                pass
            lvl_label = h.fitness_nutrition.ACTIVITY_MULTIPLIERS.get(level, (level, 1.2))[0]
            return await h.repo.create_inbox_action(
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
    return await h._persist_journal_or_done_item(ctx, _idx, item, "diary")


async def _persist_pulse_slot_toggle_item(ctx: _PersistBatchContext, _idx: int, item: ParsedInboxItem) -> int:
    h = _hub()
    uid = int(ctx.user["id"])
    slot_key = str(item.category or "").strip().lower()
    if slot_key not in {"breakfast", "lunch", "dinner", "wake", "afternoon", "winddown", "bedtime"}:
        slot_key = "lunch"
    res = await h.pulse_service.set_pulse_slot_enabled(ctx.db, ctx.user, slot_key, False, now_utc=ctx.now)
    refreshed = await h.repo.get_user(ctx.db, uid)
    if refreshed:
        ctx.user.update(dict(refreshed))
    slot_title = str(res.get("title") or h.pulse_service.SLOT_TITLES.get(slot_key, slot_key))
    return await h.repo.create_inbox_action(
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
