"""Еженедельный дайджест HiDL (итоги 7 дней: реальные победы, трения режима, КБЖУ, быт и фокус следующей недели)."""

from __future__ import annotations

import datetime
import html
import json
import re
from collections import Counter
from typing import Any, Dict, List, Optional

from db import repositories as repo
from llm_client import LLMClient, client as default_llm_client
from services import antiparalysis_service, context_builder, day_agent_service, fitness_nutrition, pulse_service
from utils.profile import TOGGLEABLE_PULSE_SLOTS, get_disabled_pulse_slots, is_karma_enabled, is_module_enabled, is_student_mode
from utils.rows import row_to_dict, rows_to_dicts
from utils.time import format_date_display, local_date_str, utc_now


async def _synthesize_weekly_insights_llm(
    client: LLMClient,
    facts: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Синтезировать живые инсайты недели через LLM с жёсткой проверкой JSON-структуры."""
    if not client.is_configured():
        return None
    sys_prompt = (
        "Ты — HiDL, живая и тёплая личная спутница пользователя. Подведи итоги недели по реальным фактам и записям из дневника.\n"
        "Правила:\n"
        "1. Опирайся ТОЛЬКО на переданные цифры, названия дел/слотов и фрагменты личного дневника пользователя (facts.journal_snippets). Ничего не выдумывай.\n"
        "2. Никакой канцелярщины, упрёков, врачебных отписок на обычную усталость или пафоса. Если неделя была тихой или тяжёлой — поддержи по-человечески.\n"
        "3. Если в facts.journal_snippets есть живые переживания, победы или мысли — бережно отрази их смысл в резюме, не переписывая дословно.\n"
        "4. Если в facts.most_ignored_slot есть проблемный слот — предложи прямо: можно отключить его или подправить время.\n"
        "5. Верни СТРОГО JSON без Markdown:\n"
        '{"headline":"1 живая тёплая фраза-резюме недели","wins":["1-2 конкретных плюса недели"],"friction":["0-2 главных трения без нотаций"],"next_week":["1-2 практичных шага на следующую неделю"]}'
    )
    user_prompt = json.dumps(facts, ensure_ascii=False)
    try:
        res = await client.complete_json(sys_prompt, user_prompt, temperature=0.35, max_tokens=450, timeout_sec=6.0)
    except Exception:
        return None
    if not res.ok or not isinstance(res.data, dict):
        return None
    data = res.data
    headline = str(data.get("headline") or "").strip()[:220]
    wins = [str(x).strip()[:180] for x in (data.get("wins") or []) if str(x or "").strip()][:3]
    friction = [str(x).strip()[:180] for x in (data.get("friction") or []) if str(x or "").strip()][:2]
    next_week = [str(x).strip()[:180] for x in (data.get("next_week") or []) if str(x or "").strip()][:2]
    if not headline and not wins and not next_week:
        return None
    return {
        "headline": headline,
        "wins": wins,
        "friction": friction,
        "next_week": next_week,
    }


async def build_weekly_review(
    db,
    user: Dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
    use_llm: bool = True,
    llm_client_instance: Optional[LLMClient] = None,
) -> Dict[str, Any]:
    """Собрать структурированную 7-дневную сводку показателей, побед и трений пользователя."""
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
    mod_kitchen = (not student) and is_module_enabled(user, "kitchen")
    mod_family = (not student) and is_module_enabled(user, "family")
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

    # 3. Задачи, висяки и блоки дня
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

    cur_done_titles = await db.execute(
        """
        SELECT DISTINCT dpi.title
        FROM day_plans dp
        JOIN day_plan_items dpi ON dpi.plan_id = dp.id
        WHERE dp.user_id = ? AND dpi.done = 1
          AND (dp.plan_date >= ? OR substr(dpi.updated_at, 1, 10) >= ?)
        ORDER BY dpi.updated_at DESC
        LIMIT 5
        """,
        (uid, start_date, start_date),
    )
    done_task_titles = [str(r["title"] or "").strip() for r in await cur_done_titles.fetchall() if str(r["title"] or "").strip()]

    stale_tasks = await antiparalysis_service.find_stale_tasks(db, uid, min_age_days=5, now_utc=now)
    stale_highlights = [
        {"title": str(s.get("title") or ""), "age_days": int(s.get("age_days") or 0)}
        for s in stale_tasks[:3]
    ]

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

    # 3b. Записи дневника/выполненного (строго личные: WHERE user_id = ?)
    cur_j = await db.execute(
        """
        SELECT entry_type, entry_date, title, user_text
        FROM journal_entries
        WHERE user_id = ? AND is_deleted = 0 AND entry_date >= ? AND entry_date <= ?
        ORDER BY id DESC
        LIMIT 12
        """,
        (uid, start_date, local_today),
    )
    j_rows = [row_to_dict(r) for r in await cur_j.fetchall()]
    journal_highlights = [
        f"[{r['entry_type']}] {str(r['title'] or '').strip()}"
        for r in j_rows
        if str(r.get("title") or "").strip()
    ][:5]
    _noise = {"ку", "привет", "прив", "ок", "окей", "спасибо", "спс", "да", "нет", "ага", "угу", "хорошо"}
    journal_snippets: List[Dict[str, str]] = []
    for r in j_rows:
        e_type = str(r.get("entry_type") or "diary").strip().lower()
        raw_txt = re.sub(r"\s+", " ", str(r.get("user_text") or r.get("title") or "").strip())
        if len(raw_txt) < 12 or raw_txt.casefold().strip(" .,!?…:;—-") in _noise:
            continue
        if raw_txt.casefold().startswith("qa "):
            continue
        snippet = raw_txt[:140].rstrip() + ("…" if len(raw_txt) > 140 else "")
        journal_snippets.append(
            {
                "date": str(r.get("entry_date") or "")[:10],
                "type": e_type,
                "text": snippet,
            }
        )
        if len(journal_snippets) >= 6:
            break

    # 4. Финансы, дом, холодильник и семья
    spent_week = 0.0
    cat_alerts: List[str] = []
    home_done_7d = 0
    household_home_done_7d = 0
    stale_pantry_count = 0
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
        cur_home_cnt = await db.execute(
            """
            SELECT COUNT(*) FROM regular_tasks
            WHERE user_id = ? AND is_active = 1 AND last_done_date >= ? AND last_done_date <= ?
            """,
            (uid, start_date, local_today),
        )
        home_done_7d = int((await cur_home_cnt.fetchone())[0] or 0)

    if mod_family and user.get("household_id"):
        hid = int(user["household_id"])
        m_cur = await db.execute("SELECT COUNT(*) FROM users WHERE household_id = ?", (hid,))
        members_cnt = int((await m_cur.fetchone())[0] or 0)
        if members_cnt > 1:
            hh_cur = await db.execute(
                """
                SELECT COUNT(*) FROM regular_tasks
                WHERE household_id = ? AND is_active = 1 AND last_done_date >= ? AND last_done_date <= ?
                """,
                (hid, start_date, local_today),
            )
            household_home_done_7d = int((await hh_cur.fetchone())[0] or 0)

    if mod_kitchen:
        stale_cutoff = (d_today - datetime.timedelta(days=7)).isoformat()
        pantry_rows = rows_to_dicts(await repo.list_pantry_items(db, uid))
        for item in pantry_rows:
            upd = str(item.get("updated_at") or "")[:10]
            exp = str(item.get("expires_at") or "")[:10]
            if (exp and exp <= local_today) or (upd and upd <= stale_cutoff):
                stale_pantry_count += 1

    # 5. Стабильность сна, пульс и трения по слотам
    karma_state = await repo.get_or_create_karma_state(db, uid)
    karma_score = int(karma_state.get("score") or 50)
    sleep_streak = int(karma_state.get("sleep_streak") or 0)
    sleep_debt = int(karma_state.get("sleep_debt") or 0)
    checkins = await repo.list_pulse_checkins_since(db, uid, start_date)
    bed_ok = sum(
        1 for c in checkins if c.get("slot_key") == "bedtime" and c.get("status") == "done"
    )
    disabled_slots = get_disabled_pulse_slots(user)
    food_slots = {"breakfast", "lunch", "dinner"}
    ignored_counts: Counter[str] = Counter()
    for c in checkins:
        sk = str(c.get("slot_key") or "").strip().lower()
        if not sk or sk not in TOGGLEABLE_PULSE_SLOTS or sk in disabled_slots:
            continue
        if student and sk in food_slots:
            continue
        if c.get("status") in {"ignored", "skipped"}:
            ignored_counts[sk] += 1
    most_ignored_slot: Optional[str] = None
    most_ignored_count = 0
    if ignored_counts:
        cand_slot, cand_cnt = ignored_counts.most_common(1)[0]
        if cand_cnt >= 3:
            most_ignored_slot = cand_slot
            most_ignored_count = cand_cnt

    # 6. LLM или детерминированный синтез живых выводов
    llm_insights: Optional[Dict[str, Any]] = None
    has_meaningful_activity = bool(
        tasks_done or agent_done or meal_days or journal_highlights or done_task_titles or len(checkins) >= 3
    )
    if use_llm and has_meaningful_activity:
        client = llm_client_instance or default_llm_client
        facts_payload: Dict[str, Any] = {
            "period": f"{start_date}..{local_today}",
            "tasks_done": tasks_done,
            "tasks_total": tasks_total,
            "done_task_titles": done_task_titles,
            "stale_tasks": stale_highlights,
            "journal_highlights": journal_highlights,
            "journal_snippets": journal_snippets,
            "agent_blocks_done": agent_done,
            "agent_blocks_total": agent_total,
            "bedtime_ok_days": bed_ok,
            "most_ignored_slot": (
                {
                    "slot": most_ignored_slot,
                    "title": pulse_service.SLOT_TITLES.get(most_ignored_slot, most_ignored_slot),
                    "ignored_count": most_ignored_count,
                }
                if most_ignored_slot
                else None
            ),
            "stale_pantry_count": stale_pantry_count if mod_kitchen else 0,
            "home_done_7d": home_done_7d if mod_home else 0,
            "household_home_done_7d": household_home_done_7d if mod_family else 0,
        }
        if mod_wellness:
            facts_payload["meal_days"] = meal_days
            facts_payload["avg_kcal"] = avg_kcal
            facts_payload["target_kcal"] = target_kcal
            facts_payload["avg_protein_g"] = avg_protein
            facts_payload["target_protein_g"] = target_protein
            facts_payload["latest_weight_kg"] = latest_weight
        llm_insights = await _synthesize_weekly_insights_llm(client, facts_payload)

    sub_line = f"<i>Неделя {week_key} · Карма: {karma_score}/100</i>" if karma_on else f"<i>Неделя {week_key} · Спокойный режим</i>"
    lines: List[str] = [
        f"📊 <b>Итоги недели ({format_date_display(start_date)}–{format_date_display(local_today)})</b>",
        sub_line,
    ]
    if llm_insights and llm_insights.get("headline"):
        lines.append(f"\n💬 <i>{html.escape(llm_insights['headline'])}</i>")

    lines.append("")
    lines.append(f"🎯 <b>Дела и «Мой день»:</b> задачи {tasks_done}/{tasks_total} · блоки дня {agent_done}/{agent_total}")
    sleep_tail = f" · долг {sleep_debt} проп." if karma_on else ""
    lines.append(f"🌙 <b>Сон и режим:</b> отбой в срок {bed_ok}/7 · серия сна {sleep_streak}{sleep_tail}")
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
        if home_done_7d > 0:
            lines.append(f"🧹 <b>Дом:</b> закрыто регулярных дел — {home_done_7d}")
    if household_home_done_7d > 0:
        lines.append(f"💞 <b>Наш дом (вместе):</b> закрыто {household_home_done_7d} домашних дел за неделю.")
    if mod_kitchen and stale_pantry_count > 0:
        lines.append(f"🧊 <b>Холодильник:</b> {stale_pantry_count} поз. требуют ревизии (>7 дн. или вышел срок).")

    if llm_insights:
        if llm_insights.get("wins"):
            lines.append("\n🏆 <b>Что получилось:</b>")
            for w in llm_insights["wins"]:
                lines.append(f"• {html.escape(w)}")
        if llm_insights.get("friction"):
            lines.append("\n🔍 <b>Где буксовало:</b>")
            for f_item in llm_insights["friction"]:
                lines.append(f"• {html.escape(f_item)}")
            if most_ignored_slot:
                slot_lbl = pulse_service.SLOT_TITLES.get(most_ignored_slot, most_ignored_slot)
                joined_fr = " ".join(llm_insights["friction"]).casefold()
                if slot_lbl.casefold() not in joined_fr:
                    lines.append(
                        f"• Слот «{html.escape(slot_lbl)}» пропущен {most_ignored_count} раз — "
                        "можно отключить его кнопкой ниже."
                    )
        elif most_ignored_slot:
            slot_lbl = pulse_service.SLOT_TITLES.get(most_ignored_slot, most_ignored_slot)
            lines.append("\n🔍 <b>Где буксовало:</b>")
            lines.append(
                f"• Слот «{html.escape(slot_lbl)}» пропущен {most_ignored_count} раз — "
                "можно отключить его кнопкой ниже."
            )
        next_hints = llm_insights.get("next_week") or []
    else:
        wins: List[str] = []
        if done_task_titles:
            wins.append("закрыто: " + ", ".join(done_task_titles[:3]))
        if agent_done > 0:
            wins.append(f"выполнено {agent_done} блоков дня")
        if meal_days >= 3:
            wins.append(f"питание отмечено {meal_days} дн.")
        if wins:
            lines.append("\n🏆 <b>Что получилось:</b> " + html.escape("; ".join(wins)) + ".")

        frictions: List[str] = []
        if most_ignored_slot:
            slot_lbl = pulse_service.SLOT_TITLES.get(most_ignored_slot, most_ignored_slot)
            frictions.append(
                f"слот «{slot_lbl}» пропущен {most_ignored_count} раз — если он не подходит под твой график, "
                "отключи его в «🌙 Сон → ⚙️ Слоты дня» или напиши мне в чат"
            )
        if stale_highlights:
            top_st = stale_highlights[0]
            frictions.append(f"зависла задача «{top_st['title']}» ({top_st['age_days']} дн.) — разбери или убери в Идеи")
        if frictions:
            lines.append("\n🔍 <b>Где буксовало:</b> " + html.escape("; ".join(frictions)) + ".")

        next_hints = []
        if sleep_debt >= 2 and karma_on:
            next_hints.append("выровнять отбой на 20–30 мин раньше")
        if not student and meal_days >= 2 and target_protein > 0 and protein_hit_days < max(1, meal_days // 2):
            next_hints.append("добирать белок в завтрак или ужин")
        if mod_kitchen and stale_pantry_count > 0:
            next_hints.append("провести 1-мин ревизию холодильника")
        if agent_total > 0 and agent_done * 2 >= agent_total:
            next_hints.append("закрепить темп по блокам без перегруза")
        if not next_hints:
            next_hints.append("выбрать одно спокойное дело на понедельник без перегруза")

    lines.append(f"\n💡 <b>Фокус на новую неделю:</b> {html.escape('; '.join(next_hints[:2]))}.")

    if has_meaningful_activity:
        try:
            await context_builder.refresh_user_portrait_if_needed(
                db,
                user,
                now_utc=now,
                force=True,
                use_llm=bool(use_llm),
                llm_client_instance=llm_client_instance or default_llm_client,
            )
        except Exception:
            pass

    return {
        "ok": True,
        "week_key": week_key,
        "period": {"start": start_date, "end": local_today},
        "has_stale": bool(stale_highlights),
        "mod_kitchen": bool(mod_kitchen),
        "stale_pantry_count": stale_pantry_count,
        "ignored_slot": most_ignored_slot,
        "most_ignored_slot": most_ignored_slot,
        "most_ignored_count": most_ignored_count,
        "used_llm": bool(llm_insights is not None),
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
            "home_done_7d": home_done_7d if mod_home else 0,
            "household_home_done_7d": household_home_done_7d if mod_family else 0,
        },
        "text_html": "\n".join(lines),
    }
