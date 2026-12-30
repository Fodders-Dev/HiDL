"""Сигналы, датаклассы, нормализация по словарю и разбор сроков/профиля для inbox_parser."""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass, field
from typing import Optional, Sequence

from services.inbox_cleaners import (
    _HHMM_EXTRACT_RE,
    _MULTISPACE_RE,
    _capitalize_first,
    _nominative_shopping_phrase,
)
from services.inbox_temporal import (
    ResolvedSchedule,
    _RU_MONTHS,
    _RU_MONTH_DATE_RE,
    _TIME_QUALIFIER_RE,
    _TIME_STANDALONE_HOUR_RE,
    _to_local_now,
)

VALID_KINDS = {
    "task",
    "reminder",
    "calendar_event",
    "shopping",
    "shopping_remove",
    "expense",
    "diary",
    "idea",
    "done",
    "pantry_add",
    "pantry_remove",
    "pantry_expiry",
    "pulse_log",
    "pulse_slot_toggle",
    "profile_update",
    "rollover_tasks",
    "shift_bedtime",
    "shift_wake",
    "task_delete",
    "reminder_delete",
    "meal_log",
    "weight_log",
    "workout_log",
    "recipe_add",
}
VALID_INTENTS = {"capture", "query", "chat", "support"}
VALID_QUERY_TYPES = {
    "none",
    "today",
    "calendar",
    "shopping",
    "food",
    "diary",
    "karma",
    "pantry",
    "advice",
    "meal_check",
    "kbju",
    "wardrobe",
    "vault",
    "agent",
    "culture",
}


@dataclass
class ParsedInboxItem:
    kind: str
    title: str
    source_quote: str
    model_note: str = ""
    tags: list[str] = field(default_factory=list)
    quantity: float = 1.0
    unit: str = "шт"
    schedule: Optional[ResolvedSchedule] = None
    amount: float = 0.0
    category: str = ""
    duration_minutes: int = 60
    location: str = ""


@dataclass
class InboxParseResult:
    items: list[ParsedInboxItem]
    used_llm: bool
    llm_provider: str = ""
    llm_model: str = ""
    llm_raw_json: str = ""
    llm_error: Optional[str] = None
    intent: str = "capture"
    reply_text: str = ""
    query_type: str = "none"
    query_term: str = ""


_SICK_SIGNAL_RE = re.compile(
    r"(?iu)(?:\bзаболел[аи]?\b|\bприболел[аи]?\b|\bпростыл[аи]?\b|\bболею\b|"
    r"\bтемператур\w*|\bподхватил[аи]?\s+вирус\b|\bломит\s+тело\b|\bозноб\b|"
    r"\bплохо\s+себя\s+чувствую\b|\bголова\s+раскалыва\w*\b|\bраскалыва\w*\s+голова\b|"
    r"\bмигрен\w*\b|\b(?:совсем\s+)?нет\s+сил\s+(?:сегодня\s+)?(?:ничего|что[- ]либо)\b|\bвыгорел[аи]?\b)"
)
_SICK_NEGATED_RE = re.compile(
    r"(?iu)\bне\s+(?:заболел[аи]?|приболел[аи]?|болею|простыл[аи]?)\b"
)


def is_sick_signal(text: str) -> bool:
    """Проверить, сообщает ли пользователь о болезни (без отрицания «не заболел»)."""
    clean = (text or "").strip()
    if not clean or _SICK_NEGATED_RE.search(clean):
        return False
    return bool(_SICK_SIGNAL_RE.search(clean))


_DISRUPTED_ROUTINE_RE = re.compile(
    r"(?iu)(?:\bна\s+самол[её]т\w*|\bсамол[её]т\w*\s+сегодня|\bперел[её]т\w*|\bлечу\b|\bвылета[юем]\b|"
    r"\bаэропорт\w*|\bночн(?:ой|ого|ым)\s+рейс\w*|\bв\s+дорог[еу]\b|\bв\s+поезд[еу]\b|"
    r"\bкомандировк\w*|\bджетлаг\w*|\bрежим\s+сбит\b|\bсби(?:лся|л|ла)\s+режим\b|"
    r"\bне\s+спал[аи]?\s+всю\s+ночь\b|\bвсю\s+ночь\s+не\s+спал[аи]?\b)"
)
_DISRUPTED_ROUTINE_NEGATED_RE = re.compile(
    r"(?iu)\b(?:не\s+лечу|не\s+в\s+дороге|режим\s+не\s+сбит)\b"
)


def is_disrupted_routine_signal(text: str) -> bool:
    """Проверить, сообщает ли пользователь о дороге/перелёте/сбитом режиме."""
    clean = (text or "").strip()
    if not clean or _DISRUPTED_ROUTINE_NEGATED_RE.search(clean):
        return False
    if clean.endswith("?"):
        return False
    return bool(_DISRUPTED_ROUTINE_RE.search(clean))


_MEAL_PROFILE_CHANGE_RE = re.compile(
    r"(?iu)(?:\bне\s+веган\w*\b|\bбольше\s+не\s+веган\w*\b|"
    r"\b(?:забил[аи]?|бросил[аи]?|плюнул[аи]?|завязал[аи]?)\s+(?:на|с)\s+веганств\w*\b|"
    r"\bпере(?:хожу|шёл|шел|шла|шли)\s+на\s+обычн\w*\s+(?:питан\w*|рацион\w*|ед[уы])\b|"
    r"\bна\s+обычн(?:ом|ый)\s+(?:питан\w*|рацион\w*)\b|"
    r"\b(?:снова|опять|теперь)\s+(?:ем|кушаю)\s+(?:мяс\w*|вс[её])\b|"
    r"^(?:я\s+)?(?:ем|кушаю)\s+мяс\w*\b)"
)
_MEAL_PROFILE_CHANGE_NEGATED_RE = re.compile(
    r"(?iu)(?:\bне\s+(?:ем|кушаю)\s+(?:мяс\w*|вс[её])\b|"
    r"\bне\s+пере(?:хожу|шёл|шел|шла)\s+на\s+обычн\w*\b|"
    r"\b(?:вс[её]\s+ещ[её]|остаюсь)\s+веган\w*\b)"
)


def is_meal_profile_change_signal(text: str) -> bool:
    """Проверить, сообщает ли пользователь о переходе на обычное питание (без вопросов/отрицаний)."""
    clean = (text or "").strip()
    if not clean or clean.endswith("?"):
        return False
    if _MEAL_PROFILE_CHANGE_NEGATED_RE.search(clean):
        return False
    return bool(_MEAL_PROFILE_CHANGE_RE.search(clean))


_EXPLICIT_RECIPE_START_RE = re.compile(r"^(?:запиши|сохрани|добавь)\s+(?:этот\s+)?рецепт\b")
_RECIPE_INGREDIENTS_LINE_RE = re.compile(r"(?im)^\s*(?:ингредиент\w*|понадобится|состав|продукты)\b")
_RECIPE_STEPS_LINE_RE = re.compile(
    r"(?im)^\s*(?:приготовлен\w*|шаг[иа]?|инструкц\w*|способ(?:\s+приготовления)?)\b"
)


def is_explicit_recipe_capture(text: str) -> bool:
    """Проверить, просит ли пользователь сохранить структурированный рецепт."""
    clean = (text or "").strip()
    if not clean:
        return False
    low = clean.casefold()
    if _EXPLICIT_RECIPE_START_RE.match(low) and len(clean) >= 60:
        return True
    if len(clean) >= 150 and not clean.rstrip().endswith("?"):
        has_ing = bool(_RECIPE_INGREDIENTS_LINE_RE.search(clean))
        has_steps = bool(_RECIPE_STEPS_LINE_RE.search(clean))
        if has_ing and has_steps:
            return True
    return False


# --- Phonetic / edit-distance vocab normalization ---

_CYR_TOKEN_RE = re.compile(r"[а-яёa-z]{3,}", re.IGNORECASE)

_PHONETIC_PAIRS: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"м", "н"}),
        frozenset({"п", "б"}),
        frozenset({"т", "д"}),
        frozenset({"к", "г"}),
        frozenset({"ф", "в"}),
        frozenset({"с", "з"}),
        frozenset({"ш", "ж"}),
        frozenset({"о", "а"}),
        frozenset({"е", "и"}),
        frozenset({"и", "я"}),
        frozenset({"е", "я"}),
        frozenset({"ц", "с"}),
        frozenset({"щ", "ш"}),
    }
)

_FOOD_PREP_BEFORE_RE = re.compile(
    r"(?iu)(?:^|\s)(?:из|с|со|без|для|добавил\w*|поел\w*|съел\w*|плов\w*|суп\w*|салат\w*|каш\w*)\s+$"
)

_VOCAB_NORM_STOPWORDS: frozenset[str] = frozenset(
    {
        "что", "как", "где", "когда", "почему", "зачем", "кто", "куда", "откуда",
        "это", "этот", "эта", "эти", "того", "тому", "тем", "все", "всё", "вся", "всех",
        "или", "для", "про", "без", "при", "под", "над", "перед", "после", "через", "между",
        "меня", "тебя", "себя", "него", "нее", "них", "нам", "вам", "мне", "тебе", "себе",
        "мой", "моя", "мое", "мои", "твой", "наш", "ваш", "свой", "сам", "сама", "сами", "там",
        "быть", "было", "была", "были", "будет", "буду", "есть", "нет", "нету", "надо", "нужно",
        "можно", "хочу", "могу", "поел", "поела", "съел", "съела", "выпил", "выпила",
        "пообедал", "пообедала", "поужинал", "поужинала", "позавтракал", "позавтракала",
        "перекусил", "перекусила", "купил", "купила", "взял", "взяла", "сделал", "сделала",
        "пришел", "пришла", "пришли", "дождь", "дождя", "дождем", "дождём",
        "завтрак", "обед", "ужин", "перекус", "еда", "блюдо", "порция", "грамм", "грамма", "литр",
        "сегодня", "вчера", "завтра", "утром", "днем", "вечером", "ночью", "сейчас", "уже", "еще",
        "очень", "просто", "только", "много", "мало", "больше", "меньше", "примерно", "около",
        "вода", "воды", "воду", "хлеб", "хлеба", "мясо", "мяса", "мясом", "рыба", "рыбы", "рыбой",
        "сыр", "сыра", "сыром", "рис", "риса", "рисом", "суп", "супа", "супом", "чай", "чая", "кофе",
        "плов", "плова", "пловом", "каша", "каши", "кашу", "кашей", "салат", "салата", "салатом",
        "молоко", "молока", "молоком", "масло", "масла", "маслом", "сахар", "соль", "соли", "солью",
        "яйцо", "яйца", "мука", "творог", "сметана", "сметаны", "сметаной", "йогурт",
        "гречка", "гречки", "гречкой", "овсянка", "овсянки", "овсянкой", "паста", "макароны",
        "курица", "курицы", "курицей", "индейка", "говядина", "тофу", "лаваш", "лаваша",
        "банан", "банана", "яблоко", "яблока", "картошка", "картофель", "морковь", "лук", "лука",
        "чеснок", "огурец", "огурцы", "помидор", "помидоры", "томат", "перец", "капуста",
        "офис", "работа", "сидячая", "сидячий", "дома", "домой", "хорошо", "ладно", "спасибо",
        "привет", "пока", "давай", "конечно", "именно", "выбираю", "беру",
        "сделан", "сделана", "годен", "годна", "суток", "день", "дня", "дней", "неделя", "недели",
        "написано", "сказано", "значит",
    }
)


def _phonetic_edit_distance(a: str, b: str) -> float:
    la, lb = len(a), len(b)
    if a == b:
        return 0.0
    if abs(la - lb) > 2:
        return float(abs(la - lb) + 1)
    prev = [float(j) for j in range(lb + 1)]
    for i in range(1, la + 1):
        curr = [float(i)] + [0.0] * lb
        ca = a[i - 1]
        for j in range(1, lb + 1):
            cb = b[j - 1]
            if ca == cb:
                sub_cost = 0.0
            elif frozenset({ca, cb}) in _PHONETIC_PAIRS:
                sub_cost = 0.65
            else:
                sub_cost = 1.0
            curr[j] = min(
                prev[j] + 1.0,
                curr[j - 1] + 1.0,
                prev[j - 1] + sub_cost,
            )
        prev = curr
    return prev[lb]


def _build_vocab_inflections(vocab_names: Sequence[str]) -> dict[str, set[str]]:
    forms_by_base: dict[str, set[str]] = {}
    for raw_name in vocab_names:
        norm = str(raw_name or "").strip().lower().replace("ё", "е")
        for w in _CYR_TOKEN_RE.findall(norm):
            if len(w) < 3 or w in _VOCAB_NORM_STOPWORDS:
                continue
            forms = forms_by_base.setdefault(w, set())
            forms.add(w)
            if w.endswith(("а", "я")):
                stem = w[:-1]
                for suf in ("а", "ы", "е", "у", "ой", "ою", "и", "я", "ю", "ей"):
                    forms.add(stem + suf)
            elif w.endswith(("о", "е", "ь")):
                stem = w[:-1]
                for suf in ("о", "а", "у", "ом", "ем", "е", "ь", "и", "ью", "ей"):
                    forms.add(stem + suf)
            else:
                for suf in ("", "а", "у", "ом", "ем", "е", "ы", "и", "ов", "ев", "ам", "ами", "ах"):
                    forms.add(w + suf)
    return forms_by_base


def normalize_text_with_vocab(
    text: str,
    vocab_names: Sequence[str],
) -> tuple[str, list[tuple[str, str]]]:
    """Исправить фонетические STT-опечатки (например, «мута» -> «нута») по словарю продуктов/рецептов."""
    raw = str(text or "")
    if not raw or not vocab_names:
        return raw, []
    forms_by_base = _build_vocab_inflections(vocab_names)
    if not forms_by_base:
        return raw, []

    all_exact_forms: set[str] = set()
    for fset in forms_by_base.values():
        all_exact_forms.update(fset)

    replacements: list[tuple[str, str]] = []

    def _replace_match(m: re.Match[str]) -> str:
        orig = m.group(0)
        low = orig.lower().replace("ё", "е")
        if len(low) < 4 or low in _VOCAB_NORM_STOPWORDS or low in all_exact_forms:
            return orig
        if len(low) == 4:
            prefix = raw[: m.start()].lower().replace("ё", "е")
            if not _FOOD_PREP_BEFORE_RE.search(prefix):
                return orig
        best_cand = ""
        best_dist = 99.0
        max_allowed = 0.75 if len(low) == 4 else 1.05
        for fset in forms_by_base.values():
            for cand in fset:
                if len(low) == 4:
                    if len(cand) != 4:
                        continue
                else:
                    if len(cand) < 5 or abs(len(low) - len(cand)) > 1:
                        continue
                d = _phonetic_edit_distance(low, cand)
                if d <= max_allowed and d < best_dist:
                    best_dist = d
                    best_cand = cand
        if not best_cand:
            return orig
        replacement = best_cand.capitalize() if orig[0].isupper() else best_cand
        replacements.append((orig, replacement))
        return replacement

    normalized = _CYR_TOKEN_RE.sub(_replace_match, raw)
    return normalized, replacements


# --- NL Fridge Expiry (pantry_expiry) ---

_EXPIRY_PROD_MARKER_RE = re.compile(
    r"(?iu)\b(?:сделан[оаы]?|изготовлен[оаы]?|произведен[оаы]?|выпечен[оаы]?|"
    r"упакован[оаы]?|дат[аы]\s+(?:изготовления|производства|выработки))\b"
)
_EXPIRY_UNTIL_MARKER_RE = re.compile(
    r"(?iu)\b(?:год(?:ен|на|но|ны)|срок(?:\s+годности)?|использовать|употребить)\s+до\b"
)
_EXPIRY_SHELF_LIFE_HEADER_RE = re.compile(
    r"(?iu)\b(?:срок(?:\s+годности)?|год(?:ен|на|но|ны)|хранить(?:ся)?)\b"
)
_EXPIRY_DURATION_RE = re.compile(
    r"(?iu)\b(\d+(?:[.,]\d+)?|один|одна|одни|одних|одну|два|две|двое|двух|"
    r"три|трое|тр[её]х|четыре|четверо|четыр[её]х|пять|пяти|шесть|шести|"
    r"семь|семи|восемь|девять|десять|двенадцать|четырнадцать|полтора|полторы|пар[ау])\s*"
    r"(сут(?:ок|ки|ках)?|дн(?:ей|я|ь)?|день|недел(?:я|и|ь|ю)?|месяц(?:а|ев)?|час(?:а|ов)?)\b"
)
_EXPIRY_DM_FLEX_RE = re.compile(r"\b(\d{1,2})\s*[.,/]\s*(\d{1,2})(?:\s*[.,/]\s*(\d{2,4}))?\b")
_EXPIRY_STRIP_PATTERNS: tuple[re.Pattern[str], ...] = (
    _EXPIRY_PROD_MARKER_RE,
    _EXPIRY_UNTIL_MARKER_RE,
    _EXPIRY_SHELF_LIFE_HEADER_RE,
    _EXPIRY_DURATION_RE,
    _RU_MONTH_DATE_RE,
    _EXPIRY_DM_FLEX_RE,
    re.compile(r"(?iu)\b(?:написано|указано|там|то\s+есть|в\s+холодильник\w*|срок|годности|годность|до|от|на|в|с|по|и|строгодец|вчера|сегодня|позавчера)\b"),
)
_EXPIRY_NON_ACTION_GUARD_RE = re.compile(
    r"(?iu)(?:\bнапомн\w*|\bв\s+календар\w*|\bпотратил\w*|\bсъел[аи]?\b|\bпоел[аи]?\b|\bкупил[аи]?\b)"
)

_RU_NUM_WORDS: dict[str, float] = {
    "один": 1, "одна": 1, "одни": 1, "одних": 1, "одну": 1,
    "два": 2, "две": 2, "двое": 2, "двух": 2, "пара": 2, "пару": 2,
    "три": 3, "трое": 3, "трех": 3, "трёх": 3,
    "четыре": 4, "четверо": 4, "четырех": 4, "четырёх": 4,
    "пять": 5, "пяти": 5,
    "шесть": 6, "шести": 6,
    "семь": 7, "семи": 7,
    "восемь": 8,
    "девять": 9,
    "десять": 10,
    "двенадцать": 12,
    "четырнадцать": 14,
    "полтора": 1.5, "полторы": 1.5,
}


def _extract_shelf_life_days(raw: str) -> Optional[int]:
    m = _EXPIRY_DURATION_RE.search(raw or "")
    if not m:
        return None
    num_raw = m.group(1).strip().lower().replace(",", ".")
    unit_raw = m.group(2).strip().lower().replace("ё", "е")
    if num_raw in _RU_NUM_WORDS:
        val = _RU_NUM_WORDS[num_raw]
    else:
        try:
            val = float(num_raw)
        except ValueError:
            return None
    if val <= 0:
        return None
    if unit_raw.startswith("недел"):
        return max(1, int(round(val * 7)))
    if unit_raw.startswith("месяц"):
        return max(1, int(round(val * 30)))
    if unit_raw.startswith("час"):
        return max(1, int(round(val / 24.0)))
    return max(1, int(round(val)))


def _parse_flex_date(raw: str, local_today: datetime.date, *, is_production: bool) -> Optional[datetime.date]:
    txt = (raw or "").lower()
    if is_production:
        if "позавчера" in txt:
            return local_today - datetime.timedelta(days=2)
        if "вчера" in txt:
            return local_today - datetime.timedelta(days=1)
        if "сегодня" in txt:
            return local_today
    m_dm = _EXPIRY_DM_FLEX_RE.search(txt)
    if m_dm:
        dd, mm = int(m_dm.group(1)), int(m_dm.group(2))
        yy_raw = m_dm.group(3)
        if 1 <= mm <= 12 and 1 <= dd <= 31:
            if yy_raw:
                yy = int(yy_raw)
                if yy < 100:
                    yy += 2000
                try:
                    return datetime.date(yy, mm, dd)
                except ValueError:
                    pass
            else:
                try:
                    cand = datetime.date(local_today.year, mm, dd)
                except ValueError:
                    cand = None
                if cand is not None:
                    if is_production:
                        if cand > local_today + datetime.timedelta(days=60):
                            try:
                                cand = datetime.date(local_today.year - 1, mm, dd)
                            except ValueError:
                                pass
                    else:
                        if cand < local_today - datetime.timedelta(days=180):
                            try:
                                cand = datetime.date(local_today.year + 1, mm, dd)
                            except ValueError:
                                pass
                    return cand

    m_ru = _RU_MONTH_DATE_RE.search(txt)
    if m_ru:
        dd = int(m_ru.group(1))
        m_word = m_ru.group(2).lower().replace("ё", "е")
        yy = int(m_ru.group(3)) if m_ru.group(3) else None
        mm = next((val for stem, val in _RU_MONTHS.items() if m_word.startswith(stem)), None)
        if mm and 1 <= dd <= 31:
            if yy is not None:
                try:
                    return datetime.date(yy, mm, dd)
                except ValueError:
                    return None
            try:
                cand = datetime.date(local_today.year, mm, dd)
            except ValueError:
                return None
            if is_production and cand > local_today + datetime.timedelta(days=60):
                try:
                    cand = datetime.date(local_today.year - 1, mm, dd)
                except ValueError:
                    pass
            elif not is_production and cand < local_today - datetime.timedelta(days=180):
                try:
                    cand = datetime.date(local_today.year + 1, mm, dd)
                except ValueError:
                    pass
            return cand
    return None


def _clean_expiry_product_title(raw: str) -> str:
    txt = str(raw or "").strip()
    for pat in _EXPIRY_STRIP_PATTERNS:
        txt = pat.sub(" ", txt)
    txt = _MULTISPACE_RE.sub(" ", txt).strip(" ,.;:!?\"'«»-…")
    return _capitalize_first(_nominative_shopping_phrase(txt)) if txt else ""


def _extract_pantry_expiry(
    raw: str,
    now_utc: datetime.datetime,
    tz_str: str,
) -> Optional[ParsedInboxItem]:
    txt = str(raw or "").strip()
    if not txt:
        return None
    has_prod = bool(_EXPIRY_PROD_MARKER_RE.search(txt))
    has_until = bool(_EXPIRY_UNTIL_MARKER_RE.search(txt))
    has_header = bool(_EXPIRY_SHELF_LIFE_HEADER_RE.search(txt))
    shelf_days = _extract_shelf_life_days(txt)

    if not (has_prod or has_until or (has_header and shelf_days is not None)):
        return None
    if _EXPIRY_NON_ACTION_GUARD_RE.search(txt) and not (has_prod or has_until):
        return None

    local_today = _to_local_now(now_utc, tz_str).date()
    expires_date: Optional[datetime.date] = None

    if has_prod and shelf_days is not None:
        m_prod = _EXPIRY_PROD_MARKER_RE.search(txt)
        tail_for_date = txt[m_prod.start() :] if m_prod else txt
        prod_date = _parse_flex_date(tail_for_date, local_today, is_production=True) or _parse_flex_date(
            txt, local_today, is_production=True
        )
        if prod_date is not None:
            expires_date = prod_date + datetime.timedelta(days=shelf_days)
    elif has_until:
        m_until = _EXPIRY_UNTIL_MARKER_RE.search(txt)
        tail_for_date = txt[m_until.end() :] if m_until else txt
        expires_date = _parse_flex_date(tail_for_date, local_today, is_production=False) or _parse_flex_date(
            txt, local_today, is_production=False
        )
    elif has_header and shelf_days is not None:
        expires_date = local_today + datetime.timedelta(days=shelf_days)

    if expires_date is None:
        return None

    prod_title = _clean_expiry_product_title(txt)
    if not prod_title:
        return None
    return ParsedInboxItem(
        kind="pantry_expiry",
        title=prod_title,
        source_quote=txt,
        schedule=ResolvedSchedule(
            resolved_date=expires_date.isoformat(),
            resolved_time=None,
            is_ambiguous=False,
        ),
    )


# --- Lifestyle profile_update & pulse_slot_toggle ---

_MEAL_TIME_SLOT_RE = re.compile(
    r"(?iu)\b(завтрак|обед|ужин)\b(?:\s+(?:теперь|обычно|будет|у\s+меня|переношу|сдвигаю))?"
    r"\s*(?:[:—–-]\s*)?"
    r"(?:(?:в|на|к)\s*(\d{1,2}\s*[:.-]\s*\d{2}|\d{1,2}(?:\s*(?:час\w*\s*)?(?:утра|дня|вечера|ночи))?)"
    r"|(\d{1,2}\s*[:-]\s*\d{2}))\b"
)
_MEAL_TIME_EXCLUDE_RE = re.compile(
    r"(?iu)(?:\b(?:съел|поел|выпил|был[аои]?|позавтракал|пообедал|поужинал|готовил|приготовил|"
    r"напомн\w*|календар\w*|встреч\w*|купить|покупк\w*)\b)"
)
_MEAL_SLOT_RU_TO_EN: dict[str, tuple[str, str]] = {
    "завтрак": ("breakfast", "Завтрак"),
    "обед": ("lunch", "Обед"),
    "ужин": ("dinner", "Ужин"),
}

_ACTIVITY_STATUS_EXCLUDE_RE = re.compile(
    r"(?iu)(?:\bсейчас\b|\bустал[аи]?\b|\bболит\b|\bнапомн\w*\b|\bзадач\w*\b)"
)
_ACTIVITY_LEVEL_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "sedentary",
        "малоподвижный (офис)",
        re.compile(
            r"(?iu)(?:\bработа\b.*\b(?:офис\w*|сидяч\w*|из\s+дома|удален\w*|удалён\w*|за\s+комп\w*)\b|"
            r"\bсидяч(?:ая|ий|ее)\s+(?:работа|образ\s+жизни)\b|\bработа\s+офис\b|"
            r"\bработа(?:ю)?\s+из\s+дома\b|\bиз\s+дома\s+работаю\b|\bдома\s+работаю\b|"
            r"\b(?:на\s+)?удаленк\w*\b|\b(?:на\s+)?удалёнк\w*\b|"
            r"\bудаленн(?:ая|ый|о)\s+работ\w*\b|\bудалённ(?:ая|ый|о)\s+работ\w*\b|"
            r"\bофисная\s+работа\b|\bмалоподвижн\w*\b|\bмало\s+двигаюсь\b)"
        ),
    ),
    (
        "active",
        "высокая активность",
        re.compile(
            r"(?iu)(?:\bвысок(?:ая|ой)\s+активност\w*\b|\bтренируюсь\s+(?:каждый\s+день|5|6|7)\b|"
            r"\bфизическая\s+работа\b)"
        ),
    ),
    (
        "moderate",
        "средняя активность",
        re.compile(
            r"(?iu)(?:\bсредн(?:яя|ей)\s+активност\w*\b|\bтренируюсь\s+[234]\s*раз\w*\b|"
            r"\bрегулярно\s+тренируюсь\b|\bхожу\s+в\s+зал\b)"
        ),
    ),
    (
        "light",
        "лёгкая активность",
        re.compile(
            r"(?iu)(?:\bмного\s+хожу\b|\bхожу\s+пешком\b|\bл[её]гк(?:ая|ой)\s+активност\w*\b|\bмного\s+гуляю\b)"
        ),
    ),
)

_SLOT_DISABLE_RULES: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "breakfast",
        "Завтрак",
        re.compile(
            r"(?iu)(?:\b(?:я\s+|обычно\s+|вообще\s+)?не\s+(?:завтракаю|ем\s+по\s+утрам|ем\s+утром)\b|"
            r"\b(?:отключи|убери|не\s+напоминай\s+про)\s+(?:слот\s+)?завтрак\w*\b)"
        ),
    ),
    (
        "lunch",
        "Обед",
        re.compile(
            r"(?iu)(?:\b(?:я\s+|обычно\s+|вообще\s+)?не\s+обедаю\b|\bв\s+обед\s+не\s+ем\b|\bбез\s+обеда\b|"
            r"\bтолько\s+завтрак\s+и\s+ужин\b|"
            r"\b(?:отключи|убери|не\s+напоминай\s+про)\s+(?:слот\s+)?обед\w*\b)"
        ),
    ),
    (
        "dinner",
        "Ужин",
        re.compile(
            r"(?iu)(?:\b(?:я\s+|обычно\s+|вообще\s+)?не\s+ужинаю\b|\bвечером\s+не\s+ем\b|"
            r"\b(?:отключи|убери|не\s+напоминай\s+про)\s+(?:слот\s+)?ужин\w*\b)"
        ),
    ),
)
_ONE_OFF_SLOT_SKIP_RE = re.compile(
    r"(?iu)\b(?:сегодня|щас|сейчас|пропускаю|пропущу|не\s+буду|не\s+стал[аи]?|не\s+успел[аи]?)\b"
)
_EXPLICIT_SLOT_DISABLE_RE = re.compile(
    r"(?iu)\b(?:отключи|убери|не\s+напоминай|обычно|вообще|только\s+завтрак\s+и\s+ужин)\b"
)


def _normalize_flexible_hhmm(raw_time: str) -> Optional[str]:
    txt = str(raw_time or "").strip().lower()
    if not txt:
        return None
    m_hm = _HHMM_EXTRACT_RE.search(txt)
    if m_hm:
        hh, mm = int(m_hm.group(1)), int(m_hm.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return f"{hh:02d}:{mm:02d}"
    m_q = _TIME_QUALIFIER_RE.search(txt)
    if m_q:
        hh = int(m_q.group(1))
        qual = m_q.group(2)
        if qual == "дня" and 1 <= hh <= 5:
            hh += 12
        elif qual == "вечера" and 1 <= hh <= 11:
            hh += 12
        elif qual == "ночи" and hh == 12:
            hh = 0
        if 0 <= hh <= 23:
            return f"{hh:02d}:00"
    m_only = _TIME_STANDALONE_HOUR_RE.match(txt)
    if m_only:
        hh = int(m_only.group(1))
        if 0 <= hh <= 23:
            return f"{hh:02d}:00"
    return None


def _extract_profile_update_item(clause: str) -> Optional[ParsedInboxItem]:
    raw = str(clause or "").strip()
    if not raw:
        return None
    if not _MEAL_TIME_EXCLUDE_RE.search(raw):
        m_mt = _MEAL_TIME_SLOT_RE.search(raw)
        if m_mt:
            slot_ru_raw = m_mt.group(1).lower()
            slot_info = _MEAL_SLOT_RU_TO_EN.get(slot_ru_raw)
            hhmm = _normalize_flexible_hhmm(m_mt.group(2) or m_mt.group(3) or "")
            if slot_info and hhmm:
                slot_en, slot_ru = slot_info
                return ParsedInboxItem(
                    kind="profile_update",
                    title=f"{slot_ru} в {hhmm}",
                    source_quote=raw,
                    category=f"meal_time:{slot_en}",
                    schedule=ResolvedSchedule(
                        resolved_date=None,
                        resolved_time=hhmm,
                        is_ambiguous=False,
                    ),
                )
    if not _ACTIVITY_STATUS_EXCLUDE_RE.search(raw):
        for level_key, level_ru, pat in _ACTIVITY_LEVEL_PATTERNS:
            if pat.search(raw):
                return ParsedInboxItem(
                    kind="profile_update",
                    title=f"Активность: {level_ru}",
                    source_quote=raw,
                    category=f"activity_level:{level_key}",
                )
    return None


def _extract_pulse_slot_toggle_items(clause: str) -> list[ParsedInboxItem]:
    clean = str(clause or "").strip().replace("ё", "е")
    if not clean:
        return []
    if _ONE_OFF_SLOT_SKIP_RE.search(clean) and not _EXPLICIT_SLOT_DISABLE_RE.search(clean):
        return []
    out: list[ParsedInboxItem] = []
    for slot_key, slot_ru, pat in _SLOT_DISABLE_RULES:
        if pat.search(clean):
            out.append(
                ParsedInboxItem(
                    kind="pulse_slot_toggle",
                    title=f"Отключить слот «{slot_ru}»",
                    source_quote=clause,
                    category=slot_key,
                )
            )
    return out


def _extract_bedtime_hhmm(raw: str) -> Optional[str]:
    m = _HHMM_EXTRACT_RE.search(raw or "")
    if not m:
        return None
    hh = int(m.group(1))
    mm = int(m.group(2))
    if hh > 23 or mm > 59:
        return None
    return f"{hh:02d}:{mm:02d}"
