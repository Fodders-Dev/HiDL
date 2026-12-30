"""Чистые константы, нормализация единиц/ингредиентов и матчинг рецептов для kitchen_ai.

Модуль без БД, сетевых/файловых I/O и без aiogram (вынесен из services/kitchen_ai.py).
"""

from __future__ import annotations

import datetime
from functools import lru_cache
import math
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from utils.pantry import format_quantity
_PARENS_RE = re.compile(r"[()]")
_WS_RE = re.compile(r"\s+")
_SPLIT_ALT_RE = re.compile(r"\s*/\s*|\s+или\s+")
_WORD_TOKEN_RE = re.compile(r"[a-zа-я0-9]+")
_MEAL_SEGMENT_SPLIT_RE = re.compile(
    r"\s*(?:,|;|\+|\n|\s+и\s+|\s+с\s+|\s+со\s+|\s+на\s+)\s*",
    re.IGNORECASE,
)
_BOOSTER_WEIGHT_TAIL_RE = re.compile(
    r"\s+\d+(?:[.,]\d+)?\s*(?:г|кг|мл|л|шт)\b.*$",
    re.IGNORECASE,
)
_LITER_WORD_RE = re.compile(r"литр\w*")
_PANTRY_UNIT_PAT = (
    r"(?:кг|kg|г|гр|мл|ml|л|литр(?:а|ов)?|шт|штук(?:и)?|уп|пач(?:ка|ки|ек)?|бан(?:ка|ки|ок)?)"
)
_PANTRY_TAIL_RE = re.compile(
    rf"^(.+?)\s+(\d+(?:[.,]\d+)?)\s*({_PANTRY_UNIT_PAT})\.?$",
    re.IGNORECASE,
)
_PANTRY_NUM_TAIL_RE = re.compile(r"^(.+?)\s+(\d+(?:[.,]\d+)?)$")
_PANTRY_HEAD_RE = re.compile(
    rf"^(\d+(?:[.,]\d+)?)\s*({_PANTRY_UNIT_PAT})\.?\s+(.+)$",
    re.IGNORECASE,
)
_BULK_SPLIT_RE = re.compile(r"[,;\n]+")


DIET_TAGS: Dict[str, Optional[Set[str]]] = {
    "omnivore": None,
    "vegetarian": {"vegetarian", "vegan"},
    "vegan": {"vegan"},
}

MEAL_SLOT_LABELS: Dict[str, str] = {
    "breakfast": "завтрак",
    "lunch": "обед",
    "dinner": "ужин",
}

ENERGY_MODES: Dict[str, str] = {
    "low": "⚡ До 15м",
    "normal": "🍳 20–30м",
    "shop": "🛒 +1–2",
}

STAPLE_INGREDIENTS: Set[str] = {
    "вода",
    "соль",
    "сахар",
    "перец",
    "черный перец",
    "чёрный перец",
    "перец черный",
    "специи",
    "приправа",
    "приправы",
    "корица",
    "карри",
    "паприка",
    "паприка копченая",
    "паприка копчёная",
    "куркума",
    "кипяток",
}

_CANONICAL_ALIASES: List[Tuple[str, Tuple[str, ...]]] = [
    ("peanut_butter", ("арахисовая паста", "арахисов")),
    ("tomato_paste", ("томатная паста", "пассата")),
    ("oil_butter", ("масло сливочное", "сливочное масло")),
    (
        "oil_veg",
        (
            "масло растительное",
            "растительное масло",
            "масло оливковое",
            "оливковое масло",
            "подсолнечное масло",
            "масло подсолнечное",
            "масло для жарки",
            "масло кунжутное",
            "кунжутное масло",
        ),
    ),
    ("milk_coconut", ("кокосовое молоко",)),
    ("oat_yogurt", ("йогурт овсяный", "овсяный йогурт", "йогурт nemoloko", "растительный йогурт")),
    (
        "milk_oat",
        (
            "овсяное молоко",
            "молоко овсяное",
            "напиток овсяный",
            "овсяный напиток",
            "немолоко",
            "nemoloko",
            "растительное молоко",
            "соевое молоко",
            "миндальное молоко",
        ),
    ),
    ("oat_cream", ("овсяные сливки", "растительные сливки")),
    ("milk_dairy", ("молоко",)),
    ("green_beans", ("стручковая фасоль", "фасоль стручковая")),
    ("beans", ("фасоль",)),
    ("chickpea", ("нут",)),
    ("lentils", ("чечевица",)),
    ("oats", ("овсянка", "овсяные хлопья", "хлопья овсяные", "геркулес")),
    ("rice", ("рис",)),
    ("buckwheat", ("гречка", "гречневая", "греча")),
    ("pasta", ("макароны", "спагетти", "паста", "пенне", "фузилли")),
    ("tofu", ("тофу",)),
    ("tomato", ("помидор", "помидоры", "томат", "томаты")),
    ("cucumber", ("огурец", "огурцы")),
    ("potato", ("картофель", "картошка")),
    ("zucchini", ("цукини", "кабачок", "кабачки")),
    ("onion", ("лук", "луковиц")),
    ("garlic", ("чеснок",)),
    ("carrot", ("морковь", "морковка")),
    ("cauliflower", ("цветная капуста",)),
    ("cabbage", ("капуста",)),
    ("mushrooms", ("шампиньоны", "грибы")),
    ("herbs", ("зелень", "укроп", "петрушка", "кинза")),
    ("bread", ("хлеб", "батон", "чиабатта", "тост")),
    ("flatbread", ("лаваш", "тортилья", "тортильи", "пита")),
    ("veggies", ("овощная смесь", "овощи")),
    ("lemon", ("лимон", "лимонный сок")),
    ("egg", ("яйцо", "яйца")),
    ("pepper_bell", ("болгарский перец", "перец сладкий")),
    ("soy_sauce", ("соевый соус",)),
    ("soy_meat", ("соевое мясо", "соевый фарш", "соевый гуляш", "соевый текстурат")),
    ("spinach", ("шпинат",)),
    ("sweet_chili", ("сладкий чили",)),
    ("sweet_sour", ("кисло-сладкий соус", "кисло сладкий соус")),
    ("teriyaki", ("соус терияки", "терияки")),
    ("ketchup", ("кетчуп",)),
    ("vegan_patty", ("веганские котлеты", "веган котлеты", "растительные котлеты")),
    ("broccoli", ("брокколи",)),
    ("banana", ("банан",)),
    ("berries", ("ягоды",)),
    ("avocado", ("авокадо",)),
    ("hummus", ("хумус",)),
    ("cheese", ("сыр",)),
]

_ING_NOUN_ENDINGS = (
    "иями", "ями", "ами", "ого", "ему", "ыми", "ими",
    "ее", "ие", "ые", "ое", "ей", "ой", "ий", "ый",
    "ам", "ям", "ах", "ях", "ом", "ем", "ым", "им",
    "ую", "юю", "ая", "яя", "ою", "ею",
    "ов", "ев", "ия", "ья", "ье",
    "а", "я", "у", "ю", "е", "о", "ы", "и", "ь", "й",
)


def _ing_stem(word: str) -> str:
    """Стем ингредиента с безопасными окончаниями (не режет «-ли» у «фасоли», «брокколи» и т.п.)."""
    w = (word or "").strip().casefold().replace("ё", "е")
    if len(w) >= 4:
        for end in _ING_NOUN_ENDINGS:
            if w.endswith(end) and len(w) - len(end) >= 3:
                w = w[: -len(end)]
                break
    if len(w) >= 4 and w.endswith("ь"):
        w = w[:-1]
    return w


_CANONICAL_ALIAS_RULES: Tuple[Tuple[str, Tuple[Tuple[str, Tuple[str, ...], str], ...]], ...] = tuple(
    (
        key,
        tuple(
            (
                pat.replace("ё", "е"),
                tuple(pat.replace("ё", "е").split()),
                _ing_stem(pat.replace("ё", "е")) if " " not in pat.replace("ё", "е") else "",
            )
            for pat in patterns
        ),
    )
    for key, patterns in _CANONICAL_ALIASES
)

_MODIFIER_WORDS = {
    "варёный",
    "вареный",
    "варёная",
    "вареная",
    "варёной",
    "вареной",
    "готовый",
    "готовая",
    "готовой",
    "консервированный",
    "консервированная",
    "консервированной",
    "консервированного",
    "замороженные",
    "замороженная",
    "замороженной",
    "свежий",
    "свежая",
    "свежая",
    "свежей",
    "свежих",
    "свежие",
    "молодые",
    "спелый",
    "спелая",
    "белый",
    "белая",
    "белой",
    "белого",
    "красный",
    "красная",
    "красной",
    "белокочанная",
    "репчатый",
    "черри",
    "собственном",
    "соку",
    "колотый",
    "чёрная",
    "черная",
    "чёрный",
    "черный",
    "цельнозерновой",
    "цельнозерновая",
    "любые",
    "греческий",
    "суповой",
    "набор",
    "филе",
    "фарш",
    "молотый",
    "молотая",
    "молотые",
    "жареный",
    "жареная",
    "жареной",
    "тушеный",
    "тушеная",
    "очищенный",
    "очищенная",
    "очищенной",
    "сушеный",
    "сушеная",
}

_MODIFIER_STEMS: Set[str] = {
    _ing_stem(w)
    for w in _MODIFIER_WORDS
    if _ing_stem(w) not in {"сыр", "сок", "фил", "фарш"}
}


def recipe_allowed_for_profile(recipe: Dict[str, Any], profile: str) -> bool:
    """Проверить, подходит ли рецепт под диету пользователя."""
    tags = set(recipe.get("tags") or [])
    allowed = DIET_TAGS.get(profile)
    if allowed is None:
        return True
    return bool(tags.intersection(allowed))


def infer_meal_slot(local_hour: int) -> str:
    """Определить текущий слот приёма пищи по локальному часу."""
    if 5 <= local_hour < 11:
        return "breakfast"
    if 11 <= local_hour < 16:
        return "lunch"
    return "dinner"


def scale_qty(qty: float, factor: float, unit: str) -> float:
    """Масштабировать количество ингредиента на нужное число порций."""
    val = float(qty or 0) * float(factor)
    unit_l = (unit or "").strip().lower()
    if unit_l in {"г", "g", "гр", "мл", "ml"}:
        return float(int(round(val)))
    if unit_l in {"кг", "kg", "л", "l"}:
        return round(val, 2)
    if unit_l in {"шт", "piece", "pieces"}:
        return float(int(math.ceil(val - 1e-9)))
    return round(val, 2)


def unit_kind(unit: str) -> str:
    u = (unit or "").strip().lower().rstrip(".")
    if u in {"г", "гр", "g", "грамм", "грамма", "граммов", "грам", "kg", "кг", "килограмм", "килограмма", "килограммов", "кило"}:
        return "weight"
    if u in {"мл", "ml", "миллилитр", "миллилитра", "миллилитров", "л", "l", "литр", "литра", "литров"}:
        return "volume"
    if u in {"шт", "штука", "штуки", "штук", "штучки", "штучек", "piece", "pieces", "pcs"}:
        return "count"
    return "other"


def to_base(amount: float, unit: str) -> Tuple[float, str]:
    kind = unit_kind(unit)
    u = (unit or "").strip().lower().rstrip(".")
    val = float(amount or 0)
    if kind == "weight":
        return (val * 1000.0 if u in {"kg", "кг", "килограмм", "килограмма", "килограммов", "кило"} else val), kind
    if kind == "volume":
        return (val * 1000.0 if u in {"л", "l", "литр", "литра", "литров"} else val), kind
    return val, kind


def from_base(amount_base: float, unit: str) -> float:
    kind = unit_kind(unit)
    u = (unit or "").strip().lower().rstrip(".")
    val = float(amount_base or 0)
    if kind == "weight" and u in {"kg", "кг", "килограмм", "килограмма", "килограммов", "кило"}:
        return val / 1000.0
    if kind == "volume" and u in {"л", "l", "литр", "литра", "литров"}:
        return val / 1000.0
    return val


def _estimate_recipe_qty_in_base(
    ing_name: str, qty: float, unit: str, target_kind: str
) -> Optional[float]:
    """Оценить бытовую меру ингредиента в граммах или мл для списания."""
    if target_kind not in {"weight", "volume"}:
        return None
    q = max(0.0, float(qty or 0))
    if q <= 0:
        q = 1.0
    u = (unit or "").strip().casefold().replace("ё", "е")
    n_low = (ing_name or "").strip().casefold().replace("ё", "е")

    if "ч.л" in u or "ч. л" in u or u in {"tsp", "чл"}:
        is_spice = any(
            k in n_low
            for k in ("соль", "куркум", "карри", "паприк", "перец", "кориц", "кориандр", "орегано", "базилик", "спец", "сушен")
        )
        return round((3.0 if is_spice else 5.0) * q, 2)
    if "ст.л" in u or "ст. л" in u or u in {"tbsp", "стл"}:
        is_dense = any(k in n_low for k in ("хумус", "паст", "тахини", "томатн"))
        return round((25.0 if is_dense else 15.0) * q, 2)
    if "щеп" in u:
        return round(1.0 * q, 2)
    if "зуб" in u:
        return round(5.0 * q, 2)
    if "стакан" in u or "cup" in u:
        return round((200.0 if target_kind == "volume" else 160.0) * q, 2)
    if "банк" in u:
        return round(400.0 * q, 2)
    if "порц" in u:
        return round(120.0 * q, 2)
    if unit_kind(u) == "count" or any(tok in u for tok in ("ломт", "лист", "кусоч")):
        if any(k in n_low for k in ("хлеб", "ломт", "тост", "батон")):
            return round(35.0 * q, 2)
        if any(k in n_low for k in ("лаваш", "тортиль", "лепеш")):
            return round(100.0 * q, 2)
        if any(k in n_low for k in ("лимон", "лайм")):
            return round(80.0 * q, 2)
        if any(k in n_low for k in ("помидор", "томат", "огур", "авокадо", "банан", "яблок", "перец", "хурм")):
            return round(130.0 * q, 2)
        if any(k in n_low for k in ("лук", "морков", "карто", "свекл")):
            return round(100.0 * q, 2)
        if "чеснок" in n_low:
            return round(50.0 * q, 2)
        return round(100.0 * q, 2)
    return None


@lru_cache(maxsize=4096)
def _clean_ing_text(text: str) -> str:
    s = (text or "").strip().casefold().replace("ё", "е")
    s = _PARENS_RE.sub(" ", s)
    s = _WS_RE.sub(" ", s).strip()
    return s


@lru_cache(maxsize=4096)
def _split_alternatives(name: str) -> Tuple[str, ...]:
    cleaned = _clean_ing_text(name)
    if not cleaned:
        return ()
    parts = _SPLIT_ALT_RE.split(cleaned)
    return tuple(p.strip() for p in parts if p.strip())


@lru_cache(maxsize=4096)
def _canonical_key(single_name: str) -> Optional[str]:
    norm = _clean_ing_text(single_name)
    if not norm:
        return None
    norm_tokens = norm.split()
    norm_token_set = set(norm_tokens)
    norm_stems = {_ing_stem(nt) for nt in norm_tokens}
    for key, rules in _CANONICAL_ALIAS_RULES:
        for pat_norm, pat_tokens, pat_stem in rules:
            if pat_norm == norm:
                return key
            if len(pat_tokens) > 1:
                if all(pt in norm or _ing_stem(pt) in norm_stems for pt in pat_tokens):
                    return key
            elif pat_norm in norm_token_set or pat_stem in norm_stems:
                # Не даём одиночному «молоко» перехватить растительное/кокосовое молоко,
                # а «паста» — арахисовую или томатную пасту.
                if key == "milk_dairy" and any(q in norm for q in ("кокос", "овсян", "растительн", "соев", "миндал")):
                    continue
                if key == "pasta" and any(q in norm for q in ("арахис", "томат")):
                    continue
                if key == "tomato" and "паст" in norm:
                    continue
                return key
    return None


@lru_cache(maxsize=4096)
def _meaningful_stems(single_name: str) -> Tuple[str, ...]:
    norm = _clean_ing_text(single_name)
    all_words = _WORD_TOKEN_RE.findall(norm)
    words = [
        w for w in all_words
        if w not in _MODIFIER_WORDS and _ing_stem(w) not in _MODIFIER_STEMS
    ]
    if not words:
        words = all_words
    return tuple(_ing_stem(w) or w for w in words if len(w) >= 2)


@lru_cache(maxsize=4096)
def is_staple_ingredient(name: str) -> bool:
    """Проверить, относится ли ингредиент к базовым специям/воде, которые не нужно докупать."""
    alts = _split_alternatives(name)
    if not alts:
        return True
    # Если среди альтернатив есть только базовые продукты (например «вода», «соль»), считаем базовым;
    # если «вода или растительное молоко», достаточно считать, что вода всегда есть дома.
    for alt in alts:
        if alt in STAPLE_INGREDIENTS:
            return True
        stems = _meaningful_stems(alt)
        if stems and all(st in {"вод", "сол", "сахар", "перец", "кориц", "карр", "паприк", "куркум"} for st in stems):
            return True
    return False


def is_dry_legume_item(name: str) -> bool:
    """Вернуть True, если продукт в холодильнике — сухие/неготовые бобовые (требуют замачивания и долгой варки)."""
    low = str(name or "").casefold().replace("ё", "е")
    if not low:
        return False
    if "сух" in low and any(k in low for k in ("фасол", "нут", "горох")):
        return True
    return "колот" in low and "горох" in low


def recipe_expects_ready_legume(recipe: Dict[str, Any], ing_name: str) -> bool:
    """Вернуть True, если рецепт ожидает готовую/консервированную фасоль, нут или горох, а не сухую."""
    low = str(ing_name or "").casefold().replace("ё", "е")
    if not any(k in low for k in ("фасол", "нут", "горох")):
        return False
    if "сух" in low or "стручк" in low or "колот" in low:
        return False
    if any(k in low for k in ("консерв", "варен", "в томате")):
        return True
    try:
        t_min = int(recipe.get("time_minutes") or 25)
    except (TypeError, ValueError):
        t_min = 25
    return t_min <= 25


def detect_recipe_prep_warning(recipe: Dict[str, Any]) -> Optional[str]:
    """Определить, нужна ли рецепту предварительная подготовка заранее (замачивание, на ночь, маринад, разморозка)."""
    steps = [str(s) for s in (recipe.get("steps") or []) if s]
    blob = " ".join([str(recipe.get("title") or ""), str(recipe.get("desc") or ""), *steps]).casefold().replace("ё", "е")
    if not blob:
        return None
    if "на ночь" in blob or "с вечера" in blob:
        return "Подготовка с вечера (на ночь)"
    if "замоч" in blob or "замачив" in blob:
        return "Нужно замочить заранее"
    if "маринов" in blob:
        return "Нужно замариновать заранее"
    if "размороз" in blob:
        return "Нужно разморозить заранее"
    return None


_PREPARED_DISH_MARKERS: Tuple[str, ...] = (
    "блинчик", "блин", "пельмен", "вареник", "котлет", "наггетс",
    "фрикадел", "сырник", "пирож", "шаурм", "сэндвич", "бутерброд",
    "борщ", "пицц", "паштет", "йогурт", "батончик", "бургер",
)


def _has_prepared_dish_marker(text: str) -> str:
    low = _clean_ing_text(text)
    for marker in _PREPARED_DISH_MARKERS:
        if marker in low:
            return marker
    return ""


@lru_cache(maxsize=16384)
def ingredients_match(name_a: str, name_b: str) -> bool:
    """Сопоставить два названия ингредиентов по синонимам и русским основам."""
    alts_a = _split_alternatives(name_a)
    alts_b = _split_alternatives(name_b)
    if not alts_a or not alts_b:
        return False

    for a in alts_a:
        for b in alts_b:
            if a == b:
                return True
            ma = _has_prepared_dish_marker(a)
            mb = _has_prepared_dish_marker(b)
            if bool(ma) != bool(mb):
                # Не матчим сырой ингредиент («растительный фарш») с готовым полуфабрикатом («блинчики с фаршем»)
                continue
            ca = _canonical_key(a)
            cb = _canonical_key(b)
            if ca and cb:
                if ca == cb:
                    return True
                continue
            # Если только одна сторона попала в жёсткую группу типа butter vs oil_veg, не путаем
            if (ca in {"oil_butter", "oil_veg", "peanut_butter", "tomato_paste", "milk_coconut", "milk_oat"} or
                cb in {"oil_butter", "oil_veg", "peanut_butter", "tomato_paste", "milk_coconut", "milk_oat"}):
                if ca != cb:
                    continue
            sa = _meaningful_stems(a)
            sb = _meaningful_stems(b)
            if not sa or not sb:
                continue
            set_a, set_b = set(sa), set(sb)
            if set_a == set_b:
                return True
            # Если одна основа полностью входит в более подробное описание (с учётом уже проверенных групп)
            if set_a.issubset(set_b) or set_b.issubset(set_a):
                return True
            if a in b or b in a:
                return True
    return False


def _is_pantry_item_fresh(item: Dict[str, Any], local_today: Optional[str]) -> bool:
    """Вернуть True, если у продукта не истёк срок годности (expires_at >= local_today или не задан)."""
    if not local_today:
        return True
    exp_raw = str(item.get("expires_at") or "").strip()[:10]
    if not exp_raw:
        return True
    try:
        return datetime.date.fromisoformat(exp_raw) >= datetime.date.fromisoformat(local_today[:10])
    except ValueError:
        return True


def match_recipe_to_pantry(
    recipe: Dict[str, Any],
    pantry_items: List[Dict[str, Any]],
    *,
    servings: Optional[int] = None,
    local_today: Optional[str] = None,
) -> Dict[str, Any]:
    """Сопоставить ингредиенты рецепта с текущим холодильником с учётом количества."""
    eff_pantry = (
        [p for p in pantry_items if _is_pantry_item_fresh(p, local_today)]
        if local_today
        else pantry_items
    )
    base_servings = int(recipe.get("base_servings") or 1) or 1
    eff_servings = max(1, int(servings or base_servings))
    factor = eff_servings / base_servings

    have: List[Dict[str, Any]] = []
    missing: List[Dict[str, Any]] = []
    staples: List[Dict[str, Any]] = []
    total_non_staple = 0
    matched_score = 0.0

    for ing in recipe.get("ingredients") or []:
        if not isinstance(ing, dict):
            continue
        ing_name = str(ing.get("name") or "").strip()
        if not ing_name:
            continue
        unit = str(ing.get("unit") or "").strip()
        needed_qty = scale_qty(float(ing.get("qty") or 0), factor, unit)
        if needed_qty <= 0:
            needed_qty = 1.0

        if is_staple_ingredient(ing_name):
            staples.append({"name": ing_name, "qty": needed_qty, "unit": unit})
            continue

        total_non_staple += 1
        expects_ready_leg = recipe_expects_ready_legume(recipe, ing_name)
        matching_rows = [
            p for p in eff_pantry
            if ingredients_match(ing_name, str(p.get("name") or ""))
            and float(p.get("amount") or 0) > 1e-6
            and not (expects_ready_leg and is_dry_legume_item(str(p.get("name") or "")))
        ]
        matched_pantry = matching_rows[0] if matching_rows else None
        if not matched_pantry:
            missing.append({"name": ing_name, "qty": needed_qty, "unit": unit})
            continue

        p_unit = str(matched_pantry.get("unit") or "")
        need_base, kind_n = to_base(needed_qty, unit)
        total_have_base = 0.0
        compatible_found = False
        for mp in matching_rows:
            mp_amt = float(mp.get("amount") or 0)
            mp_unit = str(mp.get("unit") or "")
            hb, kh = to_base(mp_amt, mp_unit)
            if kind_n == kh and kind_n != "other":
                total_have_base += hb
                compatible_found = True

        if compatible_found and total_have_base + 1e-6 < need_base:
            short_qty = round(from_base(need_base - total_have_base, unit or "г"), 2)
            if total_have_base >= need_base * 0.2:
                matched_score += 0.5
                have.append(
                    {
                        "name": ing_name,
                        "qty": round(from_base(total_have_base, unit or "г"), 2),
                        "unit": unit,
                        "pantry_id": int(matched_pantry["id"]),
                        "pantry_name": str(matched_pantry.get("name") or ing_name),
                        "pantry_amount": float(matched_pantry.get("amount") or 0),
                        "pantry_unit": p_unit,
                    }
                )
            missing.append({"name": ing_name, "qty": max(0.01, short_qty), "unit": unit})
        else:
            matched_score += 1.0
            have.append(
                {
                    "name": ing_name,
                    "qty": needed_qty,
                    "unit": unit,
                    "pantry_id": int(matched_pantry["id"]),
                    "pantry_name": str(matched_pantry.get("name") or ing_name),
                    "pantry_amount": float(matched_pantry.get("amount") or 0),
                    "pantry_unit": p_unit,
                }
            )

    coverage = (matched_score / total_non_staple) if total_non_staple > 0 else 1.0
    return {
        "have": have,
        "missing": missing,
        "staples": staples,
        "coverage": coverage,
        "servings": eff_servings,
    }


def _recipe_matches_excluded_terms(recipe: Dict[str, Any], excluded_terms: Iterable[str]) -> bool:
    terms = [t.strip().lower() for t in excluded_terms if t and t.strip()]
    if not terms:
        return False
    parts = [str(recipe.get("title") or ""), str(recipe.get("desc") or "")]
    for ing in recipe.get("ingredients") or []:
        if isinstance(ing, dict):
            parts.append(str(ing.get("name") or ""))
    haystack = " ".join(parts).casefold().replace("ё", "е")
    return any(t in haystack for t in terms)


def _merge_missing_items(
    items: Iterable[Dict[str, Any]],
    *,
    preserve_staples: bool = False,
) -> List[Dict[str, Any]]:
    """Объединить повторяющиеся недостающие ингредиенты."""
    merged: List[Dict[str, Any]] = []
    for raw in items:
        name = str(raw.get("name") or "").strip()
        if not name or (not preserve_staples and is_staple_ingredient(name)):
            continue
        qty = float(raw.get("qty") or 1.0)
        unit = str(raw.get("unit") or "шт").strip() or "шт"

        target = next((m for m in merged if ingredients_match(m["name"], name)), None)
        if target is None:
            merged.append({"name": name, "qty": qty, "unit": unit})
            continue

        k1 = unit_kind(target["unit"])
        k2 = unit_kind(unit)
        if k1 == k2 and k1 != "other":
            b1, _ = to_base(float(target["qty"]), target["unit"])
            b2, _ = to_base(qty, unit)
            target["qty"] = round(from_base(b1 + b2, target["unit"]), 2)
        elif k1 == k2 and k1 == "other" and (target["unit"] or "").strip().lower() == (unit or "").strip().lower():
            target["qty"] = round(float(target["qty"] or 0) + qty, 2)
    return merged


def _pantry_covers_item(pantry: List[Dict[str, Any]], name: str, qty: float, unit: str) -> bool:
    """Проверить, хватает ли продукта в холодильнике на требуемое количество."""
    matches = [p for p in pantry if ingredients_match(name, str(p.get("name") or "")) and float(p.get("amount") or 0) > 1e-6]
    if not matches:
        return False
    need_base, kind_n = to_base(qty, unit)
    total_have = 0.0
    any_compatible = False
    for p in matches:
        p_amt = float(p.get("amount") or 0)
        p_unit = str(p.get("unit") or "шт")
        hb, kh = to_base(p_amt, p_unit)
        if kind_n == kh and kind_n != "other":
            total_have += hb
            any_compatible = True
        elif kind_n == "other" and unit.strip().lower() == p_unit.strip().lower():
            total_have += p_amt
            any_compatible = True
    if any_compatible:
        if kind_n == "other":
            return total_have + 1e-6 >= float(qty or 1.0)
        return total_have + 1e-6 >= need_base
    # Разные несовместимые единицы (например, банка/бутылка в холодильнике vs граммы в рецепте) — считаем покрытым
    return True


_COUNT_WORDS_MAP: Dict[str, float] = {
    "пол": 0.5,
    "половина": 0.5,
    "половину": 0.5,
    "половинка": 0.5,
    "половинку": 0.5,
    "один": 1.0,
    "одно": 1.0,
    "одна": 1.0,
    "одну": 1.0,
    "пару": 2.0,
    "пара": 2.0,
    "два": 2.0,
    "две": 2.0,
    "три": 3.0,
    "четыре": 4.0,
    "пять": 5.0,
    "шесть": 6.0,
}

_PIECE_WEIGHT_G: Dict[str, float] = {
    "яблок": 180.0,
    "банан": 120.0,
    "апельсин": 200.0,
    "груш": 170.0,
    "авокад": 180.0,
    "помидор": 120.0,
    "томат": 120.0,
    "огур": 120.0,
    "картоф": 130.0,
    "картош": 130.0,
    "лук": 100.0,
    "морков": 100.0,
    "яйц": 60.0,
    "перец": 150.0,
    "киви": 80.0,
    "мандарин": 80.0,
    "лимон": 100.0,
    "персик": 140.0,
    "блинчик": 70.0,
    "тост": 35.0,
    "хлеб": 35.0,
    "лаваш": 90.0,
}

_UNIT_ALIAS_RX = (
    r"(?:кг|kg|гр?\.?|грамм\w*|мл|ml|л|l|шт\.?|штук\w*|ст\.?\s*л\.?|ч\.?\s*л\.?|"
    r"столов\w*\s+лож\w*|чайн\w*\s+лож\w*|лож(?:ка|ки|ку|ек))"
)
_NUM_OR_WORD_RX = (
    r"(?:(?P<num>\d+(?:[.,]\d+)?)|"
    r"(?P<word>половинка|половинку|половина|половину|пол|один|одно|одна|одну|"
    r"пару|пара|два|две|три|четыре|пять|шесть))"
)
_QTY_EXTRACT_RE = re.compile(
    rf"(?iu)(?<![a-zа-я0-9]){_NUM_OR_WORD_RX}(?:\s+(?P<unit>{_UNIT_ALIAS_RX}))?(?![a-zа-я0-9])"
)


def _norm_deduct_unit(raw_unit: str) -> str:
    u = _WS_RE.sub(" ", (raw_unit or "").strip().lower()).rstrip(".")
    if not u:
        return ""
    if u in {"кг", "kg"}:
        return "kg"
    if u in {"г", "гр", "g"} or u.startswith("грамм"):
        return "g"
    if u in {"мл", "ml"}:
        return "ml"
    if u in {"л", "l"}:
        return "l"
    if u in {"ч л", "ч.л", "ч. л"} or "чайн" in u:
        return "ч. л."
    if u in {"ст л", "ст.л", "ст. л"} or "столов" in u or u.startswith("лож"):
        return "ст. л."
    if u == "шт" or u.startswith("штук"):
        return "шт"
    return u


def parse_requested_deduct_qty(raw_text: str) -> Tuple[Optional[float], str]:
    """Извлечь явно запрошенное количество и единицу списания; (None, '') если не указано."""
    txt = (raw_text or "").strip().casefold().replace("ё", "е")
    if not txt:
        return None, ""
    best: Optional[Tuple[float, str]] = None
    for m in _QTY_EXTRACT_RE.finditer(txt):
        raw_num = m.group("num")
        raw_word = m.group("word")
        unit_raw = m.group("unit") or ""
        if raw_num:
            try:
                qty = float(raw_num.replace(",", "."))
            except ValueError:
                continue
        else:
            qty = _COUNT_WORDS_MAP.get((raw_word or "").lower(), 0.0)
        if qty <= 0:
            continue
        unit = _norm_deduct_unit(unit_raw)
        if unit or best is None:
            best = (qty, unit)
            if unit:
                return best
    return best or (None, "")


def _estimate_piece_weight_g(name: str) -> float:
    low = (name or "").strip().casefold().replace("ё", "е")
    for stem, grams in _PIECE_WEIGHT_G.items():
        if stem in low:
            return grams
    return 150.0


def compute_pantry_deduct_amount(
    pantry_item: Dict[str, Any],
    req_qty: Optional[float],
    req_unit: str,
    *,
    default_single: bool = False,
) -> Optional[float]:
    """Пересчитать запрошенное количество списания в единицы хранения в холодильнике.

    Возвращает None, если нужно удалить позицию целиком (когда количество не задано и default_single=False).
    """
    cur_amt = float(pantry_item.get("amount") or 0.0)
    p_unit = str(pantry_item.get("unit") or "шт").strip()
    p_name = str(pantry_item.get("name") or "")
    _, kind_p = to_base(cur_amt, p_unit)

    if req_qty is None:
        if not default_single:
            return None
        if kind_p == "count":
            deduct = 1.0
        elif kind_p == "weight":
            deduct = from_base(_estimate_piece_weight_g(p_name), p_unit)
        elif kind_p == "volume":
            deduct = from_base(200.0, p_unit)
        else:
            deduct = 0.2
    else:
        u = _norm_deduct_unit(req_unit)
        if u == "ст. л.":
            if kind_p == "weight":
                deduct = from_base(15.0 * req_qty, p_unit)
            elif kind_p == "volume":
                deduct = from_base(15.0 * req_qty, p_unit)
            else:
                deduct = min(0.5, round(0.08 * req_qty, 2))
        elif u == "ч. л.":
            if kind_p in {"weight", "volume"}:
                deduct = from_base(5.0 * req_qty, p_unit)
            else:
                deduct = min(0.3, round(0.04 * req_qty, 2))
        else:
            eff_u = u or ("шт" if kind_p in {"count", "weight"} else "")
            req_base, kind_r = to_base(req_qty, eff_u)
            if kind_r == kind_p and kind_p != "other":
                deduct = from_base(req_base, p_unit)
            elif kind_r == "count" and kind_p == "weight":
                deduct = from_base(_estimate_piece_weight_g(p_name) * req_qty, p_unit)
            elif kind_r == "count" and kind_p == "volume":
                deduct = from_base(200.0 * req_qty, p_unit)
            elif kind_p == "other":
                deduct = min(0.5, max(0.1, round(0.1 * req_qty, 2)))
            else:
                deduct = req_qty

    deduct = max(0.0, round(float(deduct), 2))
    if deduct <= 0:
        deduct = 0.1 if cur_amt >= 0.1 else cur_amt
    if cur_amt > 0:
        deduct = min(cur_amt, deduct)
    return round(deduct, 2)


def _strip_qty_words_for_match(segment: str) -> str:
    txt = _QTY_EXTRACT_RE.sub(" ", (segment or "").strip())
    txt = _PARENS_RE.sub(" ", txt)
    txt = _WS_RE.sub(" ", txt).strip(" ,.-")
    return txt


_MILK_COFFEE_DRINK_RE = re.compile(
    r"(?iu)\b(?:капучино|латте|раф|флэт|матча|какао)\b"
)
_PLANT_OR_MILK_PANTRY_KW = (
    "молок",
    "nemoloko",
    "немолоко",
    "напиток овсян",
    "овсяный напиток",
    "напиток соев",
    "напиток миндал",
    "напиток кокос",
)
_NON_LIQUID_MILK_KW = ("йогурт", "сыр", "творог", "масл", "шоколад", "сгущ")


def find_pantry_matches_for_meal_text(
    pantry_items: List[Dict[str, Any]],
    meal_text: str,
    *,
    limit: int = 3,
) -> List[Dict[str, Any]]:
    """Найти продукты из холодильника, упомянутые в съеденном блюде, для 1-тап списания."""
    raw = (meal_text or "").strip()
    if not raw or not pantry_items:
        return []

    segments = [
        s.strip()
        for s in _MEAL_SEGMENT_SPLIT_RE.split(raw)
        if s and s.strip()
    ]
    if not segments:
        segments = [raw]

    matches: List[Dict[str, Any]] = []
    seen_pids: Set[int] = set()
    for seg in segments:
        req_qty, req_unit = parse_requested_deduct_qty(seg)
        seg_clean = _strip_qty_words_for_match(seg) or seg
        seg_low = seg_clean.casefold().replace("ё", "е")
        is_milk_drink = bool(_MILK_COFFEE_DRINK_RE.search(seg_low))
        for p in pantry_items:
            pid = int(p.get("id") or 0)
            cur_amt = float(p.get("amount") or 0)
            p_name = str(p.get("name") or "").strip()
            if not pid or cur_amt <= 0 or not p_name or pid in seen_pids:
                continue
            if is_staple_ingredient(p_name):
                continue
            p_low = p_name.casefold().replace("ё", "е")
            if "сгущ" in seg_low and "сгущ" not in p_low:
                continue
            if "молок" in p_low and "кофе" in seg_low and "молок" not in seg_low and not is_milk_drink:
                continue

            milk_drink_match = (
                is_milk_drink
                and not any(bad in p_low for bad in _NON_LIQUID_MILK_KW)
                and any(kw in p_low for kw in _PLANT_OR_MILK_PANTRY_KW)
            )
            if not ingredients_match(seg_clean, p_name) and not milk_drink_match:
                continue

            p_unit = str(p.get("unit") or "шт").strip()
            if milk_drink_match and not ingredients_match(seg_clean, p_name):
                if req_qty is not None and unit_kind(req_unit) == "volume":
                    drink_ml, _ = to_base(float(req_qty), req_unit)
                    milk_ml = min(300.0, max(100.0, round(drink_ml * 0.6)))
                else:
                    milk_ml = 200.0
                if unit_kind(p_unit) == "volume":
                    deduct_qty = min(cur_amt, round(from_base(milk_ml, p_unit), 2))
                else:
                    deduct_qty = compute_pantry_deduct_amount(p, milk_ml, "ml", default_single=True)
            else:
                deduct_qty = compute_pantry_deduct_amount(p, req_qty, req_unit, default_single=True)

            if deduct_qty is None or deduct_qty <= 0:
                continue
            matches.append(
                {
                    "pantry_id": pid,
                    "name": p_name,
                    "unit": p_unit,
                    "deduct_qty": deduct_qty,
                    "btn_label": f"❄️ Списать: {p_name[:20]} (−{format_quantity(deduct_qty, p_unit)})",
                }
            )
            seen_pids.add(pid)
            if len(matches) >= limit:
                return matches
    return matches


_SLOT_MACRO_SHARES: Dict[str, float] = {
    "breakfast": 0.25,
    "lunch": 0.40,
    "dinner": 0.35,
}

# (key, keywords, default_label, kcal, protein_g, fat_g, carbs_g, vegan_ok, sweet_ok, savory_ok)
_PANTRY_BOOSTER_CATALOG: Tuple[Tuple[str, Tuple[str, ...], str, int, float, float, float, bool, bool, bool], ...] = (
    ("cutlets", ("котлет", "green meat", "hichicken", "биточ", "шницел"), "растительные котлеты", 250, 22.0, 10.0, 16.0, True, False, True),
    ("hiballs", ("фрикадел", "hiballs", "тефтел"), "растительные фрикадельки", 240, 20.0, 10.0, 15.0, True, False, True),
    ("nuggets", ("наггетс",), "растительные наггетсы", 260, 16.0, 12.0, 20.0, True, False, True),
    ("seitan", ("сейтан",), "сейтан 120 г", 210, 30.0, 2.0, 14.0, True, False, True),
    ("tofu", ("тофу",), "тофу 150 г", 180, 18.0, 9.0, 4.0, True, True, True),
    ("protein_powder", ("протеин", "изолят", "protein"), "протеиновый коктейль", 120, 24.0, 1.0, 3.0, True, True, False),
    ("lentils", ("чечевиц",), "чечевица", 260, 19.0, 1.0, 44.0, True, False, True),
    ("beans", ("нут", "фасол", "эдамаме"), "фасоль/нут", 185, 11.0, 2.0, 30.0, True, False, True),
    ("peanut_butter", ("арахисовая паста", "ореховая паста", "миндаль", "грецк"), "арахисовая паста 30 г", 180, 8.0, 15.0, 6.0, True, True, False),
    ("hummus", ("хумус",), "хумус", 160, 6.0, 10.0, 12.0, True, False, True),
    ("yogurt", ("йогурт",), "растительный йогурт", 110, 3.0, 3.0, 17.0, True, True, False),
    ("seeds", ("чиа", "кунжут", "тыквенные семеч"), "семена", 115, 4.0, 9.0, 4.0, True, True, True),
    # Невеганские опции (только при profile != 'vegan')
    ("cottage_cheese", ("творог",), "творог 150 г", 165, 25.0, 4.0, 5.0, False, True, True),
    ("eggs", ("яйц",), "2 варёных яйца", 155, 13.0, 11.0, 1.0, False, False, True),
    ("poultry", ("куриц", "индейк", "филе"), "курица/индейка 140 г", 200, 31.0, 6.0, 0.0, False, False, True),
    ("fish", ("рыб", "тунец", "лосос"), "рыба/тунец 140 г", 190, 29.0, 7.0, 0.0, False, False, True),
)


_SAVORY_BREAKFAST_MARKERS = (
    "несладк",
    "гриб",
    "шампиньон",
    "соевый соус",
    "лук",
    "чеснок",
    "шпинат",
    "томат",
    "помидор",
    "хумус",
    "авокадо",
    "карри",
    "фасол",
    "нут",
    "чечевиц",
    "тофу",
    "перец черн",
)


def _is_sweet_breakfast(recipe: Dict[str, Any]) -> bool:
    blob = " ".join(
        [
            str(recipe.get("title") or ""),
            " ".join(str(i.get("name") or "") for i in (recipe.get("ingredients") or []) if isinstance(i, dict)),
        ]
    ).casefold().replace("ё", "е")
    if any(m in blob for m in _SAVORY_BREAKFAST_MARKERS):
        return False
    return any(k in blob for k in ("оладь", "блин", "овсян", "каша", "смузи", "банан", "ягод", "гранол", "сырник", "тост с арах"))


def _short_pantry_label(raw_name: str, fallback: str) -> str:
    clean = _BOOSTER_WEIGHT_TAIL_RE.sub("", str(raw_name or "").strip()).strip()
    if not clean:
        return fallback
    words = clean.split()
    if len(words) > 4:
        clean = " ".join(words[:4])
    return clean[:38]


def _match_booster_spec(name: str, *, meal_profile: str) -> Optional[Tuple[str, str, int, float, float, float, bool, bool, bool]]:
    low = str(name or "").casefold().replace("ё", "е")
    is_vegan = str(meal_profile or "omnivore").strip().lower() == "vegan"
    for spec in _PANTRY_BOOSTER_CATALOG:
        if is_vegan and not spec[7]:
            continue
        if any(kw in low for kw in spec[1]):
            return spec
    return None


def _pick_pantry_protein_booster(
    pantry: List[Dict[str, Any]],
    *,
    meal_slot: str,
    recipe: Dict[str, Any],
    meal_profile: str,
    used_boosters: Set[str],
    max_kcal: float,
) -> Optional[Dict[str, Any]]:
    is_sweet = meal_slot == "breakfast" and _is_sweet_breakfast(recipe)
    ing_names = [
        str(i.get("name") or "").casefold().replace("ё", "е")
        for i in (recipe.get("ingredients") or [])
        if isinstance(i, dict)
    ]
    title_low = str(recipe.get("title") or "").casefold().replace("ё", "е")
    recipe_blob = title_low + " " + " ".join(ing_names)
    has_legumes = any(tok in recipe_blob for tok in ("фасол", "нут", "чечевиц"))
    is_wrap_or_toast = any(tok in title_low for tok in ("ролл", "шаверм", "тако", "wrap", "тост", "сэндвич", "бутер"))

    candidates: List[Tuple[float, Dict[str, Any]]] = []
    for item in pantry:
        p_name = str(item.get("name") or "").strip()
        if not p_name:
            continue
        p_low = p_name.casefold().replace("ё", "е")
        if p_low in title_low or any(ingredients_match(p_name, ing) for ing in ing_names if ing):
            continue
        spec = _match_booster_spec(p_name, meal_profile=meal_profile)
        if spec is None:
            continue
        key, _, fallback_lbl, kcal, p_g, f_g, c_g, _v_ok, sweet_ok, savory_ok = spec
        if is_sweet and not sweet_ok:
            continue
        if not is_sweet and not savory_ok:
            continue
        if max_kcal > 0 and kcal > max_kcal:
            continue
        score = float(p_g) * 3.0 - (35.0 if key in used_boosters else 0.0)
        if meal_slot in {"lunch", "dinner"} and key in {"cutlets", "hiballs", "tofu", "seitan", "lentils", "poultry", "fish"}:
            score += 12.0
        if meal_slot == "breakfast" and key in {"cutlets", "hiballs", "nuggets"}:
            score -= 25.0
        if has_legumes and key in {"beans", "lentils"}:
            score -= 40.0
        if is_wrap_or_toast and key in {"hiballs", "cutlets"}:
            score -= 20.0
        candidates.append(
            (
                score,
                {
                    "key": key,
                    "label": _short_pantry_label(p_name, fallback_lbl),
                    "pantry_name": p_name,
                    "pantry_unit": str(item.get("unit") or "шт"),
                    "kcal": int(kcal),
                    "protein_g": float(p_g),
                    "fat_g": float(f_g),
                    "carbs_g": float(c_g),
                },
            )
        )
    if not candidates:
        return None
    candidates.sort(key=lambda pair: -pair[0])
    return candidates[0][1]


def _expiring_pantry_id_set(
    pantry: List[Dict[str, Any]],
    base_date: datetime.date,
    *,
    window_days: int = 3,
) -> Set[int]:
    ids: Set[int] = set()
    for p in pantry:
        exp_raw = str(p.get("expires_at") or "").strip()
        if not exp_raw:
            continue
        try:
            exp_dt = datetime.date.fromisoformat(exp_raw[:10])
        except ValueError:
            continue
        if 0 <= (exp_dt - base_date).days <= window_days:
            ids.add(int(p.get("id") or 0))
    return ids


_ADAPT_SUBSTITUTION_FAMILIES: Tuple[Tuple[str, Tuple[str, ...], bool, str], ...] = (
    ("herbs", ("петруш", "укроп", "кинз", "базилик", "руккол", "шпинат", "зелен", "салат"), False, "зелень в конце можно пропустить"),
    ("nuts_seeds", ("миндал", "кешью", "грецк", "фундук", "кедров", "семечк", "кунжут", "чиа", "орех"), True, "посыпка для хруста — можно спокойно пропустить"),
    ("tomatoes", ("вялен", "пассат", "рублен", "томат", "черри", "помидор"), True, "акцент для вкуса — можно пропустить"),
    ("plant_milk_cream", ("овсян", "кокосов", "соев", "миндальн", "растительн", "немолок", "nemoloko", "сливк", "молок"), False, ""),
    ("legumes", ("фасол", "нут", "чечевиц", "эдамаме", "горошек"), False, ""),
    ("grains_pasta", ("бурый рис", "киноа", "булгур", "кускус", "рис", "гречк", "спагетти", "макарон", "лапш"), False, ""),
    ("bread_wrap", ("пита", "тортиль", "лаваш", "чиабатт", "хлеб", "батон"), False, ""),
    ("minor_garnish", ("лимон", "лайм", "имбир", "дрожж", "сироп", "мед", "мёд", "каперс", "оливк"), True, "необязательная добавка — можно пропустить"),
)

_MEAT_FISH_WORDS = (
    "куриц", "индейк", "говяд", "свин", "рыб", "лосос", "тунец",
    "креветк", "ветчин", "бекон", "колбас", "фарш",
)
_DAIRY_EGG_WORDS = (
    "яйц", "омлет", "яичниц", "шакшук", "фриттат", "творог", "сырник",
    "запеканк", "сыр", "сметан", "сливочн", "сливк", "сгущен",
    "молок", "кефир", "ряженк", "йогурт", "teos",
)
_PLANT_ALT_MARKERS = (
    "овсян", "кокос", "соев", "миндал", "растител", "веган", "немолок", "nemoloko", "тофу",
)


def _pantry_item_allowed_for_adapt(p_name: str, meal_profile: str) -> bool:
    low = str(p_name or "").casefold().replace("ё", "е")
    if meal_profile in {"vegan", "vegetarian"}:
        if any(w in low for w in _MEAT_FISH_WORDS) and not any(m in low for m in ("растител", "веган", "соев", "тофу")):
            return False
        if meal_profile == "vegan":
            if any(w in low for w in _DAIRY_EGG_WORDS) and not any(m in low for m in _PLANT_ALT_MARKERS):
                return False
    return True


def _match_sub_family(name: str) -> Optional[Tuple[str, bool, str]]:
    low = str(name or "").casefold().replace("ё", "е")
    if not low:
        return None
    # Не путать арахисовую пасту / томатную пасту с орехами или лапшой
    if "паст" in low and ("арахис" in low or "орех" in low):
        return None
    for fam, kws, skippable, skip_reason in _ADAPT_SUBSTITUTION_FAMILIES:
        if fam == "plant_milk_cream":
            has_dairy_like = "сливк" in low or "молок" in low or "немолок" in low or "nemoloko" in low
            if not has_dairy_like or "масл" in low or "сыр" in low or "йогурт" in low or "хлоп" in low or "каш" in low:
                continue
            return fam, skippable, skip_reason
        if fam == "tomatoes":
            if not any(k in low for k in ("томат", "помидор", "черри", "пассат")):
                continue
            return fam, ("вялен" in low), skip_reason
        if fam == "nuts_seeds":
            if "молоко" in low or "паст" in low:
                continue
        if fam == "grains_pasta" and "паст" in low and ("арахис" in low or "томат" in low):
            continue
        if any(kw in low for kw in kws):
            return fam, skippable, skip_reason
    return None


def _is_small_garnish_qty(qty: float, unit: str) -> bool:
    u = str(unit or "").strip().lower()
    if any(tok in u for tok in ("щеп", "по вкусу", "кап")):
        return True
    base, kind = to_base(float(qty or 1.0), u)
    if kind in {"weight", "volume"}:
        return base <= 30.0
    if any(tok in u for tok in ("ч.л", "ст.л", "зуб")):
        return float(qty or 1.0) <= 2.0
    return False


def _offline_substitute_missing(
    missing_items: List[Dict[str, Any]],
    pantry: List[Dict[str, Any]],
    *,
    have_pantry_ids: Set[int],
    meal_profile: str,
    base_date: datetime.date,
) -> List[Dict[str, Any]]:
    """Детерминированный подбор замен из реального холодильника с приоритетом истекающих продуктов."""
    exp_ids = _expiring_pantry_id_set(pantry, base_date)

    def _pantry_sort_key(p: Dict[str, Any]) -> Tuple[int, int, str, int]:
        pid = int(p.get("id") or 0)
        not_used = 0 if pid not in have_pantry_ids else 1
        not_exp = 0 if pid in exp_ids else 1
        exp = str(p.get("expires_at") or "9999-12-31")
        return (not_exp, not_used, exp, pid)

    sorted_pantry = sorted(
        [p for p in pantry if float(p.get("amount") or 0) > 1e-6 and _pantry_item_allowed_for_adapt(str(p.get("name") or ""), meal_profile)],
        key=_pantry_sort_key,
    )

    subs: List[Dict[str, Any]] = []
    for miss in missing_items:
        m_name = str(miss.get("name") or "").strip()
        m_qty = float(miss.get("qty") or 1.0)
        m_unit = str(miss.get("unit") or "")
        fam_info = _match_sub_family(m_name)
        if not fam_info:
            subs.append({"missing_name": m_name, "action": "keep", "replacement": "", "reason": "нет прямой замены"})
            continue
        fam, skippable, skip_reason = fam_info

        cand_pantry = None
        for p in sorted_pantry:
            pid = int(p.get("id") or 0)
            p_name = str(p.get("name") or "")
            if pid in have_pantry_ids:
                continue
            p_fam = _match_sub_family(p_name)
            if p_fam and p_fam[0] == fam:
                cand_pantry = p
                break

        if cand_pantry is not None and not ("вялен" in m_name.casefold() and _is_small_garnish_qty(m_qty, m_unit)):
            p_name = str(cand_pantry["name"])
            is_exp = int(cand_pantry.get("id") or 0) in exp_ids
            reason = "истекает скоро — в дело!" if is_exp else "есть в холодильнике"
            subs.append({
                "missing_name": m_name,
                "action": "replace",
                "replacement": p_name,
                "pantry_id": int(cand_pantry["id"]),
                "reason": reason,
            })
        elif skippable and _is_small_garnish_qty(m_qty, m_unit):
            subs.append({
                "missing_name": m_name,
                "action": "skip",
                "replacement": "",
                "reason": skip_reason or "второстепенная добавка — можно пропустить",
            })
        elif cand_pantry is not None:
            subs.append({
                "missing_name": m_name,
                "action": "replace",
                "replacement": str(cand_pantry["name"]),
                "pantry_id": int(cand_pantry["id"]),
                "reason": "есть в холодильнике",
            })
        else:
            subs.append({"missing_name": m_name, "action": "keep", "replacement": "", "reason": "нечем заменить дома"})
    return subs


def _guess_pantry_category(name: str) -> str:
    low = (name or "").casefold().replace("ё", "е")
    if any(k in low for k in ("масл", "соус", "тахини", "кетчуп", "майонез", "горчиц", "песто", "уксус", "сироп", "аджик", "арахисовая паста", "томатная паста")):
        return "соусы/масла"
    if any(k in low for k in ("тоф", "нут", "чечевиц", "фасол", "горох", "хумус", "соев", "котлет", "наггетс", "фрикадел", "блинчик", "сырник", "сейтан", "темпе", "протеин", "фарш", "эдамаме", "маш")):
        return "белок"
    if any(k in low for k in ("молок", "кефир", "йогурт", "творог", "сыр", "сливк", "сметан", "nemoloko", "немолоко", "напиток овсян", "напиток соев", "напиток миндал", "напиток кокос")):
        return "молочка"
    if any(k in low for k in ("огур", "помидор", "томат", "морков", "лук", "чеснок", "капуст", "броккол", "перец", "кабач", "цукин", "карто", "зелен", "шпинат", "салат", "батат", "свекл", "укроп", "петрушк", "кинз", "шампиньон", "гриб", "тыкв", "баклаж", "редис", "сельдерей")):
        return "овощи"
    if any(k in low for k in ("яблок", "банан", "лимон", "апельсин", "груш", "ягод", "авокадо", "хурм", "манго", "киви", "виноград", "мандарин", "гранат", "персик", "слив", "ананас", "арбуз", "дыня")):
        return "фрукты"
    if any(k in low for k in ("греч", "рис", "овсян", "хлоп", "макарон", "спагет", "пшен", "киноа", "кускус", "мука", "хлеб", "лаваш")):
        return "крупы"
    if any(k in low for k in ("паст",)):
        return "соусы/масла"
    if any(k in low for k in ("паприк", "куркум", "карри", "кориц", "кунжут", "приправ", "специ", "орегано", "базилик", "кориандр", "имбир")):
        return "специи"
    return "продукты"


guess_pantry_category = _guess_pantry_category


SHOPPING_EXPORT_CATEGORIES: List[Tuple[str, str]] = [
    ("овощи", "🥬 Овощи и зелень"),
    ("фрукты", "🍎 Фрукты и ягоды"),
    ("белок", "🫘 Белок и бобовые"),
    ("крупы", "🌾 Крупы, паста и хлеб"),
    ("молочка", "🥛 Молочка / растительное"),
    ("соусы/масла", "🫙 Соусы и масла"),
    ("продукты", "🧺 Прочее"),
]


def _normalize_unit(raw_unit: str) -> str:
    """Нормализовать единицу измерения продукта."""
    u = (raw_unit or "").strip().lower().rstrip(".")
    if u in {"кг", "kg", "килограмм", "килограмма"}:
        return "kg"
    if u in {"г", "гр", "g", "грамм", "грамма", "граммов"}:
        return "g"
    if u in {"мл", "ml"}:
        return "ml"
    if u in {"л", "l", "liter", "liters"} or _LITER_WORD_RE.fullmatch(u):
        return "l"
    if not u or u.startswith(("шт", "уп", "пач", "бан", "бутыл", "piece")):
        return "шт"
    return u[:12]


def _parse_single_pantry_token(raw_token: str) -> Optional[Dict[str, Any]]:
    token = _WS_RE.sub(" ", (raw_token or "").strip(" •-—\t"))
    if not token:
        return None

    qty = 1.0
    unit = "шт"
    name = token

    m_tail = _PANTRY_TAIL_RE.match(token)
    m_num_tail = _PANTRY_NUM_TAIL_RE.match(token)
    m_head = _PANTRY_HEAD_RE.match(token)

    unit_raw = ""
    if m_tail:
        name = m_tail.group(1).strip(" :-—")
        qty = float(m_tail.group(2).replace(",", "."))
        unit_raw = m_tail.group(3).lower()
    elif m_head:
        qty = float(m_head.group(1).replace(",", "."))
        unit_raw = m_head.group(2).lower()
        name = m_head.group(3).strip(" :-—")
    elif m_num_tail:
        name = m_num_tail.group(1).strip(" :-—")
        qty = float(m_num_tail.group(2).replace(",", "."))
        unit = "шт"

    if unit_raw:
        unit = _normalize_unit(unit_raw)

    if not name:
        return None
    name_clean = name[:1].upper() + name[1:]
    return {
        "name": name_clean,
        "amount": qty,
        "unit": unit,
        "category": _guess_pantry_category(name_clean),
    }


def parse_bulk_pantry_text(text: str) -> List[Dict[str, Any]]:
    """Разобрать списочный ввод продуктов вроде 'Тофу 300 г, гречка 1 кг, огурцы'."""
    parts = _BULK_SPLIT_RE.split(text or "")
    items: List[Dict[str, Any]] = []
    for part in parts:
        parsed = _parse_single_pantry_token(part)
        if parsed:
            items.append(parsed)
    return items
