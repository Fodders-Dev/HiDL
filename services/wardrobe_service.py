"""Сервис «Умный гардероб» (Wave 2): распознавание вещей по фото, подбор образа, примерочная, сборы."""

from __future__ import annotations

import base64
import datetime
import re
from typing import Any, Dict, Iterable, List, Optional

from db import repositories as repo
from llm_client import LLMClient, client as default_llm_client
from services import calendar_service
from utils.time import local_date_str

WARDROBE_CAT_LABELS: Dict[str, str] = {
    "top": "👕 Верх",
    "bottom": "👖 Низ",
    "outerwear": "🧥 Верхняя одежда",
    "shoes": "👟 Обувь",
    "dress": "👗 Платье / Комбинезон",
    "accessory": "🧣 Аксессуар / Сумка",
}

WARDROBE_STATUS_LABELS: Dict[str, str] = {
    "clean": "✅ Чистое",
    "laundry": "🧺 В стирке",
    "archived": "📦 В архиве",
}

WARMTH_LABELS: Dict[int, str] = {
    1: "1 · Лёгкое (+20°C и выше)",
    2: "2 · Демисезон / Офис (+10..+20°C)",
    3: "3 · Прохладно / Осень (0..+10°C)",
    4: "4 · Зимнее (ниже 0°C)",
}

_CAT_KEYWORDS: tuple[tuple[str, tuple[str, ...], int], ...] = (
    ("outerwear", ("пуховик", "куртк", "пальто", "парк", "ветровк", "тренч", "шуб", "жилет", "coat", "jacket"), 4),
    ("shoes", ("кроссов", "ботин", "сапог", "туфл", "кед", "лофер", "слипон", "босонож", "shoes", "sneakers", "boots"), 2),
    ("dress", ("плать", "сарафан", "комбинез", "dress"), 2),
    ("bottom", ("джинс", "брюк", "штан", "джоггер", "шорт", "юбк", "легинс", "чинос", "pants", "jeans"), 2),
    ("accessory", ("шапк", "шарф", "перчат", "сумк", "рюкзак", "ремень", "кепк", "очки", "bag", "scarf"), 2),
    ("top", ("футболк", "рубашк", "свитер", "кофт", "худи", "свитшот", "водолазк", "пиджак", "жакет", "лонгслив", "топ", "майк", "shirt", "hoodie", "sweater"), 2),
)

_COLOR_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("чёрн", "чёрный"),
    ("черн", "чёрный"),
    ("бел", "белый"),
    ("сер", "серый"),
    ("син", "синий"),
    ("голуб", "голубой"),
    ("зелен", "зелёный"),
    ("зелён", "зелёный"),
    ("беж", "бежевый"),
    ("корич", "коричневый"),
    ("красн", "красный"),
    ("борд", "бордовый"),
    ("розов", "розовый"),
    ("жёлт", "жёлтый"),
    ("желт", "жёлтый"),
    ("оранж", "оранжевый"),
    ("фиолет", "фиолетовый"),
    ("хаки", "хаки"),
    ("олив", "оливковый"),
)

_CLOTHING_SYSTEM_PROMPT = """Ты — стилист и ИИ-ассистент личного гардероба в HiDL.
Определи по фото или описанию одну вещь одежды/обуви/аксессуар и верни СТРОГО JSON:
{
  "title": "короткое понятное название (напр. Чёрная водолазка / Серый пуховик / Белые кеды)",
  "category": "top|bottom|outerwear|shoes|dress|accessory",
  "color": "цвет одним словом или ''",
  "warmth": 1..4,
  "seasons": ["all"] или ["winter","spring","summer","autumn"],
  "styles": ["casual","office","sport","smart"],
  "notes": "короткая заметка о материале/фасоне или ''"
}"""


def get_seasonal_weather_context(
    user: Dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
    temp_override: Optional[int] = None,
) -> Dict[str, Any]:
    """Определить сезонный температурный контекст без блокирующих внешних запросов."""
    now = now_utc or datetime.datetime.utcnow()
    tz = str(user.get("timezone") or "UTC")
    d_str = local_date_str(now, tz)
    month = int(d_str.split("-")[1])
    if temp_override is not None:
        temp_c = int(temp_override)
    elif month in {12, 1, 2}:
        temp_c = -4
    elif month in {3, 11}:
        temp_c = 2
    elif month in {4, 10}:
        temp_c = 9
    elif month in {5, 9}:
        temp_c = 16
    else:
        temp_c = 23

    if temp_c <= 0:
        season, target_warmth, label = "winter", 4, f"зима (~{temp_c:+d}°C)"
    elif temp_c <= 10:
        season, target_warmth, label = "autumn", 3, f"прохладно (~{temp_c:+d}°C)"
    elif temp_c <= 19:
        season, target_warmth, label = "spring", 2, f"умеренно (~{temp_c:+d}°C)"
    else:
        season, target_warmth, label = "summer", 1, f"тепло (~{temp_c:+d}°C)"

    return {
        "month": month,
        "temp_c": temp_c,
        "season": season,
        "target_warmth": target_warmth,
        "label": label,
    }


def parse_clothing_text_offline(raw_text: str) -> Dict[str, Any]:
    """Детерминированный разбор вещи по подписи/тексту без LLM."""
    text = re.sub(
        r"^(?:гардероб|в\s+гардероб|в\s+шкаф|добавь\s+в\s+гардероб|шмотка|одежда)\s*:?\s*",
        "",
        str(raw_text or "").strip(),
        flags=re.IGNORECASE,
    ).strip()
    low = text.casefold().replace("ё", "е")

    category = "top"
    warmth = 2
    for cat, kws, def_w in _CAT_KEYWORDS:
        if any(k in low for k in kws):
            category = cat
            warmth = def_w
            break

    if any(w in low for w in ("тёпл", "тепл", "шерст", "флис", "зим", "дублён", "пух")):
        warmth = max(warmth, 3)
        if category == "outerwear":
            warmth = 4
    elif any(w in low for w in ("ветровк", "тренч", "джинсовк", "косух", "лёгк", "легк")):
        warmth = 2 if category == "outerwear" else 1
    elif any(w in low for w in ("футболк", "майк", "шорт", "сарафан", "босонож")):
        warmth = 1

    color = ""
    for prefix, c_name in _COLOR_KEYWORDS:
        if prefix in low:
            color = c_name
            break

    styles = ["casual"]
    if any(w in low for w in ("пиджак", "костюм", "рубашк", "брюк", "туфл", "лофер", "делов", "офис")):
        styles = ["smart", "office"]
    elif any(w in low for w in ("худи", "джоггер", "кроссов", "спорт", "олимпийк")):
        styles = ["sport", "casual"]

    seasons = ["all"]
    if warmth == 4:
        seasons = ["winter"]
    elif warmth == 3:
        seasons = ["autumn", "spring", "winter"]
    elif warmth == 1:
        seasons = ["summer", "spring"]

    title = re.sub(r"\s+", " ", text).strip()[:80]
    if not title:
        title = WARDROBE_CAT_LABELS.get(category, "Вещь").split(" ", 1)[-1]
    return {
        "title": title[:1].upper() + title[1:] if title else "Вещь",
        "category": category,
        "color": color,
        "warmth": warmth,
        "seasons": seasons,
        "styles": styles,
        "notes": "",
    }


async def analyze_clothing_photo(
    *,
    image_bytes: Optional[bytes] = None,
    image_mime: str = "image/jpeg",
    caption: str = "",
    llm_client_instance: Optional[LLMClient] = None,
) -> Dict[str, Any]:
    """Распознать вещь с фото (Vision) или по текстовой подписи."""
    offline = parse_clothing_text_offline(caption)
    client = llm_client_instance or default_llm_client
    if not image_bytes or not client.is_configured():
        return {"ok": True, "used_llm": False, "item": offline}

    b64 = base64.b64encode(image_bytes).decode("ascii")
    data_url = f"data:{image_mime};base64,{b64}"
    prompt = "Определи вещь одежды/обуви/аксессуар на фото для личного гардероба."
    if caption.strip():
        prompt += f"\nПодпись пользователя: {caption.strip()}"
    res = await client.complete_json(
        _CLOTHING_SYSTEM_PROMPT,
        prompt,
        temperature=0.1,
        max_tokens=450,
        image_data_urls=[data_url],
    )
    if res.ok and isinstance(res.data, dict) and str(res.data.get("title") or "").strip():
        d = res.data
        cat = str(d.get("category") or offline["category"]).strip().lower()
        if cat not in repo.WARDROBE_CATEGORIES:
            cat = offline["category"]
        try:
            warmth = max(1, min(4, int(d.get("warmth") or offline["warmth"])))
        except (TypeError, ValueError):
            warmth = offline["warmth"]
        return {
            "ok": True,
            "used_llm": True,
            "item": {
                "title": str(d.get("title")).strip()[:80],
                "category": cat,
                "color": str(d.get("color") or offline["color"]).strip()[:40],
                "warmth": warmth,
                "seasons": d.get("seasons") if isinstance(d.get("seasons"), list) else offline["seasons"],
                "styles": d.get("styles") if isinstance(d.get("styles"), list) else offline["styles"],
                "notes": str(d.get("notes") or "").strip()[:200],
            },
        }
    return {"ok": True, "used_llm": False, "item": offline}


def _score_wardrobe_candidate(
    item: Dict[str, Any],
    *,
    target_warmth: int,
    prefer_smart: bool,
    exclude_ids: set[int],
) -> float:
    iid = int(item["id"])
    score = 20.0
    if iid in exclude_ids:
        score -= 50.0
    w_diff = abs(int(item.get("warmth") or 2) - target_warmth)
    score -= w_diff * 6.0
    styles = set(item.get("styles") or ["casual"])
    if prefer_smart and ("smart" in styles or "office" in styles):
        score += 12.0
    elif not prefer_smart and "casual" in styles:
        score += 4.0
    score -= min(10.0, float(item.get("wear_count") or 0) * 1.5)
    if item.get("telegram_file_id"):
        score += 2.0
    return score


async def suggest_daily_outfit(
    db,
    user: Dict[str, Any],
    *,
    occasion: str = "",
    temp_c: Optional[int] = None,
    exclude_ids: Optional[Iterable[int]] = None,
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Собрать образ из реальных чистых вещей гардероба под календарь и погоду."""
    uid = int(user["id"])
    clean_items = await repo.list_wardrobe_items(db, uid, status="clean", limit=150)
    if not clean_items:
        all_items = await repo.list_wardrobe_items(db, uid, limit=50)
        return {
            "ok": False,
            "error": "laundry_only" if all_items else "empty",
            "items": [],
        }

    now = now_utc or datetime.datetime.utcnow()
    tz = str(user.get("timezone") or "UTC")
    d_today = local_date_str(now, tz)
    events = await calendar_service.get_unified_events_range(db, uid, d_today, d_today)
    ev_blob = " ".join(str(e.get("title") or "") for e in events).casefold()
    occ_low = f"{occasion} {ev_blob}".casefold()
    prefer_smart = any(w in occ_low for w in ("встреч", "офис", "собесед", "презент", "театр", "ресторан", "свидан", "очно"))

    weather = get_seasonal_weather_context(user, now_utc=now, temp_override=temp_c)
    target_w = int(weather["target_warmth"])
    excl = {int(x) for x in (exclude_ids or []) if x}

    by_cat: Dict[str, List[Dict[str, Any]]] = {c: [] for c in repo.WARDROBE_CATEGORIES}
    for it in clean_items:
        by_cat.setdefault(it["category"], []).append(it)
    for cat_list in by_cat.values():
        cat_list.sort(
            key=lambda it: -_score_wardrobe_candidate(
                it, target_warmth=target_w, prefer_smart=prefer_smart, exclude_ids=excl
            )
        )

    chosen: List[Dict[str, Any]] = []
    missing_slots: List[str] = []

    if by_cat["top"] and by_cat["bottom"]:
        chosen.append(by_cat["top"][0])
        chosen.append(by_cat["bottom"][0])
    elif by_cat["dress"]:
        chosen.append(by_cat["dress"][0])
    else:
        if by_cat["top"]:
            chosen.append(by_cat["top"][0])
        elif by_cat["bottom"]:
            chosen.append(by_cat["bottom"][0])
        if not by_cat["top"]:
            missing_slots.append("верх")
        if not by_cat["bottom"]:
            missing_slots.append("низ")

    if target_w >= 3:
        if by_cat["outerwear"]:
            chosen.append(by_cat["outerwear"][0])
        else:
            missing_slots.append("верхняя одежда по погоде")
    if by_cat["shoes"]:
        chosen.append(by_cat["shoes"][0])
    else:
        missing_slots.append("обувь")
    if by_cat["accessory"] and target_w >= 3:
        chosen.append(by_cat["accessory"][0])

    # Если сконфигурирован LLM и вещей достаточно — пробуем уточнить выбор стилистически
    used_llm = False
    reason = ""
    client = llm_client_instance or default_llm_client
    if client.is_configured() and len(clean_items) >= 3:
        catalog = [
            f"id={it['id']} | {it['category']} | {it['title']} | цвет:{it['color'] or '-'} | теплота:{it['warmth']}"
            for it in clean_items[:45]
        ]
        ev_text = ", ".join(str(e.get("title") or "") for e in events[:4]) or "обычный день"
        sys_p = (
            "Ты — стилист HiDL. Выбери гармоничный комплект ТОЛЬКО из списка вещей по их id "
            "под погоду и события дня. Верни JSON: {\"item_ids\": [1,2,...], \"reason\": \"1–2 живых предложения\"}."
        )
        usr_p = (
            f"Погода: {weather['label']}. Календарь сегодня: {ev_text}. Запрос: {occasion or 'образ на день'}.\n"
            f"Чистые вещи:\n" + "\n".join(catalog)
        )
        res = await client.complete_json(sys_p, usr_p, temperature=0.3, max_tokens=260)
        if res.ok and isinstance(res.data, dict) and isinstance(res.data.get("item_ids"), list):
            by_id = {int(it["id"]): it for it in clean_items}
            llm_chosen: List[Dict[str, Any]] = []
            seen_ids: set[int] = set()
            for raw_id in res.data["item_ids"]:
                try:
                    iid = int(raw_id)
                except (TypeError, ValueError):
                    continue
                if iid in by_id and iid not in seen_ids:
                    llm_chosen.append(by_id[iid])
                    seen_ids.add(iid)
            if llm_chosen:
                chosen = llm_chosen
                reason = str(res.data.get("reason") or "").strip()
                used_llm = True

    if not reason:
        ctx_ev = f"под встречи ({events[0]['title']})" if events else "под твой день"
        reason = f"Собрала комплект {ctx_ev} и сезон ({weather['label']})."
    if missing_slots:
        reason += f" В шкафу пока не хватает: {', '.join(missing_slots)}."

    return {
        "ok": True,
        "used_llm": used_llm,
        "items": chosen,
        "reason": reason,
        "weather": weather,
        "events": events[:4],
        "missing_slots": missing_slots,
    }


async def evaluate_fitting_room_item(
    db,
    user: Dict[str, Any],
    *,
    image_bytes: Optional[bytes] = None,
    image_mime: str = "image/jpeg",
    caption: str = "",
    llm_client_instance: Optional[LLMClient] = None,
) -> Dict[str, Any]:
    """Примерочная: оценить новую вещь (по фото/описанию) с тем, что уже есть в гардеробе."""
    uid = int(user["id"])
    clean_items = await repo.list_wardrobe_items(db, uid, status="clean", limit=100)
    parsed = await analyze_clothing_photo(
        image_bytes=image_bytes,
        image_mime=image_mime,
        caption=caption,
        llm_client_instance=llm_client_instance,
    )
    cand = parsed["item"]
    if not clean_items:
        return {
            "ok": True,
            "candidate": cand,
            "matches": [],
            "text": (
                f"🛍 <b>Примерочная:</b> {_esc_plain(cand['title'])}\n\n"
                "В твоём гардеробе пока нет сохранённых вещей, поэтому не с чем сравнить совместимость. "
                "Загрузи 3–5 базовых вещей — и я сразу покажу готовые комплекты!"
            ),
        }

    cand_cat = cand["category"]
    need_cats = (
        ("bottom", "outerwear", "shoes")
        if cand_cat == "top"
        else ("top", "outerwear", "shoes")
        if cand_cat == "bottom"
        else ("top", "bottom", "shoes")
        if cand_cat == "outerwear"
        else ("top", "bottom", "outerwear")
        if cand_cat == "shoes"
        else ("outerwear", "shoes")
    )
    matches = [it for it in clean_items if it["category"] in need_cats][:6]

    client = llm_client_instance or default_llm_client
    if client.is_configured() and image_bytes:
        b64 = base64.b64encode(image_bytes).decode("ascii")
        data_url = f"data:{image_mime};base64,{b64}"
        inv = "\n".join(f"- {it['title']} ({it['category']}, {it['color'] or 'без цвета'})" for it in clean_items[:35])
        sys_p = (
            "Ты — стилист HiDL. Пользователь в магазине или на маркетплейсе прислал вещь и спрашивает, "
            "с чем из его шкафа она сочетается. Дай честный, конкретный ответ (3–4 предложения без Markdown **), "
            "назови 2–3 реальные вещи из шкафа или честно скажи, чего не хватает."
        )
        usr_p = f"Подпись: {caption or '-'}\nМой шкаф:\n{inv}"
        res = await client.complete_text(sys_p, usr_p, temperature=0.3, max_tokens=320, image_data_urls=[data_url])
        if res.ok and res.text.strip():
            return {
                "ok": True,
                "candidate": cand,
                "matches": matches[:3],
                "text": res.text.strip(),
            }

    if matches:
        pairs = ", ".join(it["title"] for it in matches[:3])
        msg = (
            f"🛍 {cand['title']} ({WARDROBE_CAT_LABELS.get(cand_cat, cand_cat).split(' ', 1)[-1]}) "
            f"хорошо встанет с твоими вещами: {pairs}."
        )
    else:
        msg = (
            f"🛍 Для «{cand['title']}» в шкафу пока мало пар — проверь, с каким низом/обувью будешь носить."
        )
    return {"ok": True, "candidate": cand, "matches": matches[:3], "text": msg}


async def build_packing_list(
    db,
    user: Dict[str, Any],
    trip_text: str,
    *,
    llm_client_instance: Optional[LLMClient] = None,
) -> Dict[str, Any]:
    """Собрать список вещей в поездку прямо из шкафа пользователя."""
    uid = int(user["id"])
    clean_items = await repo.list_wardrobe_items(db, uid, status="clean", limit=120)
    low = str(trip_text or "").casefold().replace("ё", "е")
    m_days = re.search(r"(\d+)\s*(?:дн|дней|дня|сут)", low)
    days = max(1, min(21, int(m_days.group(1)))) if m_days else 3
    cold = any(w in low for w in ("зима", "снег", "питер", "мороз", "холод", "горы", "-"))
    warm = any(w in low for w in ("море", "пляж", "тепл", "лето", "турц", "дуба", "+2", "+3"))
    target_w = 4 if cold else (1 if warm else 2)

    by_cat: Dict[str, List[Dict[str, Any]]] = {c: [] for c in repo.WARDROBE_CATEGORIES}
    for it in clean_items:
        by_cat.setdefault(it["category"], []).append(it)
    for cat_list in by_cat.values():
        cat_list.sort(key=lambda it: abs(int(it.get("warmth") or 2) - target_w))

    selected: List[Dict[str, Any]] = []
    top_n = min(len(by_cat["top"]), max(2, min(5, days)))
    bot_n = min(len(by_cat["bottom"]), max(1, (days + 1) // 2))
    selected.extend(by_cat["top"][:top_n])
    selected.extend(by_cat["bottom"][:bot_n])
    if target_w >= 2 and by_cat["outerwear"]:
        selected.append(by_cat["outerwear"][0])
    if by_cat["shoes"]:
        selected.extend(by_cat["shoes"][:2])
    if by_cat["dress"] and warm:
        selected.append(by_cat["dress"][0])
    if by_cat["accessory"]:
        selected.extend(by_cat["accessory"][:2])

    return {
        "ok": True,
        "days": days,
        "target_warmth": target_w,
        "items": selected,
        "empty_wardrobe": len(clean_items) == 0,
    }


def _esc_plain(s: Any) -> str:
    import html
    return html.escape(str(s or ""))
