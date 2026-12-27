"""Ситуативные советы HiDL под реальный контекст дня и режим кармы."""

from __future__ import annotations

import datetime
import html
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from llm_client import LLMClient, client as default_llm_client
from services import coach_knowledge, context_builder, pulse_service
from utils.profile import TOGGLEABLE_PULSE_SLOTS, get_disabled_pulse_slots, is_module_enabled, is_student_mode
from utils.rows import rows_to_dicts
from utils.time import local_date_str, utc_now

ADVICE_PATH = Path(__file__).resolve().parents[1] / "data" / "knowledge" / "situational_advice.json"
_CACHE: List[Dict[str, Any]] = []
_RECENT_SHOWN_ADVICE: Dict[int, List[str]] = {}
_RECENT_SHOWN_LIMIT = 6


def clear_recent_advice_history(user_id: Optional[int] = None) -> None:
    """Сбросить память недавно показанных карточек советов (для тестов/перезапуска)."""
    if user_id is None:
        _RECENT_SHOWN_ADVICE.clear()
    else:
        _RECENT_SHOWN_ADVICE.pop(int(user_id), None)


def _record_shown_card(user_id: int, card_id: str) -> None:
    cid = str(card_id or "").strip()
    if not cid:
        return
    hist = [x for x in _RECENT_SHOWN_ADVICE.get(int(user_id), []) if x != cid]
    hist.append(cid)
    _RECENT_SHOWN_ADVICE[int(user_id)] = hist[-_RECENT_SHOWN_LIMIT:]

_BUILTIN_PROACTIVE_CARDS: List[Dict[str, Any]] = [
    {
        "id": "expired_pantry_1",
        "situation": "expired_pantry",
        "title": "Ревизия просрочки в холодильнике",
        "advice": (
            "В холодильнике накопились продукты с истёкшим сроком — они сбивают подбор блюд и создают фоновый беспорядок."
        ),
        "micro_step": "Открой Холодильник → «🧹 Просрочка» и за 1 минуту убери всё, что уже испортилось.",
        "tone_variants": {
            "warm": "Продукты портятся у всех — спокойно освободим полку за минуту без чувства вины.",
            "firm": "Хватит держать просрочку в холодильнике: проверь сроки и выкинь испорченное прямо сейчас.",
        },
    },
    {
        "id": "stale_meal_plan_1",
        "situation": "stale_meal_plan",
        "title": "Пора обновить меню на дни",
        "advice": (
            "Прошлое меню уже осталось позади — когда нет свежего плана на пару дней вперёд, вечером труднее выбрать еду без лишних трат."
        ),
        "micro_step": "Нажми «🍽 Меню на 3 дня» и собери простой план из свежих продуктов дома.",
        "tone_variants": {
            "warm": "Пара минут на простое меню на 2–3 дня вперёд сразу снимет вечерний вопрос «что поесть».",
            "firm": "Старое меню уже неактуально. Обнови план на ближайшие 3 дня, чтобы не срываться на случайные доставки.",
        },
    },
    {
        "id": "ignored_pulse_slot_1",
        "situation": "ignored_pulse_slot",
        "title": "Слот Пульса не попадает в твой график",
        "advice": (
            "Один из слотов Пульса стабильно пропускается в последние дни — похоже, он не подходит под твой ритм и только создаёт лишний шум."
        ),
        "micro_step": "Отключи неподходящий слот в «🌙 Сон → ⚙️ Слоты дня» или напиши мне в чат (например: «не обедаю»).",
        "tone_variants": {
            "warm": "Пульс должен помогать, а не дёргать впустую — смело отключи слот, который тебе не нужен.",
            "firm": "Не копи пустые пропуски: либо перенеси время слота под себя, либо отключи его прямо сейчас.",
        },
    },
]


def load_situational_advice() -> List[Dict[str, Any]]:
    """Загрузить карточки ситуативных советов с кэшем в памяти."""
    global _CACHE
    if _CACHE:
        return _CACHE
    try:
        data = json.loads(ADVICE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, list):
            _CACHE = [dict(x) for x in data if isinstance(x, dict)]
    except Exception:
        _CACHE = []
    return _CACHE


def _count_expired_pantry(snapshot: Dict[str, Any]) -> int:
    if snapshot.get("expired_pantry_count") is not None:
        try:
            return max(0, int(snapshot.get("expired_pantry_count") or 0))
        except Exception:
            pass
    explicit_items = snapshot.get("expired_pantry_items")
    if isinstance(explicit_items, list):
        return len(explicit_items)
    local_date = str(snapshot.get("local_date") or "").strip()[:10]
    if not local_date:
        return 0
    cnt = 0
    for item in snapshot.get("pantry_items") or []:
        exp = str(item.get("expires_at") or "").strip()[:10]
        if exp and len(exp) == 10 and exp < local_date:
            cnt += 1
    return cnt


def _has_stale_meal_plan(snapshot: Dict[str, Any]) -> bool:
    if snapshot.get("stale_meal_plan"):
        return True
    if snapshot.get("meal_plan_today"):
        return False
    local_date = str(snapshot.get("local_date") or "").strip()[:10]
    if not local_date:
        return False
    latest = str(
        snapshot.get("latest_meal_plan_date") or snapshot.get("last_meal_plan_date") or ""
    ).strip()[:10]
    if latest and len(latest) == 10 and latest < local_date:
        return True
    plans = snapshot.get("meal_plans")
    if isinstance(plans, list) and plans:
        dates = [
            str(m.get("plan_date") or "").strip()[:10]
            for m in plans
            if isinstance(m, dict)
            and m.get("plan_date")
            and str(m.get("status") or "planned") in {"planned", "expired"}
        ]
        if dates and max(dates) < local_date:
            return True
    return False


def _extract_ignored_pulse_slot(snapshot: Dict[str, Any]) -> Optional[Tuple[str, int]]:
    student = bool(snapshot.get("student_mode"))
    food_slots = {"breakfast", "lunch", "dinner"}

    def _allowed(sk: str) -> bool:
        k = str(sk or "").strip().lower()
        if not k or k not in TOGGLEABLE_PULSE_SLOTS:
            return False
        if student and k in food_slots:
            return False
        return True

    direct = str(snapshot.get("most_ignored_slot") or "").strip().lower()
    if _allowed(direct):
        cnt = int(snapshot.get("most_ignored_count") or 3)
        if cnt >= 3:
            return direct, cnt

    for key in ("ignored_pulse_slots", "repeated_ignored_slots", "pulse_slot_misses"):
        val = snapshot.get(key)
        if isinstance(val, dict):
            best_slot = None
            best_cnt = 0
            for sk, raw_cnt in val.items():
                if not _allowed(str(sk)):
                    continue
                c = int(raw_cnt or 0)
                if c >= 3 and c > best_cnt:
                    best_slot = str(sk).strip().lower()
                    best_cnt = c
            if best_slot:
                return best_slot, best_cnt
        elif isinstance(val, (list, tuple, set)):
            for sk in val:
                if _allowed(str(sk)):
                    return str(sk).strip().lower(), 3
    return None


def detect_situations(snapshot: Dict[str, Any], user_text: str = "") -> List[str]:
    """Определить приоритетные жизненные ситуации по тексту запроса и снимку дня."""
    ranked: List[str] = []
    txt = (user_text or "").strip().lower()

    def add(key: str) -> None:
        if key and key not in ranked:
            ranked.append(key)

    # 1. Явные сигналы из сообщения пользователя
    if any(k in txt for k in ("не могу уснуть", "бессон", "залип", "не сплю", "спать")):
        add("late_night")
        add("sleep_debt")
    if any(k in txt for k in ("проснуть", "не могу встать", "будильник", "сонный")):
        add("cant_wake_up")
    if any(k in txt for k in ("просроч", "испортил", "тухл", "ревизи")):
        add("expired_pantry")
    if any(k in txt for k in ("старое меню", "обновить меню", "меню устарел")):
        add("stale_meal_plan")
    if any(k in txt for k in ("не ел", "голод", "хочу есть", "поесть", "завтрак", "обед", "ужин")):
        add("skipped_meal")
    if any(k in txt for k in ("готовить", "готовка", "нечего есть", "холодильник пуст")):
        add("no_energy_cook")
        add("empty_fridge")
    if any(k in txt for k in ("много дел", "завал", "не успеваю", "перегруж", "хвост")):
        add("overwhelmed_tasks")
    if any(k in txt for k in ("лень", "прокрастин", "не могу начать", "откладыва", "туплю")):
        add("procrastination")
    if any(k in txt for k in ("трево", "паник", "стресс", "тяжело", "выгор", "устал", "нет сил")):
        add("anxious")
        add("no_energy_cook")
    if any(k in txt for k in ("бардак", "грязно", "уборк", "посуд")):
        add("messy_home")
    if any(k in txt for k in ("денег", "трат", "бюджет", "доставк")):
        add("budget_stress")

    # 2. Живые сигналы из снимка дня пользователя
    hour = int(snapshot.get("local_hour") or 12)
    mins_to_sleep = int(snapshot.get("minutes_to_sleep") or 300)
    state = snapshot.get("karma_state") or {}
    score = int(snapshot.get("karma_score") if snapshot.get("karma_score") is not None else 70)
    slot_st = snapshot.get("slot_status") or {}
    patterns = set(snapshot.get("patterns") or [])
    pantry_count = len(snapshot.get("pantry_items") or [])
    pending_count = len(snapshot.get("pending_tasks") or [])
    student = bool(snapshot.get("student_mode"))
    mod_kitchen = bool(snapshot.get("mod_kitchen", True))
    expired_count = _count_expired_pantry(snapshot) if (not student and mod_kitchen) else 0
    stale_menu = _has_stale_meal_plan(snapshot) if (not student and mod_kitchen) else False
    ignored_slot_info = _extract_ignored_pulse_slot(snapshot)

    if mins_to_sleep <= 0 or hour >= 23 or hour < 4 or snapshot.get("sleep_confirmed"):
        add("late_night")
    if int(state.get("sleep_debt") or 0) >= 2 or "late_night_drift" in patterns:
        add("sleep_debt")
    if 0 <= mins_to_sleep <= 75:
        add("evening_winddown")
    if 5 <= hour <= 9:
        if slot_st.get("wake") != "done":
            add("cant_wake_up")
        add("morning_start")
    if (hour >= 14 and slot_st.get("lunch") not in {"done"}) or int(state.get("food_debt") or 0) >= 2:
        add("skipped_meal")
    if pantry_count <= 1 and expired_count == 0:
        add("empty_fridge")
    if pending_count >= 4:
        add("overwhelmed_tasks")
    if score < 25:
        add("strict_recovery")
        add("low_karma")
    elif score < 50:
        add("low_karma")
    if expired_count > 3:
        add("expired_pantry")
    if stale_menu:
        add("stale_meal_plan")
    if ignored_slot_info is not None:
        add("ignored_pulse_slot")
    if score >= 80:
        add("high_streak")
    if 14 <= hour <= 17:
        add("afternoon_slump")
    if hour >= 18:
        add("no_energy_cook")
        add("evening_winddown")

    # Гарантированный fallback по времени суток
    if not ranked:
        if hour < 12:
            add("morning_start")
        elif hour < 18:
            add("afternoon_slump")
        else:
            add("evening_winddown")
    return ranked


def pick_situational_advice(
    snapshot: Dict[str, Any],
    user_text: str = "",
    *,
    exclude_ids: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """Подобрать карточку совета под приоритетную ситуацию и текущий режим кармы."""
    cards = [*load_situational_advice(), *_BUILTIN_PROACTIVE_CARDS]
    if not cards:
        return {
            "id": "fallback",
            "situation": "general",
            "title": "Один спокойный шаг",
            "advice": "Не нужно решать всё сразу — начни с воды и одного понятного действия на 5 минут.",
            "micro_step": "Выпей стакан воды и закрой один мелкий пункт на сегодня.",
            "selected_tone_text": "Двигайся спокойно и шаг за шагом.",
        }

    excluded = exclude_ids or set()
    situations = detect_situations(snapshot, user_text)
    mode_code = str((snapshot.get("karma_mode") or {}).get("code") or "care")
    tone_key = "firm" if mode_code in {"strict", "alarm"} else "warm"

    chosen: Optional[Dict[str, Any]] = None
    for sit in situations:
        matching = [c for c in cards if c.get("situation") == sit and c.get("id") not in excluded]
        if matching:
            chosen = matching[0]
            break
    if chosen is None:
        fresh = [c for c in cards if c.get("id") not in excluded]
        chosen = fresh[0] if fresh else cards[0]

    out = dict(chosen)
    if out.get("situation") == "expired_pantry":
        exp_cnt = _count_expired_pantry(snapshot)
        if exp_cnt > 0:
            out["advice"] = (
                f"В холодильнике уже {exp_cnt} поз. с истёкшим сроком — они сбивают подбор блюд и меню. "
                "Лучше спокойно разобрать их сейчас за минуту."
            )
    elif out.get("situation") == "ignored_pulse_slot":
        slot_info = _extract_ignored_pulse_slot(snapshot)
        if slot_info is not None:
            sk, miss_cnt = slot_info
            slot_title = pulse_service.SLOT_TITLES.get(sk, sk)
            out["title"] = f"Слот «{slot_title}» часто пропускается"
            out["advice"] = (
                f"За последние 7 дней слот «{slot_title}» пропущен {miss_cnt} раз — "
                "похоже, он не подходит под твой график и только создаёт лишний шум."
            )
            out["micro_step"] = (
                f"Отключи слот «{slot_title}» в «🌙 Сон → ⚙️ Слоты дня» или напиши мне в чат."
            )

    variants = out.get("tone_variants") or {}
    out["selected_tone_text"] = str(variants.get(tone_key) or variants.get("warm") or "")
    out["tone_variant_key"] = tone_key
    return out


async def _enrich_snapshot_proactive_signals(
    db,
    user: Dict[str, Any],
    snapshot: Dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> None:
    """Дополнить снимок дня сигналами просрочки холодильника, старого меню и пропусков Пульса."""
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    now = now_utc or utc_now()
    local_today = str(snapshot.get("local_date") or local_date_str(now, tz))
    student = bool(snapshot.get("student_mode") or is_student_mode(user))
    mod_kitchen = bool(snapshot.get("mod_kitchen", is_module_enabled(user, "kitchen")))

    if "expired_pantry_count" not in snapshot:
        snapshot["expired_pantry_count"] = _count_expired_pantry(snapshot) if (not student and mod_kitchen) else 0

    if not student and mod_kitchen and "latest_meal_plan_date" not in snapshot and not snapshot.get("meal_plan_today"):
        try:
            cur_mp = await db.execute(
                """
                SELECT MAX(plan_date) AS max_d
                FROM meal_plans
                WHERE user_id = ? AND status IN ('planned', 'expired')
                """,
                (uid,),
            )
            row_mp = await cur_mp.fetchone()
            max_d = str(row_mp["max_d"] or "").strip()[:10] if row_mp else ""
            if max_d:
                snapshot["latest_meal_plan_date"] = max_d
        except Exception:
            pass

    if "ignored_pulse_slots" not in snapshot and "most_ignored_slot" not in snapshot:
        try:
            d_today = datetime.date.fromisoformat(local_today)
            since_7d = (d_today - datetime.timedelta(days=6)).isoformat()
            cur_chk = await db.execute(
                """
                SELECT slot_key, status
                FROM pulse_checkins
                WHERE user_id = ? AND local_date >= ? AND local_date <= ?
                """,
                (uid, since_7d, local_today),
            )
            chk_rows = rows_to_dicts(await cur_chk.fetchall())
            disabled = get_disabled_pulse_slots(user)
            food_slots = {"breakfast", "lunch", "dinner"}
            miss_counts: Counter[str] = Counter()
            for r in chk_rows:
                sk = str(r.get("slot_key") or "").strip().lower()
                if not sk or sk not in TOGGLEABLE_PULSE_SLOTS or sk in disabled:
                    continue
                if student and sk in food_slots:
                    continue
                if str(r.get("status") or "") in {"ignored", "skipped"}:
                    miss_counts[sk] += 1
            repeated = {sk: cnt for sk, cnt in miss_counts.items() if cnt >= 3}
            snapshot["ignored_pulse_slots"] = repeated
            if repeated:
                top_slot, top_cnt = max(repeated.items(), key=lambda pair: pair[1])
                snapshot["most_ignored_slot"] = top_slot
                snapshot["most_ignored_count"] = top_cnt
        except Exception:
            pass


def format_advice_card_html(snapshot: Dict[str, Any], card: Dict[str, Any]) -> str:
    """Собрать структурированный HTML-совет с привязкой к текущему дню."""
    mode = snapshot.get("karma_mode") or {"emoji": "🙂", "label": "Спокойная забота"}
    score = int(snapshot.get("karma_score") or 70)
    pending_count = len(snapshot.get("pending_tasks") or [])
    mins_left = int(snapshot.get("minutes_to_sleep") or 0)
    time_line = f"{snapshot.get('local_time')} · до отбоя " + (
        f"{mins_left} мин" if mins_left >= 0 else f"уже +{abs(mins_left)} мин сверх графика"
    )

    lines = [
        f"💡 <b>{html.escape(str(card.get('title') or 'Совет сейчас'))}</b>",
        f"<i>{mode['emoji']} Карма {score}/100 ({html.escape(str(mode.get('label')))}) · {html.escape(time_line)} · задач: {pending_count}</i>",
        "",
        html.escape(str(card.get("selected_tone_text") or "")),
        html.escape(str(card.get("advice") or "")),
        "",
        f"🎯 <b>Микро-шаг прямо сейчас:</b> {html.escape(str(card.get('micro_step') or ''))}",
    ]
    return "\n".join(line for line in lines if line is not None).strip()


def _llm_text_to_safe_html(text: str) -> str:
    """Конвертировать ответ LLM (с возможным Markdown) в безопасный Telegram HTML."""
    escaped = html.escape(str(text or "").strip())
    lines: List[str] = []
    for raw_line in escaped.splitlines():
        line = re.sub(r"^#{1,3}\s+(.+)$", r"<b>\1</b>", raw_line)
        line = re.sub(r"^\*\s+", "• ", line)
        lines.append(line)
    out = "\n".join(lines)
    out = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", out)
    out = re.sub(r"__(.+?)__", r"<b>\1</b>", out)
    out = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", out)
    return out


async def build_situational_advice_reply(
    db,
    user: Dict[str, Any],
    user_text: str = "",
    *,
    reply_context: str = "",
    recent_context: Optional[list[dict[str, Any]]] = None,
    llm_client_instance: Optional[LLMClient] = None,
    exclude_ids: Optional[Set[str]] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Сформировать живой ситуативный совет (LLM с контекстом дня и сутью карточки или карточка с ротацией)."""
    uid = int(user["id"])
    snapshot = await context_builder.build_user_day_snapshot(db, user, now_utc=now_utc)
    await _enrich_snapshot_proactive_signals(db, user, snapshot, now_utc=now_utc)

    combined_exclude: Set[str] = set(exclude_ids or set()) | set(_RECENT_SHOWN_ADVICE.get(uid, []))
    card = pick_situational_advice(snapshot, user_text, exclude_ids=combined_exclude)
    top_sits = detect_situations(snapshot, user_text)
    if (
        top_sits
        and card.get("situation") != top_sits[0]
        and combined_exclude
    ):
        # Если все карточки приоритетной ситуации уже показывались недавно —
        # не проваливаемся в нерелевантную, а переиспользуем свежайшую для приоритетной ситуации.
        fallback_card = pick_situational_advice(snapshot, user_text, exclude_ids=exclude_ids)
        if fallback_card.get("situation") == top_sits[0]:
            card = fallback_card
    _record_shown_card(uid, str(card.get("id") or ""))

    clean_req = (user_text or "").strip()
    has_followup_ctx = bool(str(reply_context or "").strip() or (recent_context and len(recent_context) > 0))
    min_len = 2 if has_followup_ctx else 8
    is_rich_user_question = bool(
        clean_req
        and len(clean_req) >= min_len
        and clean_req.lower() not in {"/advice", "совет", "дай совет", "ещё совет", "more"}
    )
    client = llm_client_instance or default_llm_client
    use_llm_for_advice = bool(client.is_configured()) and (
        is_rich_user_question or clean_req.lower() in {"/advice", "совет", "дай совет", "ещё совет", "more", ""}
    )
    if use_llm_for_advice:
        ctx_block = context_builder.format_context_for_llm(snapshot)
        proactive_notes: List[str] = []
        exp_cnt = int(snapshot.get("expired_pantry_count") or 0)
        if exp_cnt > 3:
            proactive_notes.append(f"В холодильнике накопилась просрочка: {exp_cnt} поз.")
        if _has_stale_meal_plan(snapshot):
            proactive_notes.append(
                f"Последнее запланированное меню устарело ({snapshot.get('latest_meal_plan_date')})."
            )
        slot_info = _extract_ignored_pulse_slot(snapshot)
        if slot_info is not None:
            sk, miss_cnt = slot_info
            slot_title = pulse_service.SLOT_TITLES.get(sk, sk)
            proactive_notes.append(
                f"Слот Пульса «{slot_title}» пропущен {miss_cnt} раз за 7 дней (можно предложить отключить)."
            )
        proactive_block = (
            "Дополнительные сигналы среды:\n- " + "\n- ".join(proactive_notes) + "\n\n"
            if proactive_notes
            else ""
        )
        principles = coach_knowledge.select_coach_principles(snapshot, clean_req, limit=2)
        coach_block = coach_knowledge.format_coach_knowledge_for_llm(principles)
        sys_prompt = (
            "Ты — HiDL, тёплая, живая и практичная личная спутница. Говори по-русски в женском роде, просто и тепло, "
            "без канцелярита, нотаций, чувства вины и шаблонных мотивационных лозунгов (без Markdown ** и ##). "
            "Ответь в 3–5 коротких живых предложениях: учти реальный снимок дня и недавние записи дневника пользователя, "
            "перескажи практическую суть опорной карточки своими словами и дай 1 простой выполнимый шаг (если уместно — добавь 1 конкретный вопрос). "
            "Если спрашивают про КБЖУ, дефицит, TDEE, вес или жир — объясняй на реальных цифрах из снимка дня. "
            "Не ставь диагнозов и не пугай врачом из-за обычной усталости. Не выдумывай несуществующие события или рецепты."
        )
        reply_ctx_clean = str(reply_context or "").strip()[:400]
        hist_lines: List[str] = []
        if recent_context:
            for turn in recent_context[-4:]:
                if turn.get("is_reply_context"):
                    continue
                role_lbl = "Пользователь" if turn.get("role") == "user" else "HiDL"
                t_txt = re.sub(r"\s+", " ", str(turn.get("text") or "").strip())
                if t_txt:
                    hist_lines.append(f"- {role_lbl}: {t_txt[:220]}")
        hist_block = ("Недавний диалог:\n" + "\n".join(hist_lines) + "\n\n") if hist_lines else ""
        card_essence = (
            f"Опорное знание (адаптируй своими словами, НЕ копируй дословно):\n"
            f"- Тема: {card.get('title') or ''}\n"
            f"- Суть: {card.get('advice') or ''}\n"
            f"- Практический шаг: {card.get('micro_step') or ''}"
        )
        usr_prompt = (
            f"{ctx_block}\n\n"
            + proactive_block
            + (f"{coach_block}\n\n" if coach_block else "")
            + hist_block
            + (f"Сообщение, на которое отвечает пользователь:\n{reply_ctx_clean}\n\n" if reply_ctx_clean else "")
            + f"{card_essence}\n\n"
            f"Запрос пользователя:\n{clean_req or 'Подскажи что-нибудь живое и полезное прямо сейчас.'}"
        )
        res = await client.complete_text(sys_prompt, usr_prompt, temperature=0.4, max_tokens=400)
        if res.ok and res.text.strip():
            mode = snapshot["karma_mode"]
            header = f"💡 <b>Совет HiDL</b> ({mode['emoji']} {snapshot['karma_score']}/100)\n\n"
            return header + _llm_text_to_safe_html(res.text), {"card": card, "snapshot": snapshot, "used_llm": True}

    return format_advice_card_html(snapshot, card), {"card": card, "snapshot": snapshot, "used_llm": False}
