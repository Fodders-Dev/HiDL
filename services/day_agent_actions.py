"""Действия над блоками Агента дня: закрытие, сдвиги, правки из чата и вечернее закрытие дня."""

from __future__ import annotations

import datetime
import html
import re
from typing import Any, Dict, List, Optional

from services.day_agent_windows import (
    KIND_ICONS,
    _from_min,
    _now_local_min,
    _to_rel_min,
    hhmm_to_minutes,
)
from utils.profile import is_module_enabled, is_student_mode
from utils.rows import rows_to_dicts
from utils.time import format_date_display, local_date_str, parse_hhmm


def _hub():
    import services.day_agent_service as _mod

    return _mod


async def complete_agent_block(
    db,
    user: Dict[str, Any],
    block_id: int,
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> Optional[Dict[str, Any]]:
    """Закрыть блок Агента дня, начислить баллы (1 раз) и синхронизировать связанную сущность."""
    hub = _hub()
    uid = int(user["id"])
    now = now_utc or hub.utc_now()
    tz = str(user.get("timezone") or "UTC")
    existing = await hub.repo.get_agent_block(db, uid, block_id)
    if not existing:
        return None
    was_done = existing.get("status") == "done"
    updated = await hub.repo.set_agent_block_status(db, uid, block_id, "done")
    if not updated:
        return None

    local_d = str(updated.get("plan_date") or local_date_str(now, tz))
    points_awarded = 0
    if not was_done:
        points_awarded = 5
        await hub.repo.add_points(db, uid, points_awarded, local_date=local_d)

    src_type = str(updated.get("source_type") or "")
    src_id = str(updated.get("source_id") or "")
    synced_target = ""
    if src_type == "day_plan_item" and src_id.isdigit():
        dp_item = await hub.repo.get_day_plan_item(db, uid, int(src_id))
        if dp_item and not dp_item.get("done"):
            await hub.repo.mark_day_plan_item_done(db, int(src_id), done=True, user_id=uid)
            synced_target = "План на день"
    elif src_type == "regular_task" and src_id.isdigit():
        res_reg = await hub.repo.mark_regular_done(
            db, uid, int(src_id), local_d, actor_name=str(user.get("name") or "")
        )
        if res_reg:
            synced_target = "Регулярка по дому"

    return {
        "block": updated,
        "points_awarded": points_awarded,
        "synced_target": synced_target,
    }


async def shift_agent_block(
    db,
    user_id: int,
    block_id: int,
    delta_min: int = 15,
) -> Optional[Dict[str, Any]]:
    """Сдвинуть блок вперёд на delta_min минут."""
    hub = _hub()
    uid = int(user_id)
    existing = await hub.repo.get_agent_block(db, uid, block_id)
    if not existing:
        return None
    user_row = await hub.repo.get_user(db, uid)
    if user_row:
        wake_str, sleep_str, _ = hub.pulse_service.get_effective_schedule(
            dict(user_row), str(existing.get("plan_date") or "2026-01-01")
        )
        wake_min = hhmm_to_minutes(wake_str, 8 * 60)
        sleep_min = hhmm_to_minutes(sleep_str, 23 * 60)
        if sleep_min <= wake_min:
            sleep_min += 24 * 60
    else:
        wake_min = 8 * 60
        sleep_min = 23 * 60 + 55
    s_m = _to_rel_min(existing["start_time"], wake_min, sleep_min, 0)
    dur = max(10, int(existing.get("duration_min") or 30))
    upper_end = max(23 * 60 + 55, sleep_min)
    raw_s = max(0, s_m + int(delta_min))
    if raw_s + dur > upper_end:
        new_s = max(0, upper_end - dur)
        if int(delta_min) > 0 and new_s < s_m:
            new_s = min(upper_end - 10, s_m)
        new_e = min(upper_end, new_s + dur)
    else:
        new_s = raw_s
        new_e = new_s + dur
    return await hub.repo.update_agent_block(
        db,
        uid,
        block_id,
        start_time=_from_min(new_s),
        end_time=_from_min(new_e),
        duration_min=max(10, new_e - new_s),
    )


_SHIFT_CHAT_RE = re.compile(
    r"(?iu)(?:сдвин\w*|перенес\w*)\s+(?:всё|все|график|блоки|расписан\w*|остаток\w*)?"
    r"(?:\s*(?:после|начиная\s+с|от)\s+(\d{1,2}[:.]\d{2}))?.*?"
    r"(?:\bна\s+(?:(полчаса|час|\d+)\s*(мин\w*|час\w*|ч\b)?))",
)
_NO_BLOCK_REST_RE = re.compile(
    r"(?iu)(?:\bсегодня\s+без\s+(трениров\w*|спорт\w*|уборк\w*|готовк\w*)\b|"
    r"(?:замен\w*|убер\w*|выкин\w*|отмен\w*|пропуст\w*)\s+(трениров\w*|спорт\w*|уборк\w*|хобби|досуг\w*|[\w\s]{2,40}?)(?:\s+на\s+(отдых\w*|прогулк\w*))?$)"
)
_ADD_BLOCK_CHAT_RE = re.compile(
    r"(?iu)(?:постав[иь]|добав[иь]|встав[иь])\s+(?:в\s+(?:график|расписан\w*|агент\w*)\s+)?(.+?)\s+"
    r"(?:в|на)\s+(\d{1,2}[:.]\d{2})(?:\s+на\s+(\d+)\s*(мин\w*|час\w*|ч\b))?",
)


def parse_agent_adjustment(raw_text: str) -> Optional[Dict[str, Any]]:
    """Распознать разговорную команду правки Агента дня (сдвиг, замена на отдых, быстрая вставка)."""
    txt = str(raw_text or "").strip()
    if not txt:
        return None

    m_shift = _SHIFT_CHAT_RE.search(txt)
    if m_shift:
        from_raw = (m_shift.group(1) or "").replace(".", ":")
        val_raw = (m_shift.group(2) or "").lower()
        unit_raw = (m_shift.group(3) or "").lower()
        if val_raw == "полчаса":
            delta = 30
        elif val_raw == "час":
            delta = 60
        else:
            num = int(val_raw or 15)
            delta = num * 60 if unit_raw.startswith("ч") else num
        if any(w in txt.casefold() for w in ("раньше", "назад", "вперёд не", "минус")):
            delta = -abs(delta)
        delta = max(-180, min(240, delta))
        from_hhmm = None
        if from_raw and parse_hhmm(from_raw):
            t = parse_hhmm(from_raw)
            from_hhmm = f"{t.hour:02d}:{t.minute:02d}"
        return {"op": "shift", "delta_minutes": delta, "from_hhmm": from_hhmm}

    m_rep = _NO_BLOCK_REST_RE.search(txt)
    if m_rep:
        raw_target = (m_rep.group(1) or m_rep.group(2) or "").strip()
        target_low = raw_target.casefold()
        t_kind: Optional[str] = None
        if any(w in target_low for w in ("тренир", "спорт", "зарядк")):
            t_kind = "workout"
        elif any(w in target_low for w in ("убор", "быт")):
            t_kind = "chore"
        elif any(w in target_low for w in ("хобб", "досуг")):
            t_kind = "leisure"
        elif "ед" in target_low or "ужин" in target_low or "обед" in target_low:
            t_kind = "meal"
        rep_rest = bool(m_rep.group(1) or m_rep.group(3) or "отдых" in txt.casefold())
        return {
            "op": "replace",
            "target_kind": t_kind,
            "query": raw_target,
            "replace_with_rest": rep_rest,
        }

    m_add = _ADD_BLOCK_CHAT_RE.search(txt)
    if m_add:
        title = re.sub(r"^(?:блок|слот|задачу|дело)\s+", "", m_add.group(1).strip(), flags=re.IGNORECASE).strip()
        hhmm_raw = m_add.group(2).replace(".", ":")
        t = parse_hhmm(hhmm_raw)
        if title and t:
            dur = 60
            if m_add.group(3):
                n = int(m_add.group(3))
                u = (m_add.group(4) or "").lower()
                dur = n * 60 if u.startswith("ч") else n
            dur = max(15, min(240, dur))
            b_kind = "event" if any(w in title.casefold() for w in ("созвон", "встреч", "митинг")) else "task"
            return {
                "op": "add",
                "title": title[:100],
                "start_hhmm": f"{t.hour:02d}:{t.minute:02d}",
                "duration_min": dur,
                "block_kind": b_kind,
            }
    return None


async def shift_blocks_from(
    db,
    user: Dict[str, Any],
    *,
    delta_minutes: int,
    from_hhmm: Optional[str] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Сдвинуть открытые блоки Агента дня начиная с from_hhmm (или с текущего времени)."""
    hub = _hub()
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    now = now_utc or hub.utc_now()
    local_d = local_date_str(now, tz)
    wake_str, sleep_str, _ = hub.pulse_service.get_effective_schedule(user, local_d)
    wake_min = hhmm_to_minutes(wake_str, 8 * 60)
    sleep_min = hhmm_to_minutes(sleep_str, 23 * 60)
    if sleep_min <= wake_min:
        sleep_min += 24 * 60
    upper_end = max(23 * 60 + 55, sleep_min)
    await hub.build_day_schedule(db, user, local_date=local_d, now_utc=now, force_rebuild=False)
    blocks = await hub.repo.list_agent_blocks(db, uid, local_d)
    now_m = _now_local_min(now, tz)
    if sleep_min > 24 * 60 and now_m < wake_min and now_m <= sleep_min - 24 * 60:
        now_m += 24 * 60
    cutoff_m = _to_rel_min(from_hhmm, wake_min, sleep_min, now_m) if from_hhmm else max(0, now_m - 10)

    shifted: List[Dict[str, Any]] = []
    for b in blocks:
        if b.get("status") not in {"planned", "in_progress"}:
            continue
        s_m = _to_rel_min(b["start_time"], wake_min, sleep_min, 0)
        if s_m < cutoff_m:
            continue
        dur = max(10, int(b.get("duration_min") or 30))
        raw_s = max(0, s_m + int(delta_minutes))
        if raw_s + dur > upper_end:
            new_s = max(0, upper_end - dur)
            if int(delta_minutes) > 0 and new_s < s_m:
                new_s = min(upper_end - 10, s_m)
            new_e = min(upper_end, new_s + dur)
        else:
            new_s = raw_s
            new_e = new_s + dur
        upd = await hub.repo.update_agent_block(
            db,
            uid,
            int(b["id"]),
            start_time=_from_min(new_s),
            end_time=_from_min(new_e),
            duration_min=max(10, new_e - new_s),
        )
        if upd:
            shifted.append(upd)
    return {"plan_date": local_d, "shifted_count": len(shifted), "blocks": shifted, "delta_minutes": delta_minutes}


async def skip_or_replace_block_by_query(
    db,
    user: Dict[str, Any],
    *,
    target_kind: Optional[str] = None,
    query: str = "",
    replace_with_rest: bool = False,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Пропустить или заменить на отдых подходящий открытый блок расписания."""
    hub = _hub()
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    now = now_utc or hub.utc_now()
    local_d = local_date_str(now, tz)
    await hub.build_day_schedule(db, user, local_date=local_d, now_utc=now, force_rebuild=False)
    blocks = await hub.repo.list_agent_blocks(db, uid, local_d)
    q_low = str(query or "").strip().casefold()

    target: Optional[Dict[str, Any]] = None
    for b in blocks:
        if b.get("status") not in {"planned", "in_progress"}:
            continue
        if target_kind and str(b.get("block_kind") or "") == target_kind:
            target = b
            break
    if target is None and q_low:
        stem = q_low[:5] if len(q_low) >= 5 else q_low
        for b in blocks:
            if b.get("status") not in {"planned", "in_progress"}:
                continue
            if stem and stem in str(b.get("title") or "").casefold():
                target = b
                break
    if not target:
        return {"ok": False, "plan_date": local_d}

    bid = int(target["id"])
    old_title = str(target.get("title") or "Блок")
    if replace_with_rest:
        upd = await hub.repo.update_agent_block(
            db, uid, bid, title="Отдых и восстановление", block_kind="rest"
        )
        return {"ok": True, "mode": "replaced_rest", "old_title": old_title, "block": upd}
    upd = await hub.repo.set_agent_block_status(db, uid, bid, "skipped")
    return {"ok": True, "mode": "skipped", "old_title": old_title, "block": upd}


async def add_quick_block_from_text(
    db,
    user: Dict[str, Any],
    *,
    title: str,
    start_hhmm: str,
    duration_min: int = 60,
    block_kind: str = "task",
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Быстро добавить блок в расписание Агента на сегодня."""
    hub = _hub()
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    now = now_utc or hub.utc_now()
    local_d = local_date_str(now, tz)
    wake_str, sleep_str, _ = hub.pulse_service.get_effective_schedule(user, local_d)
    wake_min = hhmm_to_minutes(wake_str, 8 * 60)
    sleep_min = hhmm_to_minutes(sleep_str, 23 * 60)
    if sleep_min <= wake_min:
        sleep_min += 24 * 60
    s_m = _to_rel_min(start_hhmm, wake_min, sleep_min, 18 * 60)
    dur = max(15, min(240, int(duration_min or 60)))
    upper_end = max(23 * 60 + 55, sleep_min, s_m + 15)
    e_m = min(upper_end, s_m + dur)
    blk = await hub.repo.create_agent_block(
        db,
        uid,
        local_d,
        start_time=_from_min(s_m),
        end_time=_from_min(e_m),
        duration_min=e_m - s_m,
        block_kind=block_kind,
        title=title[:100],
        source_type="chat",
    )
    return {"ok": True, "plan_date": local_d, "block": blk}


async def build_evening_review(
    db,
    user: Dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Собрать 1-минутный вечерний ритуал закрытия дня + превью черновика графика на завтра."""
    hub = _hub()
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    now = now_utc or hub.utc_now()
    local_today = local_date_str(now, tz)
    tomorrow_d = (datetime.date.fromisoformat(local_today) + datetime.timedelta(days=1)).isoformat()
    student = is_student_mode(user)

    blocks = await hub.repo.list_agent_blocks(db, uid, local_today)
    done_blocks = [b for b in blocks if b.get("status") == "done"]
    open_blocks = [b for b in blocks if b.get("status") in {"planned", "in_progress"} and b.get("block_kind") != "rest"]

    dp_rows = rows_to_dicts(await hub.repo.list_day_plan_items(db, uid, local_today))
    dp_done = [it for it in dp_rows if it.get("done")]
    dp_open = [it for it in dp_rows if not it.get("done")]

    _, sleep_str, _ = hub.pulse_service.get_effective_schedule(user, local_today)

    # Черновик графика на завтра (read-only превью: НЕ переносит сегодняшние day_plan_items на завтра в БД)
    tomorrow_plan = await hub.build_day_schedule(
        db,
        user,
        local_date=tomorrow_d,
        now_utc=now,
        force_rebuild=False,
        preview_extra_tasks=dp_open,
    )
    t_blocks = list(tomorrow_plan.get("blocks") or [])

    lines = [
        f"🌙 <b>Вечернее закрытие дня · {format_date_display(local_today)}</b>",
    ]
    if not blocks and not dp_rows:
        lines.append("• Сегодня дел в плане не было — иногда передышка это тоже нормальный день.")
    elif not dp_rows:
        lines.append(f"• Блоки дня: закрыто <b>{len(done_blocks)}/{len(blocks)}</b>.")
    else:
        lines.append(
            f"• Мой день: закрыто <b>{len(done_blocks)}/{len(blocks)}</b> блоков · План дня: <b>{len(dp_done)}/{len(dp_rows)}</b> дел."
        )
    if not student and is_module_enabled(user, "wellness"):
        try:
            adv = await hub.fitness_nutrition.get_daily_nutrition_advice(db, user, now_utc=now)
            eaten = adv.get("eaten") or {}
            targs = adv.get("targets") or {}
            meals_cnt = int(eaten.get("meals_count") or 0)
            has_goal = bool((user.get("weight_goal") or "").strip()) or int(user.get("custom_kcal_target") or 0) > 0
            if meals_cnt > 0 or has_goal:
                lines.append(
                    f"• КБЖУ за сегодня: <b>{int(eaten.get('kcal') or 0)}/{int(targs.get('kcal') or 0)} ккал</b> · "
                    f"белок {float(eaten.get('protein_g') or 0):.0f}/{int(targs.get('protein_g') or 0)} г"
                )
        except Exception:
            pass

    if dp_open:
        tail_preview = ", ".join(html.escape(str(x.get("title") or "")) for x in dp_open[:3])
        extra = f" и ещё {len(dp_open) - 3}" if len(dp_open) > 3 else ""
        lines.append(f"• Открытые хвосты ({len(dp_open)}): {tail_preview}{extra} — можно перенести в 1 тап на завтра.")
    elif dp_rows:
        lines.append("• Все задачи дня закрыты, хвостов нет 👌")

    if t_blocks:
        lines.append(f"\n🗓 <b>Черновик на завтра ({format_date_display(tomorrow_d)}):</b>")
        for tb in t_blocks[:5]:
            k_icon = KIND_ICONS.get(str(tb.get("block_kind")), "🎯")
            lines.append(f"  <code>{tb['start_time']}–{tb['end_time']}</code> {k_icon} {html.escape(str(tb['title']))}")
        if len(t_blocks) > 5:
            lines.append(f"  … и ещё {len(t_blocks) - 5} блоков в /agent")

    lines.append(f"\n🛏 Ориентир отбоя: <b>{html.escape(sleep_str)}</b>. Спокойного завершения дня!")
    return {
        "local_date": local_today,
        "tomorrow_date": tomorrow_d,
        "done_blocks": len(done_blocks),
        "total_blocks": len(blocks),
        "open_blocks": len(open_blocks),
        "open_tasks_count": len(dp_open),
        "tomorrow_blocks": t_blocks,
        "text_html": "\n".join(lines),
    }
