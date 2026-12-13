"""Сервис «Анти-паралич» и «Автопилот контекста» (Wave 4): микро-шаги по фото/висяку и нагрузка дня."""

from __future__ import annotations

import base64
import datetime
from utils.time import utc_now
import re
from typing import Any, Dict, List, Optional

from llm_client import LLMClient, client as default_llm_client
from utils.rows import rows_to_dicts

_ANTI_SYSTEM_PROMPT = """Ты — бережный анти-паралич помощник HiDL.
Посмотри на фото бардака или бытовой поломки (или описание) и разбей задачу на 3–5 самых простых микро-шагов по 2–3 минуты, с которых легко начать прямо сейчас.
Если видна поломка/расходник, добавь 1–2 конкретные детали в shopping_items.
Верни СТРОГО JSON:
{
  "mode": "mess|repair",
  "summary": "коротко что видно (1 фраза)",
  "micro_steps": ["шаг 1 (2-3 мин)", "шаг 2", "шаг 3"],
  "shopping_items": ["опциональная запчасть/расходник"]
}"""


def suggest_unstick_steps(task_title: str) -> List[str]:
    """Сформировать 3 микро-шага по 3 минуты для «вечного висяка» без LLM."""
    low = str(task_title or "").casefold().replace("ё", "е")
    if any(w in low for w in ("убр", "бардак", "шкаф", "стол", "комнат", "дом", "разобра")):
        return [
            "Собрать за 2 минуты явный мусор и пустые кружки.",
            "Сложить вещи в одну стопку на стул/кровать (не раскладывая идеально).",
            "Протереть только одну горизонтальную поверхность — уже станет легче дышать.",
        ]
    if any(w in low for w in ("почин", "ванн", "кран", "слив", "слом", "ламп", "ремонт")):
        return [
            "Сфоткать узел/этикетку крупным планом, чтобы зафиксировать размер/проблему.",
            "Проверить, какая одна деталь/инструмент нужна, и закинуть её в Покупки.",
            "Выделить 5 минут на один пробный шаг — без цели сделать всё сразу.",
        ]
    if any(w in low for w in ("подарок", "поздрав", "купить", "заказ", "позвон", "врач", "оплат")):
        return [
            "Открыть заметку/контакт и за 2 минуты записать 1–2 черновых варианта.",
            "Убрать перфекционизм: отправить короткое сообщение или открыть корзину.",
            "Завершить действие таймером на 5 минут.",
        ]
    return [
        f"Открыть всё, что нужно для «{task_title[:45]}», и ничего не делать 30 секунд.",
        "Сделать только самый первый черновой шаг ровно за 3 минуты.",
        "После 5 минут решить: продолжать или честно перенести в Идеи/выкинуть.",
    ]


def _offline_photo_breakdown(caption: str = "") -> Dict[str, Any]:
    low = str(caption or "").casefold().replace("ё", "е")
    repair = any(w in low for w in ("почин", "слом", "кран", "ванн", "сифон", "ламп", "розетк", "теч", "скрип"))
    if repair:
        return {
            "mode": "repair",
            "summary": "Бытовая поломка / ремонт по шагам",
            "micro_steps": [
                "Перекрыть воду/питание или убедиться, что узел безопасен.",
                "Понять модель/диаметр/тип детали (если нужно — замерить линейкой).",
                "Либо затянуть/прочистить узел за 5 минут, либо добавить нужную деталь в Покупки.",
            ],
            "shopping_items": [],
        }
    return {
        "mode": "mess",
        "summary": "Разбор завала без перегруза",
        "micro_steps": [
            "Убрать за 2 минуты явный мусор и грязную посуду с глаз долой.",
            "Скинуть в одну корзину/коробку то, чему нужно найти место позже.",
            "Расчистить хотя бы 30% стола или угла — и остановиться, если хватит.",
        ],
        "shopping_items": [],
    }


async def analyze_mess_or_repair_photo(
    *,
    image_bytes: Optional[bytes] = None,
    image_mime: str = "image/jpeg",
    caption: str = "",
    llm_client_instance: Optional[LLMClient] = None,
) -> Dict[str, Any]:
    """Разложить фото бардака или поломки на 3–5 микро-шагов и запчасти для покупок."""
    offline = _offline_photo_breakdown(caption)
    client = llm_client_instance or default_llm_client
    if not image_bytes or not client.is_configured():
        return {"ok": True, "used_llm": False, **offline}

    b64 = base64.b64encode(image_bytes).decode("ascii")
    data_url = f"data:{image_mime};base64,{b64}"
    prompt = "Разбей задачу на 3–5 простых микро-шагов по 2–3 минуты."
    if caption.strip():
        prompt += f"\nКомментарий пользователя: {caption.strip()}"
    res = await client.complete_json(
        _ANTI_SYSTEM_PROMPT,
        prompt,
        temperature=0.25,
        max_tokens=500,
        image_data_urls=[data_url],
    )
    if res.ok and isinstance(res.data, dict) and isinstance(res.data.get("micro_steps"), list):
        steps = [str(s).strip() for s in res.data["micro_steps"] if str(s).strip()][:5]
        if steps:
            mode = "repair" if str(res.data.get("mode") or "").lower() == "repair" else "mess"
            shop = [str(x).strip() for x in (res.data.get("shopping_items") or []) if str(x).strip()][:3]
            return {
                "ok": True,
                "used_llm": True,
                "mode": mode,
                "summary": str(res.data.get("summary") or offline["summary"]).strip()[:140],
                "micro_steps": steps,
                "shopping_items": shop,
            }
    return {"ok": True, "used_llm": False, **offline}


def build_calendar_load_hint(calendar_events: List[Dict[str, Any]]) -> str:
    """Подсказка автопилота контекста для /today при перегруженном дне или поздних встречах."""
    if not calendar_events:
        return ""
    timed = [e for e in calendar_events if not e.get("is_all_day")]
    late = [
        e for e in timed
        if str(e.get("start_time") or "") >= "19:00" or str(e.get("end_time") or "") >= "21:00"
    ]
    if late:
        last_ev = sorted(late, key=lambda x: str(x.get("end_time") or x.get("start_time") or ""))[-1]
        end_t = str(last_ev.get("end_time") or last_ev.get("start_time") or "вечера")
        return f"⚡ Плотный вечер (до {end_t}): возьми перекус с собой и не планируй сложную готовку."
    if len(calendar_events) >= 3:
        return f"⚡ Насыщенный день ({len(calendar_events)} событий) — оставь 1–2 главных дела, остальное без чувства вины."
    return ""


async def find_stale_tasks(
    db,
    user_id: int,
    *,
    min_age_days: int = 5,
    now_utc: Optional[datetime.datetime] = None,
) -> List[Dict[str, Any]]:
    """Найти открытые задачи в day_plan_items, которые висят >= min_age_days дней."""
    now = now_utc or utc_now()
    cur = await db.execute(
        """
        SELECT dpi.id, dpi.title, dpi.is_important, dpi.created_at, dp.plan_date
        FROM day_plan_items dpi
        LEFT JOIN day_plans dp ON dp.id = dpi.plan_id
        WHERE dpi.user_id = ? AND COALESCE(dpi.done, 0) = 0
        ORDER BY dpi.id ASC
        """,
        (int(user_id),),
    )
    rows = rows_to_dicts(await cur.fetchall())
    stale: List[Dict[str, Any]] = []
    for row in rows:
        raw_dt = str(row.get("created_at") or "").strip()
        if not raw_dt:
            continue
        try:
            created_dt = datetime.datetime.fromisoformat(raw_dt.replace("Z", "+00:00"))
            if created_dt.tzinfo is not None:
                created_dt = created_dt.replace(tzinfo=None)
        except ValueError:
            continue
        age_days = (now - created_dt).days
        if age_days >= int(min_age_days):
            stale.append(
                {
                    "id": int(row["id"]),
                    "title": str(row.get("title") or ""),
                    "age_days": age_days,
                    "is_important": bool(row.get("is_important")),
                    "plan_date": str(row.get("plan_date") or ""),
                    "bucket": "ancient" if age_days > 14 else "recent",
                }
            )
    stale.sort(key=lambda x: -x["age_days"])
    return stale


def partition_stale_tasks(
    stale_items: List[Dict[str, Any]],
    *,
    ancient_after_days: int = 14,
) -> Dict[str, List[Dict[str, Any]]]:
    """Разделить зависшие задачи на недавние (5..14 дн.) и давние (>14 дн.)."""
    cutoff = int(ancient_after_days)
    recent: List[Dict[str, Any]] = []
    ancient: List[Dict[str, Any]] = []
    for item in stale_items:
        age = int(item.get("age_days") or 0)
        if age > cutoff:
            ancient.append(item)
        else:
            recent.append(item)
    return {
        "all": list(stale_items),
        "recent": recent,
        "ancient": ancient,
    }


async def group_stale_tasks(
    db,
    user_id: int,
    *,
    min_age_days: int = 5,
    ancient_after_days: int = 14,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    """Найти и сгруппировать зависшие задачи по давности (5..14 дн. vs >14 дн.)."""
    all_stale = await find_stale_tasks(
        db,
        user_id,
        min_age_days=min_age_days,
        now_utc=now_utc,
    )
    return partition_stale_tasks(all_stale, ancient_after_days=ancient_after_days)
