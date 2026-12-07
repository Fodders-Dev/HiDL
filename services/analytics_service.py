"""Аналитика удержания, DAU/WAU, D2/D7-когорт и использования модулей HiDL (read-only)."""

from __future__ import annotations

import datetime
import html
from typing import Any, Dict, List, Optional

import aiosqlite

from utils.profile import ALL_MODULES, MODULE_META, get_enabled_modules, is_karma_enabled, is_student_mode
from utils.time import local_date_str, utc_now


async def _collect_user_activity_dates(conn: aiosqlite.Connection) -> Dict[int, set[str]]:
    """Собрать множество дат YYYY-MM-DD активности по каждому user_id."""
    activity: Dict[int, set[str]] = {}
    queries = (
        "SELECT user_id, substr(updated_at, 1, 10) AS d FROM day_plan_items WHERE done = 1",
        "SELECT user_id, substr(created_at, 1, 10) AS d FROM day_plan_items",
        "SELECT user_id, plan_date AS d FROM agent_day_blocks WHERE status IN ('in_progress', 'done')",
        "SELECT user_id, entry_date AS d FROM journal_entries WHERE is_deleted = 0",
        "SELECT user_id, local_date AS d FROM meal_logs",
        "SELECT user_id, local_date AS d FROM pulse_checkins WHERE status = 'done'",
        "SELECT user_id, substr(updated_at, 1, 10) AS d FROM pantry_items WHERE is_active = 1",
    )
    for sql in queries:
        try:
            cur = await conn.execute(sql)
            rows = await cur.fetchall()
        except Exception:
            continue
        for row in rows:
            uid = int(row["user_id"])
            d_str = str(row["d"] or "").strip()[:10]
            if len(d_str) == 10 and d_str[4] == "-" and d_str[7] == "-":
                activity.setdefault(uid, set()).add(d_str)
    return activity


async def build_retention_report(
    conn: aiosqlite.Connection,
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Собрать read-only отчёт по пользователям, удержанию D2/D7 и модулям."""
    now = now_utc or utc_now()
    today_utc = now.date()
    d7_start = (today_utc - datetime.timedelta(days=6)).isoformat()
    d30_start = (today_utc - datetime.timedelta(days=29)).isoformat()

    users_cur = await conn.execute("SELECT * FROM users ORDER BY id")
    users = [dict(r) for r in await users_cur.fetchall()]
    profiles_cur = await conn.execute("SELECT user_id, schedule_style FROM agent_profiles")
    styles_by_uid = {int(r["user_id"]): str(r["schedule_style"] or "timeline") for r in await profiles_cur.fetchall()}
    activity_map = await _collect_user_activity_dates(conn)

    total_users = len(users)
    adults = 0
    students = 0
    new_7d = 0
    new_30d = 0
    dau = 0
    wau = 0
    d2_eligible = 0
    d2_retained = 0
    d7_eligible = 0
    d7_retained = 0
    module_counts: Dict[str, int] = {m: 0 for m in ALL_MODULES}
    karma_on_cnt = 0
    karma_off_cnt = 0
    compact_cnt = 0
    anchors_cnt = 0
    timeline_cnt = 0

    for u in users:
        uid = int(u["id"])
        tz = str(u.get("timezone") or "UTC")
        user_today = local_date_str(now, tz)
        user_w_start = (datetime.date.fromisoformat(user_today) - datetime.timedelta(days=6)).isoformat()
        created_str = str(u.get("created_at") or "").strip()[:10]

        if is_student_mode(u):
            students += 1
        else:
            adults += 1
        if len(created_str) == 10 and created_str >= d7_start:
            new_7d += 1
        if len(created_str) == 10 and created_str >= d30_start:
            new_30d += 1

        act_dates = activity_map.get(uid, set())
        if user_today in act_dates:
            dau += 1
        if any(d >= user_w_start and d <= user_today for d in act_dates):
            wau += 1

        if len(created_str) == 10:
            try:
                c_date = datetime.date.fromisoformat(created_str)
                age_days = (today_utc - c_date).days
                if age_days >= 1:
                    d2_eligible += 1
                    d2_cutoff = (c_date + datetime.timedelta(days=1)).isoformat()
                    if any(d >= d2_cutoff for d in act_dates):
                        d2_retained += 1
                if age_days >= 6:
                    d7_eligible += 1
                    d7_cutoff = (c_date + datetime.timedelta(days=6)).isoformat()
                    if any(d >= d7_cutoff for d in act_dates):
                        d7_retained += 1
            except Exception:
                pass

        for m in get_enabled_modules(u):
            if m in module_counts:
                module_counts[m] += 1
        if is_karma_enabled(u):
            karma_on_cnt += 1
        else:
            karma_off_cnt += 1
        if int(u.get("today_compact") or 0):
            compact_cnt += 1
        if styles_by_uid.get(uid, "timeline") == "anchors":
            anchors_cnt += 1
        else:
            timeline_cnt += 1

    vol_queries = {
        "journal_7d": ("SELECT COUNT(*) FROM journal_entries WHERE is_deleted = 0 AND entry_date >= ?", (d7_start,)),
        "tasks_done_7d": ("SELECT COUNT(*) FROM day_plan_items WHERE done = 1 AND substr(updated_at, 1, 10) >= ?", (d7_start,)),
        "blocks_done_7d": ("SELECT COUNT(*) FROM agent_day_blocks WHERE status = 'done' AND plan_date >= ?", (d7_start,)),
        "meals_7d": ("SELECT COUNT(*) FROM meal_logs WHERE local_date >= ?", (d7_start,)),
        "pantry_updated_7d": ("SELECT COUNT(*) FROM pantry_items WHERE is_active = 1 AND substr(updated_at, 1, 10) >= ?", (d7_start,)),
        "vault_wardrobe_7d": (
            "SELECT (SELECT COUNT(*) FROM life_vault_items WHERE substr(created_at, 1, 10) >= ?) + "
            "(SELECT COUNT(*) FROM wardrobe_items WHERE substr(created_at, 1, 10) >= ?)",
            (d7_start, d7_start),
        ),
    }
    volume: Dict[str, int] = {}
    for key, (sql, params) in vol_queries.items():
        try:
            row = await (await conn.execute(sql, params)).fetchone()
            volume[key] = int(row[0] or 0) if row else 0
        except Exception:
            volume[key] = 0

    return {
        "generated_date": today_utc.isoformat(),
        "total_users": total_users,
        "adults": adults,
        "students": students,
        "new_7d": new_7d,
        "new_30d": new_30d,
        "dau": dau,
        "wau": wau,
        "d2_eligible": d2_eligible,
        "d2_retained": d2_retained,
        "d7_eligible": d7_eligible,
        "d7_retained": d7_retained,
        "module_counts": module_counts,
        "karma_on": karma_on_cnt,
        "karma_off": karma_off_cnt,
        "compact_on": compact_cnt,
        "anchors_cnt": anchors_cnt,
        "timeline_cnt": timeline_cnt,
        "volume_7d": volume,
    }


def _pct(part: int, whole: int) -> str:
    if whole <= 0:
        return "0%"
    return f"{round(100 * part / whole)}%"


def format_retention_report(report: Dict[str, Any], *, use_html: bool = True) -> str:
    """Отформатировать отчёт удержания для Telegram (HTML) или CLI (plain text)."""
    b_o, b_c = ("<b>", "</b>") if use_html else ("", "")
    i_o, i_c = ("<i>", "</i>") if use_html else ("", "")
    mod_parts = []
    for m_key in ALL_MODULES:
        icon, title, _ = MODULE_META[m_key]
        cnt = int((report.get("module_counts") or {}).get(m_key, 0))
        mod_parts.append(f"{icon} {html.escape(title) if use_html else title}: {cnt}")

    d2_r, d2_e = int(report["d2_retained"]), int(report["d2_eligible"])
    d7_r, d7_e = int(report["d7_retained"]), int(report["d7_eligible"])
    v = report.get("volume_7d") or {}

    lines = [
        f"📈 {b_o}Аналитика HiDL · {report['generated_date']}{b_c}",
        "",
        f"👥 {b_o}Пользователи:{b_c} всего {report['total_users']} (взр. {report['adults']} / учен. {report['students']})",
        f"• Новые: 7д = {report['new_7d']} · 30д = {report['new_30d']}",
        f"• Активность: DAU = {report['dau']} · WAU = {report['wau']}",
        f"• Удержание D2: {d2_r}/{d2_e} ({_pct(d2_r, d2_e)}) · D7: {d7_r}/{d7_e} ({_pct(d7_r, d7_e)})",
        "",
        f"🧩 {b_o}Режимы и модули:{b_c}",
        "• " + " · ".join(mod_parts),
        f"• Карма вкл/выкл: {report['karma_on']}/{report['karma_off']} · Короткий /today: {report['compact_on']}",
        f"• /agent Якоря / Поминутный: {report['anchors_cnt']}/{report['timeline_cnt']}",
        "",
        f"⚡ {b_o}Объём действий за 7 дней:{b_c}",
        (
            f"• Записей в инбокс/дневник: {v.get('journal_7d', 0)} · "
            f"Закрытых дел: {v.get('tasks_done_7d', 0)} · "
            f"Блоков дня: {v.get('blocks_done_7d', 0)}"
        ),
        (
            f"• Приёмов пищи: {v.get('meals_7d', 0)} · "
            f"Обновлений холодильника: {v.get('pantry_updated_7d', 0)} · "
            f"Память/гардероб: {v.get('vault_wardrobe_7d', 0)}"
        ),
        f"{i_o}Источник: read-only SQLite.{i_c}",
    ]
    return "\n".join(lines)
