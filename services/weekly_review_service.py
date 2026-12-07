"""Еженедельный дайджест HiDL (итоги 7 дней по весу, КБЖУ, финансам, задачам, Агенту дня и сну)."""

from __future__ import annotations

import datetime
import html
from typing import Any, Dict, List, Optional

from db import repositories as repo
from services import day_agent_service, fitness_nutrition
from utils.profile import is_karma_enabled, is_module_enabled, is_student_mode
from utils.rows import row_to_dict, rows_to_dicts
from utils.time import format_date_display, local_date_str, utc_now


async def build_weekly_review(
    db,
    user: Dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Собрать структурированную 7-дневную сводку показателей и прогресса пользователя."""
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    now = now_utc or utc_now()
    local_today = local_date_str(now, tz)
    d_today = datetime.date.fromisoformat(local_today)
    start_date = (d_today - datetime.timedelta(days=6)).isoformat()
    iso_y, iso_w, _ = d_today.isocalendar()
    week_key = f"{iso_y}-W{iso_w:02d}"
    student = is_student_mode(user)
    mod_wellness = (not student) and is_module_enabled(user, "wellness")
    mod_home = (not student) and is_module_enabled(user, "home")
    karma_on = is_karma_enabled(user)

    # 1. Вес (только последний тренд, строго личные)
    weight_rows = [row_to_dict(r) for r in await repo.list_weights(db, uid, limit=20)] if mod_wellness else []
    latest_weight = float(weight_rows[0]["weight"]) if weight_rows else None
    week_weights = [
        w for w in weight_rows if str(w.get("created_at") or "")[:10] >= start_date
    ]
    weight_delta: Optional[float] = None
    if len(week_weights) >= 2:
        weight_delta = round(float(week_weights[0]["weight"]) - float(week_weights[-1]["weight"]), 1)
    elif len(weight_rows) >= 2:
        weight_delta = round(float(weight_rows[0]["weight"]) - float(weight_rows[1]["weight"]), 1)

    # 2. КБЖУ за 7 дней (если включён модуль Здоровье/КБЖУ)
    meal_days = 0
    avg_kcal = 0
    avg_protein = 0.0
    protein_hit_days = 0
    target_kcal = 0
    target_protein = 0
    if mod_wellness:
        targets = fitness_nutrition.calculate_daily_targets(user, latest_weight=weight_rows[0] if weight_rows else None)
        target_kcal = int(targets.get("kcal") or 0)
        target_protein = int(targets.get("protein_g") or 0)
        cur_m = await db.execute(
            """
            SELECT local_date, COALESCE(SUM(kcal), 0) AS k, COALESCE(SUM(protein_g), 0) AS p
            FROM meal_logs
            WHERE user_id = ? AND local_date >= ? AND local_date <= ?
            GROUP BY local_date
            """,
            (uid, start_date, local_today),
        )
        m_rows = [row_to_dict(r) for r in await cur_m.fetchall()]
        meal_days = len(m_rows)
        if meal_days:
            avg_kcal = int(round(sum(float(r["k"] or 0) for r in m_rows) / meal_days))
            avg_protein = round(sum(float(r["p"] or 0) for r in m_rows) / meal_days, 1)
            if target_protein > 0:
                protein_hit_days = sum(
                    1 for r in m_rows if float(r["p"] or 0) >= target_protein * 0.85
                )

    # 3. Задачи и блоки Агента дня
    cur_dp = await db.execute(
        """
        SELECT COUNT(*) AS total_cnt, COALESCE(SUM(CASE WHEN dpi.done = 1 THEN 1 ELSE 0 END), 0) AS done_cnt
        FROM day_plans dp
        JOIN day_plan_items dpi ON dpi.plan_id = dp.id
        WHERE dp.user_id = ? AND dp.plan_date >= ? AND dp.plan_date <= ?
        """,
        (uid, start_date, local_today),
    )
    dp_row = row_to_dict(await cur_dp.fetchone())
    tasks_total = int(dp_row.get("total_cnt") or 0)
    tasks_done = int(dp_row.get("done_cnt") or 0)

    cur_ag = await db.execute(
        """
        SELECT COUNT(*) AS total_cnt, COALESCE(SUM(CASE WHEN status = 'done' THEN 1 ELSE 0 END), 0) AS done_cnt
        FROM agent_day_blocks
        WHERE user_id = ? AND plan_date >= ? AND plan_date <= ?
        """,
        (uid, start_date, local_today),
    )
    ag_row = row_to_dict(await cur_ag.fetchone())
    agent_total = int(ag_row.get("total_cnt") or 0)
    agent_done = int(ag_row.get("done_cnt") or 0)

    # 4. Финансы против лимитов (если включён Дом и быт)
    spent_week = 0.0
    cat_alerts: List[str] = []
    if mod_home:
        exp_rows = rows_to_dicts(await repo.expenses_last_days(db, uid, days=7))
        spent_week = round(sum(float(e.get("amount") or 0) for e in exp_rows), 1)
        limits = rows_to_dicts(await repo.list_budget_categories(db, uid))
        if limits:
            cat_sums = await repo.list_category_expense_sums_map(db, uid, days=30)
            for lim in limits[:4]:
                c_key = str(lim.get("category") or "").strip()
                c_lim = float(lim.get("limit_amount") or 0)
                if c_key and c_lim > 0:
                    c_spent = float(cat_sums.get(c_key.lower(), 0.0))
                    mark = " ⚠️" if c_spent > c_lim else ""
                    cat_alerts.append(f"{c_key}: {c_spent:.0f}/{c_lim:.0f} ₽{mark}")

    # 5. Стабильность сна и кармы
    karma_state = await repo.get_or_create_karma_state(db, uid)
    karma_score = int(karma_state.get("score") or 50)
    sleep_streak = int(karma_state.get("sleep_streak") or 0)
    sleep_debt = int(karma_state.get("sleep_debt") or 0)
    checkins = await repo.list_pulse_checkins_since(db, uid, start_date)
    bed_ok = sum(
        1 for c in checkins if c.get("slot_key") == "bedtime" and c.get("status") == "done"
    )

    sub_line = f"<i>Неделя {week_key} · Карма: {karma_score}/100</i>" if karma_on else f"<i>Неделя {week_key} · Спокойный режим</i>"
    lines: List[str] = [
        f"📊 <b>Итоги недели ({format_date_display(start_date)}–{format_date_display(local_today)})</b>",
        sub_line,
        "",
        f"🎯 <b>Дела и Агент дня:</b> задачи {tasks_done}/{tasks_total} · блоки дня {agent_done}/{agent_total}",
        f"🌙 <b>Сон и режим:</b> отбой в срок {bed_ok}/7 · серия сна {sleep_streak} · долг {sleep_debt} проп.",
    ]
    if mod_wellness:
        if meal_days:
            lines.append(
                f"🍽 <b>Питание ({meal_days} дн.):</b> ~{avg_kcal}/{target_kcal} ккал · "
                f"белок ~{avg_protein:g}/{target_protein} г (попаданий ≥85%: {protein_hit_days}/{meal_days})"
            )
        else:
            lines.append("🍽 <b>Питание:</b> за 7 дней записей КБЖУ пока нет.")
        if latest_weight is not None:
            d_txt = (
                f" ({weight_delta:+.1f} кг за нед.)"
                if weight_delta is not None and abs(weight_delta) >= 0.05
                else ""
            )
            lines.append(f"⚖️ <b>Вес:</b> {latest_weight:.1f} кг{d_txt}")
    if mod_home:
        fin_line = f"💸 <b>Траты за 7 дн.:</b> {spent_week:.0f} ₽"
        if cat_alerts:
            fin_line += " · лимиты: " + html.escape(", ".join(cat_alerts))
        lines.append(fin_line)

    # 1 короткий вывод фокуса на следующую неделю
    hints: List[str] = []
    if sleep_debt >= 2:
        hints.append("выровнять отбой на 20–30 мин раньше")
    if not student and meal_days >= 2 and target_protein > 0 and protein_hit_days < max(1, meal_days // 2):
        hints.append("добирать белок в обед/завтрак")
    if agent_total > 0 and agent_done * 2 >= agent_total:
        hints.append("отличный темп по блокам — закрепи его без перегруза")
    if not hints:
        hints.append("выбери 1 ключевой приоритет на понедельник и начни с 15-мин слота")
    lines.append(f"\n💡 <b>Фокус на новую неделю:</b> {html.escape('; '.join(hints[:2]))}.")

    return {
        "ok": True,
        "week_key": week_key,
        "period": {"start": start_date, "end": local_today},
        "metrics": {
            "tasks_done": tasks_done,
            "tasks_total": tasks_total,
            "agent_done": agent_done,
            "agent_total": agent_total,
            "bedtime_ok_days": bed_ok,
            "sleep_streak": sleep_streak,
            "sleep_debt": sleep_debt,
            "karma_score": karma_score,
            "meal_days": meal_days,
            "avg_kcal": avg_kcal,
            "avg_protein_g": avg_protein,
            "latest_weight_kg": latest_weight,
            "spent_week": spent_week if not student else None,
        },
        "text_html": "\n".join(lines),
    }
