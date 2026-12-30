"""Парсинг этикеток КБЖУ, уточнений к приёмам пищи и ручного ввода продуктов HiDL."""

from __future__ import annotations

import re
from typing import Any, Dict, Optional, Tuple

from services import nutrition_web
from services.nutrition_catalog import (
    _WS_RE,
    _match_nutrition_key,
    _strip_negated_modifiers,
)

_PUNCT_SPACE_RE = re.compile(r"[?!.,;:\"'«»()]+")
_MEAL_SLOT_HEAD_RE = re.compile(r"(?iu)^на\s+(?:десерт|завтрак|обед|ужин|перекус|полдник)\b")
_MEAL_ACTION_VERB_RE = re.compile(
    r"(?iu)\b(?:закусил[аи]?|перекусил[аи]?|позавтракал[аи]?|пообедал[аи]?|поужинал[аи]?)\b"
)
_CLAR_MOD_HEAD_RE = re.compile(
    r"(?iu)^(?:с\s+|без\s+|"
    r"на\s+(?:вод[еу]|молок[ео]|овсян\w*|кокосов\w*|миндальн\w*|соев\w*|масл[ео]|пар[уе]|грил[ея]|сковород\w*|100\b|глаз\b)|"
    r"два|две|три|пол|полов|маленьк|средн|больш|обычн|двойн|порц|кусок|куск)"
)
_CLAR_NON_FOOD_VERB_RE = re.compile(
    r"(?iu)\b(?:позвонить|написать|оплатить|убрать|помыть|сделать|придумал|идея|кстати)\b"
)
_VAGUE_EXPLICIT_QTY_RE = re.compile(r"\b\d+\s*(?:ккал|kcal|калл|г|гр|g|мл|ml|кг|л)\b")
_VAGUE_FILLING_RE = re.compile(r"(?iu)\bс(?:о)?\s+[а-яёa-z]{3,}")
_VAGUE_COFFEE_BUN_RE = re.compile(r"(?iu)\bкофе\s+с\s+булоч")
_VAGUE_COUNT_RE = re.compile(r"(?iu)\b(?:\d+\s*(?:шт|куск|блин|ролл|сырник)|два|две|три|пол)\b")
_VAGUE_PANCAKE_RE = re.compile(r"(?iu)\b(?:блин[аы]|сырник[аи])\b")
_VAGUE_CAFE_FOOD_RE = re.compile(
    r"(?iu)(?:съел|выпил|блин|бургер|суп|паст|овсян|греч|плов|нут|фасол|чечевиц|тофу|рис\b|"
    r"творог|яичниц|омлет|каш[ауе]|котлет|рыб[ауы]|куриц|индейк|карто|макарон|спагетти|"
    r"хумус|авокадо|банан|яблок|йогурт|сыр\b)"
)
_LABEL_TITLE_PREFIX_RE = re.compile(
    r"(?iu)^(?:этикетка|упаковка|съел[аи]?|доел[аи]?|выпил[аи]?|пью|ем)\s*[:,-]?\s*"
)
_LABEL_TITLE_SUFFIX_RE = re.compile(
    r"(?iu),?\s*(?:пищевая\s+ценность|энергетическая\s+ценность|кбжу|калорийность)\s*$"
)
_KCAL_VALUE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:ккал|kcal|калл|килокалор[а-я]*|калор[а-я]*)\b")
_PROTEIN_LABEL_RE = re.compile(r"\b(?:бел(?:ок|к[а-я]*)|б|p)\s*[:=\-]?\s*(\d+(?:[.,]\d+)?)")
_FAT_LABEL_RE = re.compile(r"\b(?:жир[а-я]*|ж|f)\s*[:=\-]?\s*(\d+(?:[.,]\d+)?)")
_CARBS_LABEL_RE = re.compile(r"\b(?:углев[а-я]*|у|c)\s*[:=\-]?\s*(\d+(?:[.,]\d+)?)")
_MACRO_TAIL_RE = re.compile(r"\b(?:б|ж|у|бел(?:ок|к[а-я]*)|жир[а-я]*|углев[а-я]*)\s*[:=\-]?\s*$")
_FLOAT_NUM_RE = re.compile(r"(\d+(?:[.,]\d+)?)")
_MANUAL_SPLIT_100_RE = re.compile(r"(?iu)(?:,|\||;|—|–|-)?\s*\bна\s*100\s*(?:г|гр|мл|g|ml)\b")
_MANUAL_SPLIT_SEP_RE = re.compile(r"(?:\||—|–)")
_MANUAL_SPLIT_KCAL_RE = re.compile(r"(?iu)(?:^|[\s,;])(?=\d+(?:[.,]\d+)?\s*(?:ккал|kcal|калл))")
_MANUAL_SPLIT_4NUM_RE = re.compile(
    r"(?=\b\d+(?:[.,]\d+)?\s+\d+(?:[.,]\d+)?\s+\d+(?:[.,]\d+)?\s+\d+(?:[.,]\d+)?\b)"
)
_BRAND_PARENS_RE = re.compile(r"\(([^()]{2,40})\)")
_BRAND_NUM_UNIT_RE = re.compile(r"^\d+(?:[.,]\d+)?\s*[а-яa-z]*$", re.IGNORECASE)

_UNIT_WEIGHT_VOL = r"(?:грамм[а-я]*|гр|г|g|миллилитр[а-я]*|мл|ml)"

_PER_100_MARKER_RE = re.compile(
    rf"(?iu)(?:на\s*100\s*{_UNIT_WEIGHT_VOL}\b\.?|/\s*100\s*{_UNIT_WEIGHT_VOL}\b\.?|100\s*{_UNIT_WEIGHT_VOL}\b\.?\s*[-:])"
)
_CLAR_QTY_RE = re.compile(
    rf"(?iu)(?:\b\d+(?:[.,]\d+)?\s*(?:{_UNIT_WEIGHT_VOL}|ккал|kcal|калл|килокалор[а-я]*|"
    rf"шт(?:ук[аи]?)?|куск[а-я]*|кусоч[а-я]*|порц[а-я]*|половник[а-я]*|лож[а-я]*|стакан[а-я]*|чаш[а-я]*|круж[а-я]*)\b|"
    rf"\b(?:{_UNIT_WEIGHT_VOL})\.?\s*\d+(?:[.,]\d+)?\b)"
)
_CLAR_DISH_DETAIL_RE = re.compile(
    r"(?iu)(?:\bбез\s+(?:молок\w*|сахар\w*|майонез\w*|масл\w*|мяс\w*|соус\w*|сливок)\b|"
    r"\bс\s+(?:молок\w*|сахар\w*|сливк\w*|масл\w*|сыр\w*|сметан\w*|м[её]д\w*|варень\w*|лимон\w*)\b|"
    r"\bна\s+(?:вод[еу]|молок[ео]|овсян\w*|кокосов\w*|миндальн\w*|соев\w*|сливоч\w*)\b|"
    r"\b(?:полпорц\w*|полов\w+\s+порц\w*|чайны\w+\s+лож\w*|столов\w+\s+лож\w*)\b)"
)
_LABEL_TITLE_QTY_SUFFIX_RE = re.compile(
    rf"(?iu),?\s*(?:примерно|около|где-то)?\s*(?:{_UNIT_WEIGHT_VOL}\s*\d+(?:[.,]\d+)?|\d+(?:[.,]\d+)?\s*{_UNIT_WEIGHT_VOL})\s*(?:пью|ем|выпил[аи]?|съел[аи]?)?\s*$"
)
_VERB_BEFORE_QTY_RE = re.compile(
    rf"(?iu)\b(?:съел[аи]?|доел[аи]?|выпил[аи]?|пью|порц[а-я]*|взял[аи]?|вышло)\s+"
    rf"(?:(?:примерно|около|где-то|на)\s+)?"
    rf"(?:{_UNIT_WEIGHT_VOL}\s*(\d+(?:[.,]\d+)?)\b|(\d+(?:[.,]\d+)?)\s*{_UNIT_WEIGHT_VOL}\b)"
)
_QTY_BEFORE_VERB_RE = re.compile(
    rf"(?iu)(?:{_UNIT_WEIGHT_VOL}\s*(\d+(?:[.,]\d+)?)\b|(\d+(?:[.,]\d+)?)\s*{_UNIT_WEIGHT_VOL}\b)\s+"
    rf"(?:(?:сейчас|уже|тут|сегодня|только\s+что)\s+)*"
    rf"(?:съел[аи]?|доел[аи]?|выпил[аи]?|пью|поел[аи]?|взял[аи]?)\b"
)
_CONTAINER_QTY_RE = re.compile(
    rf"(?iu)\b(?:упаковк[аиу]?|пачк[аиу]?|батончик[а]?|бутылк[аиу]?|банк[аиу]?|стакан[а]?)\s+"
    rf"(?:на\s+)?(?:{_UNIT_WEIGHT_VOL}\s*(\d+(?:[.,]\d+)?)\b|(\d+(?:[.,]\d+)?)\s*{_UNIT_WEIGHT_VOL}\b)"
)
_WEIGHT_VOL_CAND_RE = re.compile(
    rf"(?iu)(?:(\d+(?:[.,]\d+)?)\s*{_UNIT_WEIGHT_VOL}\b|{_UNIT_WEIGHT_VOL}\s*(\d+(?:[.,]\d+)?)\b)"
)
_MANUAL_SERV_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(
        rf"(?iu)(?:,|\||;|\s)?\b(?:порц(?:ия|ии)?|шт(?:ука)?|батончик|упаковка)\s*[:=\-]?\s*(\d+(?:[.,]\d+)?)\s*{_UNIT_WEIGHT_VOL}\b"
    ),
    re.compile(rf"(?iu)\(\s*(\d+(?:[.,]\d+)?)\s*{_UNIT_WEIGHT_VOL}\s*\)"),
    re.compile(rf"(?iu)(?:\||,|;)\s*(\d+(?:[.,]\d+)?)\s*{_UNIT_WEIGHT_VOL}\b\s*$"),
)

_LAZY_ACCEPT_EXACT: set[str] = {
    "хз",
    "похуй",
    "пох",
    "на похуй",
    "пофиг",
    "пофигу",
    "по барабану",
    "забей",
    "на глаз",
    "примерно",
    "прикинь",
    "сам прикинь",
    "сама прикинь",
    "как хочешь",
    "не знаю",
    "не помню",
    "без понятия",
    "норм",
    "пойдет",
    "пойдёт",
    "сойдет",
    "сойдёт",
    "ок",
    "да ок",
    "ладно",
    "лень",
    "так запиши",
    "давай так",
    "давай примерно",
    "запиши примерно",
    "хз примерно",
    "да похуй",
    "да пофиг",
}

_MEAL_CANCEL_EXACT = {
    "нет",
    "не надо",
    "не записывай",
    "отмена",
    "отменить",
    "пропусти",
    "пропустить",
    "не ел",
    "не ела",
    "передумал",
    "передумала",
    "отстань",
    "не сохраняй",
}

_NON_CLARIFICATION_RE = re.compile(
    r"(?iu)(?:^\s*/|\bнапомн|\bзадач|\bв\s+план|\bкупи\b|\bкупить\b|\bзакончил(?:ся|ась|ось|ись)\b|"
    r"\bпотратил|\bв\s+календар|\bперенеси|\bвзвесил|\bустал|\bтрево|\bне\s+могу\s+уснуть|"
    r"\bчто\s+на\s+сегодня|\bкакая\s+карма|\bчто\s+в\s+холодильник|\bдай\s+совет|"
    r"\bпривет\b|\bку\b|\bхай\b|\bздравствуй\w*\b|\bспасибо\b|\bпока\b|"
    r"\bпроснул\w*\b|\bвстал\w*\b|\bложусь\b|\bсплю\b|\bпочистил\w*\b|\bвыпил\s+вод\w*\b|"
    r"\bболею\b|\bвыходной\b|\bудал\w*\b|\bотмен\w*\b|\bподъ[её]м\w*\b)"
)

_HABITUAL_MEAL_RE = re.compile(
    r"(?iu)(?:\b(?:как\s+всегда|как\s+обычно|как\s+вчера|вс[её]\s+как\s+обычно|"
    r"я\s+так\s+всегда\s+ем|так\s+всегда\s+ем|всегда\s+так\s+ем|"
    r"обычн\w+\s+порц\w*|стандартн\w+\s+порц\w*|мо[яю]\s+обычн\w+\s+порц\w*|по\s+умолчанию)\b)"
)

_VAGUE_MEAL_PATTERNS: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?iu)\b(?:блин[аы]?|сырник[аи]?)\b"),
        "Сколько штук и какая начинка/добавка? (или ответь «хз» — запишу примерно)",
    ),
    (
        re.compile(r"(?iu)\b(?:кофе|капучино|латте|раф|чай)\b.*\b(?:булоч\w*|десерт\w*|торт\w*|пирож\w*|печень\w*)\b"),
        "Какой объём напитка (S/M/L) и какая именно выпечка? (или напиши «хз»)",
    ),
    (
        re.compile(r"(?iu)\b(?:суп|борщ|солянк\w*|ух[ау]|щи|рамен)\b"),
        "Примерно сколько мл/половников и что в нём? (или ответь «примерно»)",
    ),
    (
        re.compile(r"(?iu)\bсалат\b"),
        "Какой примерно салат (лёгкий с овощами или с майонезом/маслом) и какая порция? (или «хз»)",
    ),
    (
        re.compile(r"(?iu)\b(?:пицц\w*|ролл\w*|торт\w*|пирог\w*|шаурм\w*|шаверм\w*|бургер\w*)\b"),
        "Какая примерно начинка или сколько кусков/грамм? (или напиши «хз» — оценю примерно)",
    ),
    (
        re.compile(r"(?iu)\b(?:в\s+кафе|в\s+ресторане|пообедал|поужинал|позавтракал|перекусил|доставк\w*)\b"),
        "Что именно было в тарелке и большая ли порция? (или ответь «примерно»)",
    ),
)


def is_habitual_meal_reply(text: str) -> bool:
    """Проверить, отвечает ли пользователь в духе 'я так всегда ем / обычная порция / как всегда'."""
    raw = str(text or "").strip()
    if not raw or len(raw) > 140 or raw.endswith("?"):
        return False
    if _NON_CLARIFICATION_RE.search(raw):
        return False
    low = raw.casefold().replace("ё", "е")
    return bool(_HABITUAL_MEAL_RE.search(low))


def is_lazy_accept_reply(text: str) -> bool:
    """Проверить, отвечает ли пользователь в духе 'хз / похуй / запиши примерно'."""
    raw = str(text or "").strip().casefold().replace("ё", "е")
    if not raw or len(raw) > 70:
        return False
    norm = _PUNCT_SPACE_RE.sub(" ", raw)
    norm = _WS_RE.sub(" ", norm).strip()
    if norm in _LAZY_ACCEPT_EXACT:
        return True
    if any(
        tok in norm
        for tok in ("похуй", "пофиг", "на глаз", "примерно", "сам прикинь", "сама прикинь", "не знаю", "забей")
    ) and not _NON_CLARIFICATION_RE.search(norm):
        return True
    if (
        is_habitual_meal_reply(raw)
        and not _CLAR_QTY_RE.search(raw)
        and not _PER_100_MARKER_RE.search(raw)
        and not _CLAR_DISH_DETAIL_RE.search(raw)
    ):
        return True
    return False


def is_meal_cancel_reply(text: str) -> bool:
    """Проверить, просит ли пользователь НЕ записывать ожидающий приём пищи."""
    raw = str(text or "").strip().casefold().replace("ё", "е")
    if not raw or len(raw) > 70:
        return False
    norm = _PUNCT_SPACE_RE.sub(" ", raw)
    norm = _WS_RE.sub(" ", norm).strip()
    return norm in _MEAL_CANCEL_EXACT


def looks_like_meal_clarification(text: str, *, pending_raw_text: str = "") -> bool:
    """Отличить уточнение по прошлой еде (граммы, начинка, этикетка, привычная порция) от новой отдельной команды."""
    _ = pending_raw_text
    raw = str(text or "").strip()
    if not raw:
        return False
    if is_meal_cancel_reply(raw):
        return False
    if _NON_CLARIFICATION_RE.search(raw):
        return False
    if raw.endswith("?"):
        return False
    low = raw.casefold().replace("ё", "е")
    has_qty_or_detail = bool(
        _PER_100_MARKER_RE.search(low)
        or _CLAR_QTY_RE.search(low)
        or _CLAR_DISH_DETAIL_RE.search(low)
    )
    max_len = 320 if has_qty_or_detail else 180
    if len(raw) > max_len:
        return False
    if is_lazy_accept_reply(low) or is_habitual_meal_reply(low):
        return True
    if _MEAL_SLOT_HEAD_RE.search(low):
        return False
    if _MEAL_ACTION_VERB_RE.search(low):
        return False
    if has_qty_or_detail:
        return True
    if _CLAR_MOD_HEAD_RE.search(low):
        return True
    return len(low.split()) <= 5 and not _CLAR_NON_FOOD_VERB_RE.search(low)


def _detect_vague_meal(clean_text: str) -> Optional[str]:
    """Вернуть 1 короткий вопрос ТОЛЬКО если описание еды реально размытое."""
    raw = str(clean_text or "").strip()
    low = raw.casefold().replace("ё", "е")
    if not low:
        return None
    if _PER_100_MARKER_RE.search(low) or _VAGUE_EXPLICIT_QTY_RE.search(low):
        return None
    if is_lazy_accept_reply(low) or is_habitual_meal_reply(low) or any(w in low for w in ("примерно", "на глаз", "около ")):
        return None
    has_filling = bool(_VAGUE_FILLING_RE.search(low)) and not _VAGUE_COFFEE_BUN_RE.search(low)
    has_count = bool(_VAGUE_COUNT_RE.search(low))
    matched_nkey = _match_nutrition_key(low)
    has_concrete_dish_key = matched_nkey is not None and matched_nkey not in {"кофе", "чай", "вода", "кола", "лимонад"}
    for pat, question in _VAGUE_MEAL_PATTERNS:
        if pat.search(low):
            if pat.pattern.find("блин") >= 0 and (has_filling and (has_count or not _VAGUE_PANCAKE_RE.search(low))):
                return None
            if pat.pattern.find("салат") >= 0 and (has_filling or any(w in low for w in ("цезарь", "греческ", "оливье", "винегрет", "овощн"))):
                return None
            if pat.pattern.find("пицц") >= 0 and (has_filling and (has_count or "цел" not in low)):
                return None
            if pat.pattern.find("в\\s+кафе") >= 0 and (has_filling or has_concrete_dish_key or _VAGUE_CAFE_FOOD_RE.search(low)):
                continue
            return question
    return None


def _clean_label_title(raw_title: str) -> str:
    cleaned = _LABEL_TITLE_PREFIX_RE.sub("", str(raw_title or "").strip())
    for _ in range(2):
        cleaned = _LABEL_TITLE_SUFFIX_RE.sub("", cleaned)
        cleaned = _LABEL_TITLE_QTY_SUFFIX_RE.sub("", cleaned)
        cleaned = cleaned.strip(" -:,.")
    return cleaned


def _parse_label_math_offline(raw_text: str, title_hint: str = "") -> Optional[Dict[str, Any]]:
    """Распознать текст формата 'на 100 г 240 ккал б12 ж8 у30, съел 150 г' и посчитать порцию."""
    text = _WS_RE.sub(" ", str(raw_text or "").strip())
    low = text.casefold().replace("ё", "е")
    m_100 = _PER_100_MARKER_RE.search(low)
    if not m_100:
        return None
    kcal_m = _KCAL_VALUE_RE.search(low)
    if not kcal_m:
        return None
    k100 = float(kcal_m.group(1).replace(",", "."))
    if not (5.0 <= k100 <= 950.0):
        return None
    p_m = _PROTEIN_LABEL_RE.search(low)
    f_m = _FAT_LABEL_RE.search(low)
    c_m = _CARBS_LABEL_RE.search(low)
    p100 = float(p_m.group(1).replace(",", ".")) if p_m else round(k100 * 0.20 / 4.0, 1)
    f100 = float(f_m.group(1).replace(",", ".")) if f_m else round(k100 * 0.28 / 9.0, 1)
    c100 = float(c_m.group(1).replace(",", ".")) if c_m else round(k100 * 0.52 / 4.0, 1)

    without_100 = low[: m_100.start()] + " " + low[m_100.end() :]

    consumed_matches: list[tuple[int, float]] = []
    for m in _VERB_BEFORE_QTY_RE.finditer(without_100):
        val = (m.group(1) or m.group(2) or "").replace(",", ".")
        if val:
            consumed_matches.append((m.start(), float(val)))
    for m in _QTY_BEFORE_VERB_RE.finditer(without_100):
        if _MACRO_TAIL_RE.search(without_100[: m.start()]):
            continue
        val = (m.group(1) or m.group(2) or "").replace(",", ".")
        if val:
            consumed_matches.append((m.start(), float(val)))

    if consumed_matches:
        consumed_matches.sort(key=lambda pair: pair[0])
        grams = consumed_matches[-1][1]
    else:
        m_pack = _CONTAINER_QTY_RE.search(without_100)
        if m_pack:
            val = (m_pack.group(1) or m_pack.group(2) or "").replace(",", ".")
            grams = float(val) if val else 100.0
        else:
            candidates = [
                float((m.group(1) or m.group(2)).replace(",", "."))
                for m in _WEIGHT_VOL_CAND_RE.finditer(without_100)
                if not _MACRO_TAIL_RE.search(without_100[: m.start()])
            ]
            grams = candidates[-1] if candidates else 100.0
    grams = max(5.0, min(2000.0, grams))
    factor = grams / 100.0

    cleaned_hint = _clean_label_title(title_hint)
    cleaned_prefix = _clean_label_title(text[: m_100.start()])
    if len(cleaned_hint) >= 3:
        title = cleaned_hint[:65]
    elif len(cleaned_prefix) >= 3:
        title = cleaned_prefix[:65]
    else:
        title = f"Продукт ({int(round(grams))} г)"
    return {
        "title": title,
        "brand": "",
        "meal_slot": "snack",
        "kcal": int(round(k100 * factor)),
        "protein_g": round(p100 * factor, 1),
        "fat_g": round(f100 * factor, 1),
        "carbs_g": round(c100 * factor, 1),
        "from_label": True,
        "is_nutrition_label": True,
        "serving_g": round(grams, 1),
        "per_100g": {
            "kcal": round(k100, 1),
            "protein_g": round(p100, 1),
            "fat_g": round(f100, 1),
            "carbs_g": round(c100, 1),
        },
        "needs_clarification": False,
        "clarification_question": "",
    }


def parse_label_macros_text(raw_text: str) -> Optional[Dict[str, float]]:
    """Разобрать КБЖУ на 100 г ('240 ккал б12 ж8 у30' или '240 12 8 30')."""
    text = _WS_RE.sub(" ", str(raw_text or "").strip())
    if not text:
        return None
    low = text.casefold().replace("ё", "е")
    clean = _PER_100_MARKER_RE.sub(" ", low)
    clean = _WS_RE.sub(" ", clean).strip()

    kcal_m = _KCAL_VALUE_RE.search(clean)
    p_m = _PROTEIN_LABEL_RE.search(clean)
    f_m = _FAT_LABEL_RE.search(clean)
    c_m = _CARBS_LABEL_RE.search(clean)

    if kcal_m and (p_m or f_m or c_m):
        k100 = float(kcal_m.group(1).replace(",", "."))
        p100 = float(p_m.group(1).replace(",", ".")) if p_m else 0.0
        f100 = float(f_m.group(1).replace(",", ".")) if f_m else 0.0
        c100 = float(c_m.group(1).replace(",", ".")) if c_m else 0.0
    elif kcal_m:
        k100 = float(kcal_m.group(1).replace(",", "."))
        p100 = round(k100 * 0.20 / 4.0, 1)
        f100 = round(k100 * 0.28 / 9.0, 1)
        c100 = round(k100 * 0.52 / 4.0, 1)
    else:
        nums = [float(m.group(1).replace(",", ".")) for m in _FLOAT_NUM_RE.finditer(clean)]
        if len(nums) != 4:
            return None
        k100, p100, f100, c100 = nums

    if not (5.0 <= k100 <= 950.0):
        return None
    if any(x < 0.0 or x > 100.0 for x in (p100, f100, c100)):
        return None
    return {
        "kcal": round(k100, 1),
        "protein_g": round(p100, 1),
        "fat_g": round(f100, 1),
        "carbs_g": round(c100, 1),
    }


def parse_manual_food_label(raw_text: str) -> Optional[Dict[str, Any]]:
    """Разобрать ручной ввод личной этикетки: название, бренд, КБЖУ на 100 г и порцию."""
    text = _WS_RE.sub(" ", str(raw_text or "").strip())
    if not text:
        return None

    serving_g = 100.0
    work = text
    for pat in _MANUAL_SERV_PATTERNS:
        m_s = pat.search(work)
        if m_s:
            serving_g = float(m_s.group(1).replace(",", "."))
            work = (work[: m_s.start()] + " " + work[m_s.end() :]).strip()
            break
    serving_g = round(max(5.0, min(2000.0, serving_g)), 1)

    split_match = (
        _MANUAL_SPLIT_100_RE.search(work)
        or _MANUAL_SPLIT_SEP_RE.search(work)
        or _MANUAL_SPLIT_KCAL_RE.search(work)
        or _MANUAL_SPLIT_4NUM_RE.search(work)
    )
    if not split_match:
        return None

    title_raw = work[: split_match.start()].strip(" ,;|—–-")
    macro_part = work[split_match.start() :].lstrip(" ,;|—–-")
    per_100g = parse_label_macros_text(macro_part)
    if not per_100g:
        return None

    brand = ""
    m_brand = _BRAND_PARENS_RE.search(title_raw)
    if m_brand:
        cand = m_brand.group(1).strip()
        if not _BRAND_NUM_UNIT_RE.match(cand):
            brand = cand[:60]
            title_raw = (title_raw[: m_brand.start()] + " " + title_raw[m_brand.end() :]).strip()

    clean_title = _WS_RE.sub(" ", title_raw).strip(" ,;|—–-")
    if len(clean_title) < 2:
        return None
    name_key = nutrition_web.normalize_food_query(clean_title) or clean_title.casefold()
    return {
        "title": clean_title[:80],
        "brand": brand,
        "name_key": name_key,
        "per_100g": per_100g,
        "default_serving_g": serving_g,
    }


_DRINK_PREFIX_RE = re.compile(
    r"(?iu)^(?:я\s+|только\s+что\s+|ещ[её]\s+)*"
    r"(?:запивал[аи]?\s+(?:это|всё|все)?|выпил[аи]?|попил[аи]?|пью|съел[аи]?)\s*"
)
_MEAL_PARTS_SPLIT_RE = re.compile(r"[,;\n]+|\.\s+|\s+\+\s+|\s+и\s+")
_ZERO_CAL_EXPLICIT_RE = re.compile(
    r"(?iu)(?:\bбез\s+калор\w*|\bноль\s+калор\w*|\b0\s*(?:ккал|kcal|калор\w*)|\bzero\s*kcal\b)"
)
_ZERO_SUGAR_QUALIFIER_RE = re.compile(
    r"(?iu)(?:\bбез\s+(?:добавленн\w+\s+)?сахар\w*|\bзеро\b|\bzero\b|\bлайт\b|\blight\b|"
    r"\bsugar[\s-]*free\b|\bno[\s-]*sugar\b|\bпепси\s+макс\b|\bpepsi\s+max\b)"
)
_ZERO_CAL_DRINK_RE = re.compile(
    r"(?iu)\b(?:кол[аеуыо]й?|кок[аеу]-?кол\w*|coca[\s-]*cola|пепси|pepsi|спрайт|sprite|"
    r"фанта|fanta|газировк\w*|лимонад\w*|энергетик\w*|напит\w*|ча[йюяе]|кофе|вод[аыу]|"
    r"минералк\w*|американо|эспрессо|тоник\w*|айс[\s-]*ти|icetea)\b"
)
_PURE_ZERO_DRINK_RE = re.compile(
    r"(?iu)\b(?:вод[аыу]|минералк\w*|минеральн\w+\s+вод\w*|боржоми|ессентуки|"
    r"американо|эспрессо|ч[её]рн\w+\s+кофе)\b"
)
_CALORIC_DRINK_ADDIN_RE = re.compile(
    r"(?iu)(?:\bсо?\s+(?:молок\w*|сливк\w*|сгущ\w*|сироп\w*|м[её]д\w*|сахар\w*|пенк\w*|морожен\w*|пломбир\w*)|"
    r"\b(?:латте|капучино|раф|смузи|коктейл\w*|горяч\w+\s+шоколад\w*|какао|матча)\b)"
)
_ZERO_DRINK_KEY_ALLOWLIST = {None, "вода", "кипяток", "чай", "кофе", "кола", "лимонад", "лимон"}


def _clean_drink_title(raw_text: str, title_hint: str = "") -> str:
    hint = str(title_hint or "").strip()
    if len(hint) >= 3:
        return hint[:70]
    cleaned = _DRINK_PREFIX_RE.sub("", str(raw_text or "").strip()).strip(" .,-:")
    return (cleaned or str(raw_text or "").strip())[:70]


def _parse_zero_calorie_drink(raw_text: str, title_hint: str = "") -> Optional[Dict[str, Any]]:
    """Распознать напиток без калорий/сахара (кола зеро, вода, чай/американо без сахара и т.п.)."""
    text = _WS_RE.sub(" ", str(raw_text or "").strip())
    if not text:
        return None
    low = text.casefold().replace("ё", "е")
    stripped = _strip_negated_modifiers(low)
    if _CALORIC_DRINK_ADDIN_RE.search(stripped):
        return None

    parts = [p.strip() for p in _MEAL_PARTS_SPLIT_RE.split(stripped) if p.strip()]
    for part in parts or [stripped]:
        if _match_nutrition_key(part) not in _ZERO_DRINK_KEY_ALLOWLIST:
            return None

    has_explicit_zero = bool(_ZERO_CAL_EXPLICIT_RE.search(low))
    has_drink_word = bool(_ZERO_CAL_DRINK_RE.search(low))
    has_zero_sugar = bool(_ZERO_SUGAR_QUALIFIER_RE.search(low))
    has_pure_zero_drink = bool(_PURE_ZERO_DRINK_RE.search(low))

    if not (
        (has_explicit_zero and (has_drink_word or bool(parts)))
        or (has_drink_word and has_zero_sugar)
        or has_pure_zero_drink
    ):
        return None

    return {
        "title": _clean_drink_title(text, title_hint=title_hint),
        "meal_slot": "snack",
        "kcal": 0,
        "protein_g": 0.0,
        "fat_g": 0.0,
        "carbs_g": 0.0,
        "estimated": False,
        "needs_clarification": False,
        "clarification_question": "",
    }
