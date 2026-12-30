import datetime
import html
from typing import Any, Dict, List, Tuple

from aiogram import types

from db import repositories as repo
from services import antiparalysis_service, calendar_service, day_agent_service, fitness_nutrition, karma_service, kitchen_ai
from utils.finance import payday_summary
from utils.time import local_date_str, format_date_display, format_time_local, utc_now
from utils.formatting import format_money
from utils.rows import row_to_dict, rows_to_dicts
from utils.texts import gentle_streak
from utils.affirmations import random_affirmation_text
from utils.logger import log_debug
from utils.profile import is_karma_enabled, is_module_enabled, is_student_mode


def _ru_plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _clip_label(text: str, max_len: int) -> str:
    s = " ".join(str(text or "").split())
    if len(s) <= max_len:
        return s
    cut = s[: max(1, max_len - 1)].rstrip()
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0].rstrip(" ,;:-") or cut
    return f"{cut}…"


_ZONE_ICONS = {
    "kitchen": "🍳",
    "bathroom": "🚿",
    "bedroom": "🛏",
    "hallway": "🚪",
    "laundry": "🧺",
    "fridge": "🧊",
    "misc": "🧰",
}


async def _collect_today_state(
    db,
    user: Dict[str, Any],
    now_utc: datetime.datetime,
    local_date: str,
    student: bool,
) -> Dict[str, Any]:
    uid = user["id"]
    adhd = user.get("adhd_mode") == 1
    mod_kitchen = is_module_enabled(user, "kitchen")
    mod_home = is_module_enabled(user, "home")
    mod_wellness = is_module_enabled(user, "wellness")
    karma_on = is_karma_enabled(user)

    today_date = datetime.date.fromisoformat(local_date)
    freshness = await repo.get_domain_freshness(db, uid)
    last_activity = await repo.get_user_last_activity_date(db, uid)
    days_away = 0
    if last_activity:
        try:
            days_away = (today_date - datetime.date.fromisoformat(last_activity)).days
        except ValueError:
            days_away = 0
    show_fresh_start = (
        (not student)
        and (days_away >= 3)
        and (str(user.get("last_fresh_start_date") or "") != local_date)
    )

    if not student and (mod_wellness or bool(user.get("pulse_enabled", 1))):
        routines = await repo.list_user_routines(db, uid)
        if routines:
            tasks = await repo.get_tasks_for_day(db, uid, local_date)
            existing_rids = {int(t["routine_id"]) for t in tasks}
            if any(int(r["routine_id"]) not in existing_rids for r in routines):
                await repo.ensure_user_tasks_for_date(db, uid, local_date)
                tasks = await repo.get_tasks_for_day(db, uid, local_date)
        else:
            tasks = []
    else:
        tasks, routines = [], []

    status_emoji = {"pending": "⏳", "done": "✅", "skip": "⏭", "later": "🔔"}
    routine_status = {row_to_dict(t).get("routine_id"): row_to_dict(t).get("status") for t in tasks}

    routine_lines = []
    first_pending_routine_row = None
    for r_raw in routines:
        r = row_to_dict(r_raw)
        if not r.get("routine_id"):
            continue
        st = routine_status.get(r.get("routine_id"), "pending")
        label = f"{status_emoji.get(st, '⏳')} {r.get('title')} ({r.get('reminder_time')})"
        if st == "skip":
            label = f"⏭ {r.get('title')} ({r.get('reminder_time')})"
        routine_lines.append(label)
        if st == "pending" and first_pending_routine_row is None:
            title_short = (r.get("title") or "Рутина")[:20]
            first_pending_routine_row = [
                types.InlineKeyboardButton(
                    text=f"✅ {title_short}",
                    callback_data=f"routine:{r.get('routine_id')}:{local_date}:done",
                ),
                types.InlineKeyboardButton(
                    text="⏭ Пропустить",
                    callback_data=f"routine:{r.get('routine_id')}:{local_date}:skip",
                ),
            ]
    if adhd and len(routine_lines) > 3:
        routine_lines = routine_lines[:3]

    custom = await repo.list_custom_reminders(db, uid)
    custom_status = await repo.custom_statuses_for_date(db, uid, local_date)
    custom_lines = []
    custom_kb = []
    for c_raw in custom:
        c = row_to_dict(c_raw)
        status = custom_status.get(c.get("id"), "pending")
        if status != "done":  # не показываем уже закрытые
            custom_lines.append(f"• {c.get('title')} — {c.get('reminder_time')}")
            custom_kb.append(
                [
                    types.InlineKeyboardButton(
                        text=f"✅ {c.get('title', '')[:18]}",
                        callback_data=f"custom:{c.get('id')}:{local_date}:done",
                    ),
                    types.InlineKeyboardButton(
                        text=f"↪️ {c.get('title', '')[:18]}",
                        callback_data=f"custom:{c.get('id')}:{local_date}:later",
                    ),
                ]
            )
    if len(custom_lines) > 3:
        custom_lines = custom_lines[:3]
        custom_kb = custom_kb[:3]

    if not student and mod_home:
        all_reg = await repo.list_regular_tasks(db, uid, due_only=False, local_date=local_date)
        if not all_reg:
            await repo.ensure_regular_tasks(db, uid, local_date)
            all_reg = await repo.list_regular_tasks(db, uid, due_only=False, local_date=local_date)
        due_cutoff = today_date + datetime.timedelta(days=1)
        reg_due = []
        reg_done_today = []
        for r in all_reg:
            nd = str(r.get("next_due_date") or "").strip()
            if nd:
                try:
                    if datetime.date.fromisoformat(nd[:10]) <= due_cutoff:
                        reg_due.append(r)
                except ValueError:
                    pass
            if r.get("last_done_date") == local_date:
                reg_done_today.append(r)
        reg_done_today.sort(key=lambda r: int(r.get("id") or 0))
    else:
        reg_due, reg_done_today = [], []

    regular_lines = []
    for r_raw in reg_due[:3]:
        r = row_to_dict(r_raw)
        zone = r.get("zone") or "misc"
        icon = _ZONE_ICONS.get(zone, "🧰")
        next_due = r.get("next_due_date") or ""
        due_label = "пора обновить"
        if next_due:
            try:
                due_dt = datetime.date.fromisoformat(next_due)
                if (today_date - due_dt).days <= 7:
                    due_label = f"до {format_date_display(next_due)}"
            except ValueError:
                due_label = f"до {format_date_display(next_due)}"
        regular_lines.append(f"{icon} {r.get('title')} — {due_label}")
    if reg_done_today:
        done_lines = [
            f"• {row_to_dict(r).get('title')} — следующая дата {format_date_display(row_to_dict(r).get('next_due_date'))}"
            for r in reg_done_today[:2]
        ]
        regular_lines += ["Выполнено сегодня:"] + done_lines

    home_neglected_note = ""
    reg_done_str = freshness.get("regular_done")
    reg_done_stale = True
    if reg_done_str:
        try:
            reg_done_stale = (today_date - datetime.date.fromisoformat(reg_done_str)).days > 14
        except ValueError:
            reg_done_stale = True
    if mod_home and not student and len(reg_due) >= 4 and reg_done_stale and not reg_done_today:
        all_old_due = True
        for r_raw in reg_due:
            nd_s = str(row_to_dict(r_raw).get("next_due_date") or "").strip()[:10]
            if not nd_s:
                continue
            try:
                if (today_date - datetime.date.fromisoformat(nd_s)).days <= 7:
                    all_old_due = False
                    break
            except ValueError:
                all_old_due = False
                break
        if all_old_due:
            regular_lines = []
            home_neglected_note = (
                f"🧹 Дом: ждут обновления ({len(reg_due)}) — заглянешь, когда будут силы."
            )

    bills_lines = []
    bills = [] if (student or not mod_home) else await repo.bills_due_soon(db, uid, local_date, days_ahead=3)
    if bills:
        for b in bills[:3]:
            row = row_to_dict(b)
            bills_lines.append(
                f"• {row.get('title')} — до {format_date_display(row.get('due_date'))} (~{format_money(row.get('amount', 0))} ₽)"
            )

    await repo.sync_overdue_day_plan_items(db, uid, local_date)
    plan_items = rows_to_dicts(await repo.list_day_plan_items(db, uid, local_date))
    cal_events_today = await calendar_service.get_unified_events_for_date(db, uid, local_date)

    if student:
        wellness = None
        soon_pantry_d, expired_pantry_d = [], []
    else:
        wellness = await repo.get_wellness(db, uid)
        if mod_kitchen:
            window_days = int((wellness or {}).get("expiring_window_days", 3))
            soon_pantry, expired_pantry = await repo.pantry_expiring(db, uid, local_date, window_days=window_days)
            soon_pantry_d = [row_to_dict(r) for r in soon_pantry]
            expired_pantry_d = [row_to_dict(r) for r in expired_pantry]
            pantry_d_str = freshness.get("pantry")
            if expired_pantry_d and not soon_pantry_d and pantry_d_str:
                try:
                    if (today_date - datetime.date.fromisoformat(pantry_d_str)).days > 7:
                        expired_pantry_d = []
                except ValueError:
                    pass
        else:
            soon_pantry_d, expired_pantry_d = [], []

    meds_total, meds_taken = (0, 0) if (student or not mod_wellness) else await repo.meds_stats_for_date(db, uid, local_date)
    meds_logs: List[Dict[str, Any]] = []
    if meds_total and mod_wellness and not student:
        try:
            meds_logs = [dict(l) for l in await repo.list_med_logs_for_date(db, uid, local_date)]
        except Exception as exc:
            log_debug(f"[today] list_med_logs_for_date failed user={uid}: {exc}")
            meds_logs = []

    pts_summary = await repo.points_summary(db, uid, local_date)
    stats_r = [] if (student or not (mod_wellness or bool(user.get("pulse_enabled", 1)))) else await repo.routine_stats(db, uid, days=1)
    stats_c = await repo.custom_stats(db, uid, days=1)
    karma_state = await repo.get_or_create_karma_state(db, uid)
    checkins_today = await repo.list_pulse_checkins_for_date(db, uid, local_date)
    finance_line = "" if (student or not mod_home) else await payday_summary(db, user, local_date)
    meal_plan_today = (
        []
        if (student or not mod_kitchen)
        else await kitchen_ai.filter_meal_plan_rows_for_user(
            db, uid, await repo.get_meal_plan_for_date(db, uid, local_date)
        )
    )
    kbju_advice = (
        None
        if (student or not mod_wellness)
        else await fitness_nutrition.get_daily_nutrition_advice(
            db, user, now_utc=now_utc, wellness=wellness or {}
        )
    )
    if kbju_advice:
        eaten_kcal = float((kbju_advice.get("eaten") or {}).get("kcal") or 0)
        meals_d_str = freshness.get("meals")
        meals_stale = False
        if meals_d_str:
            try:
                meals_stale = (today_date - datetime.date.fromisoformat(meals_d_str)).days > 7
            except ValueError:
                meals_stale = False
        has_explicit_kcal_goal = (
            bool((user.get("weight_goal") or "").strip())
            or int(user.get("custom_kcal_target") or 0) > 0
        )
        if eaten_kcal <= 0 and not meal_plan_today and (
            meals_stale or (not meals_d_str and not has_explicit_kcal_goal)
        ):
            kbju_advice = None
    try:
        agent_blocks_today = await repo.list_agent_blocks(db, uid, local_date)
    except Exception as exc:
        log_debug(f"[today] list_agent_blocks failed user={uid}: {exc}")
        agent_blocks_today = []
    stale_tasks = await antiparalysis_service.find_stale_tasks(db, uid, min_age_days=5, now_utc=now_utc)
    recent_stale = [s for s in stale_tasks if int(s.get("age_days") or 0) <= 14]
    ancient_stale = [s for s in stale_tasks if int(s.get("age_days") or 0) > 14]

    return {
        "user": user,
        "student": student,
        "adhd": adhd,
        "mod_kitchen": mod_kitchen,
        "mod_home": mod_home,
        "mod_wellness": mod_wellness,
        "karma_on": karma_on,
        "show_fresh_start": show_fresh_start,
        "home_neglected_note": home_neglected_note,
        "now_utc": now_utc,
        "local_date": local_date,
        "routine_lines": routine_lines,
        "first_pending_routine_row": first_pending_routine_row,
        "custom": custom,
        "custom_lines": custom_lines,
        "custom_kb": custom_kb,
        "reg_due": reg_due,
        "regular_lines": regular_lines,
        "bills_lines": bills_lines,
        "plan_items": plan_items,
        "cal_events_today": cal_events_today,
        "wellness": wellness,
        "soon_pantry_d": soon_pantry_d,
        "expired_pantry_d": expired_pantry_d,
        "meds_total": meds_total,
        "meds_taken": meds_taken,
        "meds_logs": meds_logs,
        "points_week": pts_summary["week"],
        "points_today": pts_summary["today"],
        "streak": pts_summary["streak"],
        "stats_r": stats_r,
        "stats_c": stats_c,
        "karma_state": karma_state,
        "checkins_today": checkins_today,
        "finance_line": finance_line,
        "meal_plan_today": meal_plan_today,
        "kbju_advice": kbju_advice,
        "agent_blocks_today": agent_blocks_today,
        "stale_tasks": stale_tasks,
        "recent_stale": recent_stale,
        "ancient_stale": ancient_stale,
    }


def _format_today_summary_lines(state: Dict[str, Any]) -> List[str]:
    user = state["user"]
    student = state["student"]
    adhd = state["adhd"]
    now_utc = state["now_utc"]

    stats_r = state["stats_r"]
    stats_c = state["stats_c"]
    done_today = sum(r["cnt"] for r in stats_r if r["status"] == "done") + sum(r["cnt"] for r in stats_c if r["status"] == "done")
    total_today = sum(r["cnt"] for r in stats_r) + sum(r["cnt"] for r in stats_c)
    important_total = (
        min(3, len(state["routine_lines"]) + len(state["custom_lines"]) + len(state["regular_lines"]))
        if adhd
        else total_today
    )
    routine_done_cnt = sum(r["cnt"] for r in stats_r if r["status"] == "done")
    routine_total_cnt = sum(r["cnt"] for r in stats_r)

    karma_state = state["karma_state"]
    karma_score = int(karma_state.get("score") if karma_state.get("score") is not None else 70)
    karma_mode = karma_service.get_karma_mode(karma_score, user)

    std_slots = (
        {"wake", "afternoon", "winddown", "bedtime"}
        if student
        else {"wake", "breakfast", "lunch", "afternoon", "dinner", "winddown", "bedtime"}
    )
    std_checkins = [c for c in state["checkins_today"] if c.get("slot_key") in std_slots]
    pulse_done = sum(1 for c in std_checkins if c.get("status") == "done")
    pulse_total = max(6, len(std_checkins))
    sick_badge = " · 🤒 ЧП-заморозка" if karma_service.is_sick_freeze_active(user, now_utc) else ""

    if state["karma_on"]:
        header_line = (
            f"{karma_mode['emoji']} Карма: {karma_score}/100 ({karma_mode['label']}) "
            f"• Пульс дня: {pulse_done}/{pulse_total}{sick_badge}"
        )
    elif bool(user.get("pulse_enabled", 1)):
        header_line = f"🌤 Ритм дня: {pulse_done}/{pulse_total}{sick_badge}"
    else:
        header_line = f"🌿 Спокойный режим{sick_badge}"

    summary_lines = [header_line]
    prog_total = important_total or total_today
    if prog_total:
        summary_lines.append(f"✅ Прогресс: {done_today}/{prog_total} за сегодня")
    if routine_total_cnt:
        summary_lines.append(f"🌞 Рутины: {routine_done_cnt}/{routine_total_cnt}")

    reg_due = state["reg_due"]
    if state["home_neglected_note"] and not student:
        summary_lines.append(state["home_neglected_note"])
    elif reg_due and not student:
        total_home = len(reg_due)
        summary_lines.append(
            f"🧹 Дом: сегодня {total_home} {_ru_plural(total_home, 'дело', 'дела', 'дел')}."
        )

    if state["finance_line"] and not student:
        summary_lines.append(state["finance_line"])

    meal_plan_today = state["meal_plan_today"]
    if meal_plan_today and not student:
        m_icons = {"breakfast": "🥣", "lunch": "🍲", "dinner": "🍽"}
        meal_parts = [
            ("✅" if m.get("status") == "cooked" else m_icons.get(str(m.get("meal_slot")), "🍽"))
            + f" {html.escape(str(m.get('title') or ''))}"
            for m in meal_plan_today
            if m.get("title")
        ]
        if meal_parts:
            summary_lines.append("🍽 Меню дня: " + " · ".join(meal_parts[:3]))

    if not student and state["kbju_advice"]:
        kbju_advice = state["kbju_advice"]
        eaten = kbju_advice["eaten"]
        targets = kbju_advice["targets"]
        if (
            int(eaten.get("meals_count") or 0) > 0
            or not bool(targets.get("is_estimated", True))
            or bool(user.get("weight_goal"))
        ):
            summary_lines.append(
                f"🔥 КБЖУ: {int(round(float(eaten.get('kcal') or 0)))} / "
                f"{int(round(float(targets.get('kcal') or 0)))} ккал · "
                f"Б {int(round(float(eaten.get('protein_g') or 0)))}/{int(round(float(targets.get('protein_g') or 0)))}г"
            )

    plan_items = state["plan_items"]
    if plan_items:
        important_plan = [p for p in plan_items if p.get("is_important")]
        plan_done = [p for p in plan_items if p.get("done")]
        imp_note = f" (важных {len(important_plan)})" if important_plan else ""
        summary_lines.append(
            f"🎯 План на день: {len(plan_done)}/{len(plan_items)}{imp_note}"
        )

    agent_blocks_today = state["agent_blocks_today"]
    if agent_blocks_today:
        cur_blk, _, _ = day_agent_service.get_current_and_next_block(
            agent_blocks_today, format_time_local(now_utc, user["timezone"])
        )
        if cur_blk:
            summary_lines.append(
                f"🎬 Сейчас ({cur_blk['start_time']}–{cur_blk['end_time']}): {cur_blk['title']}"
            )

    soon_pantry_d = state["soon_pantry_d"]
    expired_pantry_d = state["expired_pantry_d"]
    if (soon_pantry_d or expired_pantry_d) and not student:
        names = [p.get("name") for p in soon_pantry_d[:2] + expired_pantry_d[:2] if p.get("name")]
        listed = ", ".join(names)
        total_pantry = len(soon_pantry_d) + len(expired_pantry_d)
        extra_note = f" и ещё {total_pantry - len(names)}" if total_pantry > len(names) else ""
        if soon_pantry_d and expired_pantry_d:
            summary_lines.append(
                f"🧊 Продукты: скоро срок — {len(soon_pantry_d)}, "
                f"срок истёк — {len(expired_pantry_d)} ({listed}{extra_note})."
            )
        elif expired_pantry_d:
            summary_lines.append(
                f"🧊 Продукты: срок истёк ({len(expired_pantry_d)}) — {listed}{extra_note}."
            )
        else:
            summary_lines.append(
                f"🧊 Продукты: скоро срок ({len(soon_pantry_d)}) — {listed}{extra_note}."
            )

    meds_total = state["meds_total"]
    if meds_total and not student:
        meds_line = (
            f"💊 Таблетки: сегодня {meds_total} напоминаний, уже отмечено {state['meds_taken']}/{meds_total}."
        )
        logs = state["meds_logs"]
        upcoming = [l for l in logs if not l.get("taken_at")]
        if not upcoming:
            upcoming = logs
        if upcoming:
            details_parts = [
                f"{(log.get('planned_time') or '')[:5]} — {log.get('name') or 'курс'}"
                for log in upcoming[:2]
            ]
            meds_line += " Ближайшие: " + "; ".join(details_parts) + "."
        summary_lines.append(meds_line)

    affirm_mode = str((state["wellness"] or {}).get("affirm_mode") or "off").strip().lower()
    if affirm_mode != "off":
        local_time = format_time_local(now_utc, user["timezone"])
        try:
            hour = int(local_time.split(":")[0])
        except (ValueError, IndexError):
            hour = 12
        show = False
        if affirm_mode in {"morning", "both"} and hour < 12:
            show = True
        if affirm_mode in {"evening", "both"} and hour >= 18:
            show = True
        if show:
            thought = random_affirmation_text()
            if thought:
                summary_lines.append(f"💬 Мысль дня: «{thought}»")

    return summary_lines


def _format_today_detail_blocks(state: Dict[str, Any], summary_lines: List[str]) -> List[str]:
    user = state["user"]
    student = state["student"]
    local_date = state["local_date"]

    pause_note = ""
    if user.get("pause_until") and user["pause_until"] >= local_date:
        pause_note = "🧘 Сейчас включён щадящий режим: уведомлений меньше, можно вернуть /resume.\n\n"
    quiet_note = ""
    if user.get("quiet_mode"):
        quiet_note = "🔕 Тихий режим: шлёт только твои напоминания. Отключить в ⚙ Настройки.\n\n"

    fresh_note = ""
    if state.get("show_fresh_start") and not student:
        fresh_note = (
            "🌱 <b>С возвращением!</b> Несколько дней паузы — это нормально. "
            "Можем начать сегодня с чистого листа.\n\n"
        )

    today_heading = "План дня" if student else f"План на {format_date_display(local_date)}"
    blocks = [f"{fresh_note}{pause_note}{quiet_note}<b>{today_heading}</b>\n" + "\n".join(summary_lines)]

    pulse_on = bool(user.get("pulse_enabled", 1))
    routine_lines = state["routine_lines"]
    if routine_lines and (state["first_pending_routine_row"] is not None or not pulse_on):
        blocks.append("<b>🌞 Рутины:</b>\n" + "\n".join(routine_lines))
    if state["custom_lines"] and not student:
        blocks.append("<b>🔔 Свои напоминания:</b>\n" + "\n".join(state["custom_lines"]))
    if state["regular_lines"] and not student:
        blocks.append("<b>🔁 Регулярка по дому:</b>\n" + "\n".join(state["regular_lines"]))
    if state["bills_lines"] and not student:
        blocks.append("<b>📅 Счета в ближайшие дни:</b>\n" + "\n".join(state["bills_lines"]))

    cal_events_today = state["cal_events_today"]
    if cal_events_today:
        cal_lines = []
        for ev in cal_events_today[:5]:
            when = "Весь день" if ev.get("is_all_day") else f"{ev.get('start_time')}–{ev.get('end_time')}"
            cal_lines.append(f"• {when} · {html.escape(str(ev.get('title') or ''))}")
        load_hint = "" if student else antiparalysis_service.build_calendar_load_hint(cal_events_today)
        if load_hint:
            cal_lines.append(html.escape(load_hint))
        event_heading = "📚 Занятия и ДЗ:" if student else "🗓 Календарь на сегодня:"
        blocks.append(f"<b>{event_heading}</b>\n" + "\n".join(cal_lines))
    elif student:
        blocks.append("<b>📚 Занятия и ДЗ:</b>\nНа сегодня занятий нет.")

    plan_items = state["plan_items"]
    desk_homework = [
        item for item in plan_items
        if str(item.get("external_key") or "").startswith("desk:hw:")
    ] if student else []
    if student and desk_homework:
        homework_lines = []
        for item in desk_homework[:5]:
            icon = "✅" if item.get("done") else "⬜️"
            title = html.escape(str(item.get("title") or ""))
            url = str(item.get("external_url") or "")
            link = f' · <a href="{html.escape(url, quote=True)}">🔗 Desk</a>' if url.startswith(("https://", "http://")) else ""
            homework_lines.append(f"{icon} {title}{link}")
        blocks.append("<b>📝 Домашние задания Desk:</b>\n" + "\n".join(homework_lines))

    if plan_items:
        visible_plan_items = [
            item for item in plan_items
            if not (student and str(item.get("external_key") or "").startswith("desk:hw:"))
        ]
        show_details = (len(visible_plan_items) if student else len(plan_items)) <= 5
        if show_details:
            plan_lines = ["<b>🎯 План на день — детали:</b>"]
            for item in visible_plan_items:
                icon = "✅" if item.get("done") else "⬜️"
                kind = " (важное)" if item.get("is_important") else ""
                badge = " 🎓 <b>Desk</b>" if item.get("external_key", "").startswith("desk:") else ""
                title = html.escape(str(item.get("title") or ""))
                plan_lines.append(f"{icon} {title}{kind}{badge}")
            blocks.append("\n".join(plan_lines))

    if student and state["custom_lines"]:
        blocks.append("<b>🔔 Свои напоминания:</b>\n" + "\n".join(state["custom_lines"]))

    recent_stale = state.get("recent_stale") or []
    ancient_stale = state.get("ancient_stale") or []
    if recent_stale:
        top_stale = recent_stale[0]
        blocks.append(
            f"⏸ <b>Висяк {top_stale['age_days']} дн.:</b> «{html.escape(top_stale['title'][:45])}» — можно разбить на 3 минуты."
        )
    elif ancient_stale:
        blocks.append(
            f"🗂 <i>Старые задачи (&gt;14 дн., {len(ancient_stale)} шт.) ждут тихого разбора — можно убрать в Идеи в 1 тап.</i>"
        )

    if state["karma_on"] or state["points_week"] > 0 or state["points_today"] > 0 or state["streak"] > 0:
        footer_line = f"🎯 Очки: {state['points_today']} сегодня / {state['points_week']} за неделю"
        if state["streak"] > 0:
            footer_line += f" • {gentle_streak(state['streak'])}"
        blocks.append(footer_line)

    if state["adhd"]:
        blocks.append("<i>В щадящем фокусе показываю не больше 3 пунктов, остальное — по кнопкам.</i>")

    return blocks


def _build_today_inline_keyboard(state: Dict[str, Any]) -> types.InlineKeyboardMarkup:
    student = state["student"]
    kb_buttons = []
    has_any_reminders = bool(state["custom"])
    rem_btn = (
        types.InlineKeyboardButton(text="🔔 Напоминания", callback_data="rem:list")
        if has_any_reminders
        else types.InlineKeyboardButton(text="➕ Напоминание", callback_data="rem:add")
    )
    if student:
        kb_buttons.append([
            types.InlineKeyboardButton(text="🧭 Мой день", callback_data="agent:hub"),
            types.InlineKeyboardButton(text="📚 Учёба / Desk", callback_data="desk:main"),
        ])
        if state["first_pending_routine_row"]:
            kb_buttons.append(state["first_pending_routine_row"])
        kb_buttons.append([
            types.InlineKeyboardButton(text="📅 План на день", callback_data="dplan:list"),
            rem_btn,
        ])
        kb_buttons.append([
            types.InlineKeyboardButton(text="☕ Кафе фокуса", callback_data="more:focus"),
            types.InlineKeyboardButton(text="😴 Сон и пауза", callback_data="pause:menu"),
        ])
        kb_buttons.append([
            types.InlineKeyboardButton(text="⭐ Мои очки", callback_data="stats:view"),
            types.InlineKeyboardButton(text="🆘 Помощь сейчас", callback_data="help:menu"),
        ])
    else:
        kb_buttons.append([
            types.InlineKeyboardButton(text="🧭 Мой день", callback_data="agent:hub"),
            types.InlineKeyboardButton(text="📅 План на день", callback_data="dplan:list"),
        ])
        if state.get("show_fresh_start"):
            kb_buttons.append([
                types.InlineKeyboardButton(text="🌱 С чистого листа", callback_data="dplan:fresh_start"),
            ])
        if state["first_pending_routine_row"]:
            kb_buttons.append(state["first_pending_routine_row"])
        rhythm_row = []
        if state["karma_on"]:
            rhythm_row.append(types.InlineKeyboardButton(text="🌙 Сон и карма", callback_data="pulse:hub"))
        elif state["mod_wellness"]:
            rhythm_row.append(types.InlineKeyboardButton(text="🌙 Сон и ритм", callback_data="pulse:hub"))
        rhythm_row.append(types.InlineKeyboardButton(text="💡 Совет сейчас", callback_data="advice:more"))
        kb_buttons.append(rhythm_row)

        opt_btns = []
        if state["mod_kitchen"]:
            opt_btns.append(types.InlineKeyboardButton(text="🍽 Меню на 3 дня", callback_data="kitchen:meal_plan"))
        if state["mod_home"]:
            opt_btns.append(types.InlineKeyboardButton(text="🧹 План по дому", callback_data="home:week"))
        opt_btns.append(rem_btn)
        if state["mod_home"]:
            opt_btns.append(types.InlineKeyboardButton(text="💰 Финансы", callback_data="money:report"))
        if state["karma_on"] or state["points_week"] > 0 or state["points_today"] > 0:
            opt_btns.append(types.InlineKeyboardButton(text="⭐ Мои очки", callback_data="stats:view"))
        if state["meds_total"]:
            opt_btns.append(types.InlineKeyboardButton(text="💊 Таблетки", callback_data="meds:today"))
        if state["soon_pantry_d"] or state["expired_pantry_d"]:
            opt_btns.append(types.InlineKeyboardButton(text="⏰ Сроки продуктов", callback_data="pantry:expiring"))
        if state["expired_pantry_d"]:
            opt_btns.append(
                types.InlineKeyboardButton(
                    text=f"🧹 Просрочка ({len(state['expired_pantry_d'])})",
                    callback_data="kitchen:fridge_expired_triage",
                )
            )
        if state.get("agent_blocks_today"):
            opt_btns.append(types.InlineKeyboardButton(text="🌊 День поехал", callback_data="agent:replan_now"))
        try:
            if datetime.date.fromisoformat(str(state.get("local_date") or "")).weekday() == 6:
                opt_btns.append(types.InlineKeyboardButton(text="📊 Итоги недели", callback_data="stats:week"))
        except ValueError:
            pass
        opt_btns.append(types.InlineKeyboardButton(text="🗜 Коротко", callback_data="today:view:compact"))
        for i in range(0, len(opt_btns), 2):
            kb_buttons.append(opt_btns[i : i + 2])
    if state["stale_tasks"]:
        recent_stale = state.get("recent_stale") or []
        ancient_stale = state.get("ancient_stale") or []
        if ancient_stale:
            kb_buttons.append([
                types.InlineKeyboardButton(
                    text=f"🌱 Отпустить старые ({len(ancient_stale)})",
                    callback_data="dplan:stale_amnesty_ask",
                ),
                types.InlineKeyboardButton(
                    text=f"🧹 Все хвосты ({len(state['stale_tasks'])})",
                    callback_data="dplan:stale_triage:0",
                ),
            ])
        else:
            top_s = (recent_stale or state["stale_tasks"])[0]
            if len(state["stale_tasks"]) >= 2:
                kb_buttons.append([
                    types.InlineKeyboardButton(
                        text="🧩 3 шага по висяку",
                        callback_data=f"dplan:unstick:{int(top_s['id'])}",
                    ),
                    types.InlineKeyboardButton(
                        text=f"🧹 Все хвосты ({len(state['stale_tasks'])})",
                        callback_data="dplan:stale_triage:0",
                    ),
                ])
            else:
                kb_buttons.append([
                    types.InlineKeyboardButton(
                        text=f"🧩 Разобрать: {_clip_label(str(top_s['title']), 26)}",
                        callback_data=f"dplan:unstick:{int(top_s['id'])}",
                    )
                ])
    return types.InlineKeyboardMarkup(inline_keyboard=kb_buttons)


def _build_compact_today(state: Dict[str, Any]) -> Tuple[str, types.InlineKeyboardMarkup]:
    user = state["user"]
    now_utc = state["now_utc"]
    local_date = state["local_date"]
    summary_lines = _format_today_summary_lines(state)

    lines: List[str] = []
    if state.get("show_fresh_start"):
        lines.append(
            "🌱 <b>С возвращением!</b> Пауза — это нормально, можно начать сегодня с чистого листа."
        )
    lines.append(f"<b>План на {format_date_display(local_date)}</b>")
    lines.append(summary_lines[0])

    agent_blocks_today = state.get("agent_blocks_today") or []
    if agent_blocks_today:
        cur_blk, nxt_blk, _ = day_agent_service.get_current_and_next_block(
            agent_blocks_today, format_time_local(now_utc, user["timezone"])
        )
        if cur_blk:
            lines.append(f"🎬 Сейчас ({cur_blk['start_time']}–{cur_blk['end_time']}): {html.escape(str(cur_blk['title']))}")
        elif nxt_blk:
            lines.append(f"⏭ Дальше ({nxt_blk['start_time']}–{nxt_blk['end_time']}): {html.escape(str(nxt_blk['title']))}")

    open_plan = [p for p in (state.get("plan_items") or []) if not p.get("done")]
    if open_plan:
        lines.append("<b>🎯 Главное сегодня:</b>")
        for p in open_plan[:3]:
            mark = "🔥 " if p.get("is_important") else "• "
            lines.append(f"{mark}{html.escape(str(p.get('title') or ''))}")

    cal_events = state.get("cal_events_today") or []
    if cal_events:
        now_hhmm = format_time_local(now_utc, user["timezone"])
        upcoming_ev = next(
            (ev for ev in cal_events if ev.get("is_all_day") or str(ev.get("end_time") or "") > now_hhmm),
            cal_events[0],
        )
        when = "Весь день" if upcoming_ev.get("is_all_day") else f"{upcoming_ev.get('start_time')}–{upcoming_ev.get('end_time')}"
        lines.append(f"🗓 Ближайшее: {when} · {html.escape(str(upcoming_ev.get('title') or ''))}")

    kb_rows: List[List[types.InlineKeyboardButton]] = [
        [
            types.InlineKeyboardButton(text="🧭 Мой день", callback_data="agent:hub"),
            types.InlineKeyboardButton(text="📅 План на день", callback_data="dplan:list"),
        ]
    ]
    if agent_blocks_today:
        kb_rows.append([types.InlineKeyboardButton(text="🌊 День поехал", callback_data="agent:replan_now")])
    if state.get("show_fresh_start"):
        kb_rows.append([types.InlineKeyboardButton(text="🌱 С чистого листа", callback_data="dplan:fresh_start")])
    kb_rows.append([
        types.InlineKeyboardButton(text="📋 Подробно", callback_data="today:view:full"),
        types.InlineKeyboardButton(text="💡 Совет сейчас", callback_data="advice:more"),
    ])
    ancient_stale = state.get("ancient_stale") or []
    if ancient_stale:
        kb_rows.append([
            types.InlineKeyboardButton(
                text=f"🌱 Отпустить старые ({len(ancient_stale)})",
                callback_data="dplan:stale_amnesty_ask",
            )
        ])
    return "\n".join(lines), types.InlineKeyboardMarkup(inline_keyboard=kb_rows)


async def render_today(
    db,
    user,
    *,
    now_utc: datetime.datetime | None = None,
    compact: bool = False,
) -> Tuple[str, types.InlineKeyboardMarkup]:
    """Build /today text and inline keyboard as dashboard."""
    user = dict(user)
    student = is_student_mode(user)
    now_utc = now_utc or utc_now()
    local_date = local_date_str(now_utc, user["timezone"])

    state = await _collect_today_state(db, user, now_utc, local_date, student)
    if compact and not student:
        return _build_compact_today(state)
    summary_lines = _format_today_summary_lines(state)
    blocks = _format_today_detail_blocks(state, summary_lines)
    inline_kb = _build_today_inline_keyboard(state)
    return "\n\n".join(blocks), inline_kb
