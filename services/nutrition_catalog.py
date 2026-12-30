"""Справочник КБЖУ продуктов, расчёт дневных норм, оценки рецептов и дневной баланс HiDL."""

from __future__ import annotations

import datetime
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple


def _hub():
    import services.fitness_nutrition as _mod
    return _mod


EQUIPMENT_CATALOG: Tuple[Tuple[str, str, str], ...] = (
    ("smart_scales", "⚖", "Умные весы (% жира/мышц)"),
    ("dumbbells", "🏋️", "Гантели / гири"),
    ("pullup_bar", "🤸", "Турник / брусья"),
    ("bands", "〰️", "Резинки / эспандеры"),
    ("mat", "🧘", "Коврик"),
    ("cardio", "🏃", "Дорожка / вело / эллипс"),
    ("bodyweight", "💪", "Свой вес (без инвентаря)"),
)

_EQUIPMENT_MAP: Dict[str, Tuple[str, str]] = {
    key: (emoji, label) for key, emoji, label in EQUIPMENT_CATALOG
}

EQUIPMENT_SHORT_LABELS: Dict[str, str] = {
    "smart_scales": "Умные весы",
    "dumbbells": "Гантели",
    "pullup_bar": "Турник",
    "bands": "Резинки",
    "mat": "Коврик",
    "cardio": "Кардио",
    "bodyweight": "Свой вес",
}

GOAL_LABELS: Dict[str, str] = {
    "loss": "🔥 Сбросить вес и подтянуться",
    "recomp": "💪 Подтянуться (рекомпозиция)",
    "keep": "⚖ Поддерживать форму",
    "gain": "📈 Набрать массу",
    "mindful": "🧘 Без подсчёта КБЖУ",
}

COACH_MODES: Dict[str, Tuple[str, str, str]] = {
    "gentle": (
        "🌱",
        "Мягкий анти-лень",
        "Ноль вины и давления: поддерживай за любой шаг, хвали за 3-минутный старт и мягко выравнивай следующий приём пищи.",
    ),
    "balanced": (
        "🎯",
        "Осознанный баланс",
        "Короткие цифры, честный разбор плюсов и минусов блюда и практичная спокойная альтернатива.",
    ),
    "strict": (
        "🔥",
        "Тренер / фокус",
        "Прямолинейно тормози перед лишним сахаром/жиром и держи фокус на белке и тренировках (без грубости и оскорблений).",
    ),
}


def get_coach_directive(user: Dict[str, Any], *, student: bool = False) -> str:
    """Сформировать короткую директиву цели и стиля коуча для промптов ИИ."""
    goal_raw = str(user.get("weight_goal") or "loss").strip().lower()
    if goal_raw == "maintain":
        goal_raw = "keep"
    mode_raw = str(user.get("coach_mode") or "balanced").strip().lower()
    if student or goal_raw == "mindful":
        return (
            "Цель и тон: бережная забота о самочувствии и режиме БЕЗ жёсткого контроля калорий, "
            "стыда или диетических ограничений."
        )
    emoji, label, hint = COACH_MODES.get(mode_raw, COACH_MODES["balanced"])
    goal_label = GOAL_LABELS.get(goal_raw, GOAL_LABELS["loss"])
    return f"Цель: {goal_label}. Стиль коуча: {emoji} {label} — {hint}"


ACTIVITY_MULTIPLIERS: Dict[str, Tuple[str, float]] = {
    "sedentary": ("🪑 Малоподвижный (дом/офис)", 1.2),
    "light": ("🚶 Лёгкая активность (прогулки)", 1.375),
    "moderate": ("🏃 Средняя (2–4 трен./нед)", 1.55),
    "active": ("⚡ Высокая (почти каждый день)", 1.725),
}

FOCUS_LABELS: Dict[str, str] = {
    "full_body": "Всё тело",
    "upper": "Верх и спина",
    "lower": "Ноги и кор",
    "core": "Пресс и осанка",
    "mobility": "Спина и подвижность",
    "cardio": "Лёгкое кардио",
}

# Питательная ценность на 100 г / 100 мл: (kcal, protein_g, fat_g, carbs_g)
_NUTRITION_DB: Dict[str, Tuple[float, float, float, float]] = {
    # Нулевые / специи
    "вода": (0, 0, 0, 0),
    "кипяток": (0, 0, 0, 0),
    "соль": (0, 0, 0, 0),
    "перец черный": (0, 0, 0, 0),
    "чёрный перец": (0, 0, 0, 0),
    "специи": (0, 0, 0, 0),
    "паприка": (0, 0, 0, 0),
    "куркума": (0, 0, 0, 0),
    "корица": (0, 0, 0, 0),
    "карри": (0, 0, 0, 0),
    "уксус": (15, 0, 0, 0),
    "ванилин": (0, 0, 0, 0),
    "сода": (0, 0, 0, 0),
    "разрыхлитель": (0, 0, 0, 0),
    # Жиры и соусы
    "масло растительное": (884, 0, 99.9, 0),
    "масло оливковое": (884, 0, 99.9, 0),
    "подсолнечное масло": (884, 0, 99.9, 0),
    "кунжутное масло": (884, 0, 99.9, 0),
    "масло кокосовое": (862, 0, 99.0, 0),
    "масло сливочное": (717, 0.8, 81.0, 0.1),
    "арахисовая паста": (588, 25.0, 50.0, 20.0),
    "тахини": (595, 17.0, 54.0, 21.0),
    "майонез": (620, 1.5, 67.0, 3.0),
    "соевый соус": (53, 8.0, 0.1, 4.9),
    "кисло-сладкий соус": (140, 0.5, 0.2, 34.0),
    "сладкий чили соус": (175, 0.5, 0.3, 42.0),
    "соус терияки": (110, 3.0, 0.2, 24.0),
    "кетчуп": (105, 1.5, 0.2, 24.0),
    "горчица": (140, 6.0, 6.0, 11.0),
    "томатная паста": (82, 4.3, 0.5, 18.0),
    "пассата": (32, 1.5, 0.2, 6.0),
    "песто": (420, 4.5, 42.0, 4.0),
    "хумус": (220, 7.9, 14.0, 14.3),
    "кокосовое молоко": (185, 2.0, 18.0, 3.5),
    "овсяные сливки": (140, 1.0, 13.0, 5.0),
    "растительные сливки": (145, 1.0, 13.0, 6.0),
    "овсяное молоко": (48, 1.0, 1.5, 7.5),
    "соевое молоко": (45, 3.3, 1.8, 3.5),
    "миндальное молоко": (28, 0.6, 1.5, 3.0),
    "растительное молоко": (45, 1.5, 1.5, 6.0),
    "молоко": (54, 3.0, 2.5, 4.8),
    "сметана": (190, 2.6, 18.0, 3.4),
    "йогурт": (66, 5.0, 2.0, 6.0),
    # Белок
    "тофу": (120, 13.0, 7.0, 2.0),
    "темпе": (193, 20.0, 11.0, 8.0),
    "сейтан": (145, 25.0, 2.0, 6.0),
    "соевое мясо": (310, 50.0, 1.5, 22.0),
    "соевый фарш": (315, 50.0, 1.5, 22.0),
    "соевый гуляш": (315, 50.0, 1.5, 22.0),
    "веганские котлеты": (195, 14.0, 9.0, 14.0),
    "чечевица": (310, 24.0, 1.2, 52.0),
    "нут": (335, 19.5, 6.0, 52.0),
    "фасоль стручковая": (31, 1.8, 0.2, 5.0),
    "стручковая фасоль": (31, 1.8, 0.2, 5.0),
    "фасоль": (127, 8.7, 0.5, 22.0),
    "горох": (305, 21.0, 1.5, 52.0),
    "эдамаме": (121, 11.9, 5.2, 8.9),
    "куриное филе": (115, 23.6, 1.9, 0.4),
    "курица": (165, 20.0, 9.0, 0.0),
    "индейка": (125, 24.0, 2.5, 0.2),
    "говядина": (187, 19.0, 12.0, 0.0),
    "рыба": (135, 19.0, 6.0, 0.0),
    "лосось": (208, 20.0, 13.4, 0.0),
    "тунец": (130, 28.0, 1.0, 0.0),
    "яйцо": (155, 12.6, 11.0, 1.1),
    "творог": (121, 17.0, 5.0, 2.0),
    "сыр": (350, 24.0, 27.0, 1.5),
    "протеин": (380, 78.0, 4.0, 7.0),
    # Крупы и мучное
    "гречка": (330, 12.6, 3.3, 62.0),
    "рис": (344, 7.0, 1.0, 76.0),
    "овсянка": (352, 12.3, 6.1, 61.0),
    "овсяные хлопья": (352, 12.3, 6.1, 61.0),
    "киноа": (368, 14.1, 6.1, 64.2),
    "булгур": (342, 12.3, 1.3, 63.0),
    "пшено": (348, 11.5, 3.3, 66.5),
    "перловка": (320, 9.3, 1.1, 67.0),
    "кускус": (356, 12.8, 0.6, 72.0),
    "макароны": (348, 11.0, 1.5, 71.0),
    "спагетти": (348, 11.0, 1.5, 71.0),
    "паста": (348, 11.0, 1.5, 71.0),
    "фунчоза": (320, 0.5, 0.2, 79.0),
    "лапша": (345, 10.5, 1.5, 70.0),
    "мука": (342, 10.5, 1.3, 70.0),
    "нутовая мука": (356, 20.0, 6.0, 55.0),
    "лаваш": (260, 8.0, 1.2, 53.0),
    "тортилья": (285, 7.5, 6.0, 49.0),
    "хлеб": (245, 8.2, 1.5, 48.0),
    "пита": (266, 9.1, 1.2, 55.0),
    # Овощи и грибы
    "картофель": (77, 2.0, 0.4, 16.5),
    "батат": (86, 1.6, 0.1, 20.1),
    "помидор": (20, 0.9, 0.2, 3.9),
    "томат": (20, 0.9, 0.2, 3.9),
    "огурец": (15, 0.7, 0.1, 2.8),
    "болгарский перец": (27, 1.0, 0.2, 5.5),
    "перец сладкий": (27, 1.0, 0.2, 5.5),
    "лук": (40, 1.4, 0.2, 8.2),
    "чеснок": (149, 6.4, 0.5, 30.0),
    "морковь": (35, 1.3, 0.1, 7.2),
    "капуста": (28, 1.8, 0.1, 4.7),
    "брокколи": (34, 2.8, 0.4, 6.0),
    "цветная капуста": (25, 2.0, 0.3, 4.5),
    "цукини": (20, 1.2, 0.3, 3.5),
    "кабачок": (20, 1.2, 0.3, 3.5),
    "баклажан": (24, 1.2, 0.1, 4.5),
    "шпинат": (23, 2.9, 0.4, 2.0),
    "руккола": (25, 2.6, 0.7, 3.7),
    "зелень": (35, 2.5, 0.4, 5.0),
    "укроп": (38, 2.5, 0.5, 6.0),
    "петрушка": (45, 3.7, 0.4, 7.6),
    "кинза": (23, 2.1, 0.5, 3.7),
    "шампиньоны": (24, 3.1, 0.3, 3.3),
    "грибы": (28, 3.0, 0.5, 3.5),
    "свекла": (43, 1.6, 0.1, 9.6),
    "тыква": (26, 1.0, 0.1, 6.0),
    "авокадо": (160, 2.0, 14.7, 4.5),
    "овощная смесь": (42, 2.2, 0.3, 7.5),
    "кукуруза": (96, 3.3, 1.2, 18.0),
    "горошек": (73, 5.0, 0.2, 12.5),
    "оливки": (145, 1.0, 15.0, 3.5),
    # Фрукты, ягоды, орехи, сладкое
    "банан": (89, 1.1, 0.3, 21.8),
    "яблоко": (52, 0.4, 0.2, 12.0),
    "груша": (57, 0.4, 0.2, 13.5),
    "ягоды": (45, 0.9, 0.4, 9.0),
    "клубника": (33, 0.7, 0.3, 7.5),
    "черника": (57, 0.7, 0.3, 13.0),
    "лимон": (29, 0.9, 0.1, 4.5),
    "апельсин": (43, 0.9, 0.2, 9.0),
    "финики": (277, 2.5, 0.5, 69.0),
    "изюм": (264, 2.9, 0.6, 66.0),
    "грецкий орех": (654, 15.2, 65.2, 7.0),
    "миндаль": (579, 21.2, 49.9, 13.0),
    "кешью": (553, 18.2, 43.9, 27.0),
    "арахис": (567, 25.8, 49.2, 10.0),
    "орехи": (590, 18.0, 52.0, 14.0),
    "семечки": (584, 20.8, 51.5, 11.4),
    "тыквенные семечки": (559, 30.2, 49.0, 10.7),
    "семена чиа": (486, 16.5, 30.7, 14.0),
    "кунжут": (573, 17.7, 49.7, 12.0),
    "сироп": (260, 0.1, 0.0, 65.0),
    "мед": (304, 0.3, 0.0, 81.0),
    "сахар": (398, 0.0, 0.0, 99.8),
    "какао": (289, 24.3, 15.0, 27.9),
    "шоколад": (546, 5.5, 31.0, 58.0),
    # Готовые блюда и напитки (средние ориентиры на 100 г / 100 мл)
    "суп": (58, 2.6, 2.0, 6.8),
    "борщ": (62, 2.6, 2.4, 7.2),
    "плов": (165, 5.5, 5.0, 24.0),
    "салат": (98, 3.0, 6.5, 6.8),
    "пицца": (255, 10.5, 10.0, 30.0),
    "бургер": (260, 12.0, 13.0, 24.0),
    "шаурма": (210, 9.5, 9.5, 21.5),
    "шаверма": (210, 9.5, 9.5, 21.5),
    "торт": (360, 4.5, 18.0, 45.0),
    "мороженое": (210, 3.5, 11.0, 24.0),
    "булочка": (310, 7.5, 10.0, 48.0),
    "круассан": (406, 8.2, 21.0, 45.8),
    "блин": (220, 6.5, 8.5, 29.0),
    "сырник": (195, 11.0, 7.5, 20.0),
    "ролл": (165, 6.5, 4.5, 24.0),
    "латте": (48, 2.2, 2.0, 5.2),
    "капучино": (42, 2.0, 1.8, 4.5),
    "раф": (95, 2.0, 5.5, 9.5),
    "кофе": (15, 0.5, 0.4, 2.0),
    "смузи": (55, 1.0, 0.5, 12.0),
    "батончик": (365, 18.0, 12.0, 42.0),
    "йогурт": (72, 4.5, 2.5, 7.8),
    "кефир": (51, 3.0, 2.5, 4.0),
    "чай": (1, 0.0, 0.0, 0.2),
    "кола": (42, 0.0, 0.0, 10.6),
    "лимонад": (40, 0.0, 0.0, 10.0),
}

_PIECE_WEIGHTS_G: Dict[str, float] = {
    "яйцо": 55.0,
    "банан": 120.0,
    "яблоко": 160.0,
    "груша": 160.0,
    "авокадо": 150.0,
    "помидор": 120.0,
    "томат": 120.0,
    "огурец": 120.0,
    "картофель": 130.0,
    "батат": 180.0,
    "лук": 100.0,
    "морковь": 100.0,
    "болгарский перец": 140.0,
    "цукини": 220.0,
    "кабачок": 220.0,
    "баклажан": 220.0,
    "лимон": 80.0,
    "апельсин": 160.0,
    "лаваш": 100.0,
    "тортилья": 60.0,
    "хлеб": 35.0,
    "финики": 8.0,
    "чеснок": 5.0,
    "суп": 320.0,
    "борщ": 320.0,
    "плов": 250.0,
    "салат": 220.0,
    "пицца": 250.0,
    "бургер": 220.0,
    "шаурма": 320.0,
    "шаверма": 320.0,
    "торт": 130.0,
    "мороженое": 100.0,
    "булочка": 90.0,
    "круассан": 80.0,
    "блин": 160.0,
    "сырник": 75.0,
    "ролл": 200.0,
    "латте": 300.0,
    "капучино": 250.0,
    "раф": 300.0,
    "кофе": 250.0,
    "смузи": 300.0,
    "батончик": 55.0,
    "йогурт": 150.0,
    "кефир": 250.0,
    "вода": 250.0,
    "чай": 250.0,
    "кола": 250.0,
    "лимонад": 250.0,
}


def _food_stem(key: str) -> str:
    k = str(key or "").casefold().replace("ё", "е").strip()
    if len(k) >= 5 and k.endswith(("а", "я", "о", "е", "ь", "ы", "и")):
        return k[:-1]
    return k


_SORTED_NUTRITION_KEYS = sorted(_NUTRITION_DB.keys(), key=len, reverse=True)
_SORTED_NUTRITION_ENTRIES: Tuple[Tuple[str, str, str], ...] = tuple(
    (key, key.replace("ё", "е"), _food_stem(key))
    for key in _SORTED_NUTRITION_KEYS
)
_PIECE_WEIGHT_ENTRIES: Tuple[Tuple[str, str, float], ...] = tuple(
    (key, _food_stem(key), grams)
    for key, grams in _PIECE_WEIGHTS_G.items()
)

_WS_RE = re.compile(r"\s+")
_COLA_WORD_RE = re.compile(r"\bкол[аеуыо]й?\b")
_TEA_WORD_RE = re.compile(r"\bча[йюяе]\b")
_NEGATED_MODIFIER_RE = re.compile(
    r"(?iu)\bбез\s+(?:добавленн\w+\s+|добавления\s+)?[а-яёa-z]+(?:\s+и\s+[а-яёa-z]+)?\b"
)
_UNSET = object()


def format_equipment_labels(items: Iterable[str]) -> str:
    """Человекочитаемая строка домашнего инвентаря."""
    labels: List[str] = []
    for raw in items:
        key = str(raw or "").strip()
        if not key:
            continue
        if key in _EQUIPMENT_MAP:
            emoji, label = _EQUIPMENT_MAP[key]
            labels.append(f"{emoji} {label}")
        else:
            labels.append(f"🔧 {key}")
    return ", ".join(labels) if labels else "💪 Свой вес (по умолчанию)"


def calculate_daily_targets(
    user: Dict[str, Any],
    latest_weight: Optional[Dict[str, Any]] = None,
    *,
    workout_kcal_today: int = 0,
) -> Dict[str, Any]:
    """Посчитать личную суточную норму калорий и БЖУ (Mifflin-St Jeor + цель + тренировки)."""
    w_raw = (latest_weight or {}).get("weight")
    try:
        weight = float(w_raw) if w_raw and float(w_raw) > 0 else 0.0
    except (TypeError, ValueError):
        weight = 0.0

    is_estimated = False
    if weight <= 0:
        wt_raw = user.get("weight_target")
        try:
            weight = float(wt_raw) if wt_raw and float(wt_raw) > 0 else 75.0
        except (TypeError, ValueError):
            weight = 75.0
        is_estimated = True

    try:
        h_val = float(user.get("height_cm") or 0)
    except (TypeError, ValueError):
        h_val = 0.0
    if not (100.0 <= h_val <= 250.0):
        h_val = 172.0
        is_estimated = True

    try:
        age_val = int(user.get("age_years") or 0)
    except (TypeError, ValueError):
        age_val = 0
    if not (14 <= age_val <= 100):
        age_val = 28
        is_estimated = True

    sex_raw = str(user.get("sex") or user.get("gender") or "").strip().lower()
    if sex_raw in {"male", "m", "муж", "он"}:
        sex_offset = 5.0
        sex_key = "male"
    elif sex_raw in {"female", "f", "жен", "она"}:
        sex_offset = -161.0
        sex_key = "female"
    else:
        sex_offset = -78.0
        sex_key = "neutral"

    act_raw = str(user.get("activity_level") or "light").strip().lower()
    act_label, mult = ACTIVITY_MULTIPLIERS.get(act_raw, ACTIVITY_MULTIPLIERS["light"])

    goal_raw = str(user.get("weight_goal") or "loss").strip().lower()
    if goal_raw == "maintain":
        goal_raw = "keep"
    if goal_raw not in GOAL_LABELS:
        goal_raw = "loss"

    bf_raw = (latest_weight or {}).get("body_fat_pct")
    lean_mass_kg: Optional[float] = None
    if weight > 0 and bf_raw is not None:
        try:
            bf_val = float(bf_raw)
            if 5.0 <= bf_val <= 60.0:
                lean_mass_kg = round(weight * (1.0 - bf_val / 100.0), 1)
        except (TypeError, ValueError):
            lean_mass_kg = None

    if lean_mass_kg is not None and lean_mass_kg > 20.0:
        bmr = 370.0 + 21.6 * lean_mass_kg
        bmr_formula = "katch_mcardle"
    else:
        lean_mass_kg = None
        bmr = 10.0 * weight + 6.25 * h_val - 5.0 * age_val + sex_offset
        bmr_formula = "mifflin_st_jeor"
    tdee = bmr * mult

    if lean_mass_kg is not None:
        if goal_raw == "loss":
            kcal = max(1350.0, tdee * 0.85)
            protein_g = lean_mass_kg * 1.9
            fat_g = max(45.0, lean_mass_kg * 0.95)
        elif goal_raw == "recomp":
            kcal = max(1450.0, tdee * 0.90)
            protein_g = lean_mass_kg * 2.1
            fat_g = max(45.0, lean_mass_kg * 0.95)
        elif goal_raw == "gain":
            kcal = tdee * 1.10
            protein_g = lean_mass_kg * 2.0
            fat_g = max(50.0, lean_mass_kg * 1.0)
        else:
            kcal = tdee
            protein_g = lean_mass_kg * 1.6
            fat_g = max(45.0, lean_mass_kg * 0.95)
    else:
        if goal_raw == "loss":
            kcal = max(1350.0, tdee * 0.85)
            protein_g = weight * 1.6
        elif goal_raw == "recomp":
            kcal = max(1450.0, tdee * 0.90)
            protein_g = weight * 1.8
        elif goal_raw == "gain":
            kcal = tdee * 1.10
            protein_g = weight * 1.7
        else:
            kcal = tdee
            protein_g = weight * 1.3
        fat_g = max(40.0, weight * 0.85)

    try:
        custom_kcal = int(user.get("custom_kcal_target") or 0)
    except (TypeError, ValueError):
        custom_kcal = 0
    if custom_kcal >= 1000:
        kcal = float(custom_kcal)

    workout_bonus_kcal = int(round(max(0, int(workout_kcal_today or 0)) * 0.5))
    workout_bonus_protein = 10.0 if workout_bonus_kcal > 0 else 0.0
    kcal += workout_bonus_kcal
    protein_g += workout_bonus_protein

    carbs_g = max(80.0, (kcal - protein_g * 4.0 - fat_g * 9.0) / 4.0)

    return {
        "kcal": int(round(kcal)),
        "protein_g": int(round(protein_g)),
        "fat_g": int(round(fat_g)),
        "carbs_g": int(round(carbs_g)),
        "tdee": int(round(tdee)),
        "bmr": int(round(bmr)),
        "bmr_formula": bmr_formula,
        "lean_mass_kg": lean_mass_kg,
        "goal": goal_raw,
        "goal_label": GOAL_LABELS[goal_raw],
        "activity_level": act_raw if act_raw in ACTIVITY_MULTIPLIERS else "light",
        "activity_label": act_label,
        "sex": sex_key,
        "age_years": age_val,
        "height_cm": int(round(h_val)),
        "weight_kg": round(weight, 1),
        "is_estimated": is_estimated,
        "workout_bonus_kcal": workout_bonus_kcal,
        "mindful_mode": goal_raw == "mindful",
    }


def _strip_negated_modifiers(text: str) -> str:
    """Убрать отрицательные уточнения вида 'без сахара', 'без масла и соли' до поиска ингредиентов."""
    low = str(text or "").casefold().replace("ё", "е")
    if "без" in low:
        low = _NEGATED_MODIFIER_RE.sub(" ", low)
    if "  " in low or "\t" in low or "\n" in low or "\r" in low:
        return _WS_RE.sub(" ", low).strip()
    return low.strip()


def _match_nutrition_key(name: str) -> Optional[str]:
    low = _strip_negated_modifiers(name)
    if not low:
        return None
    for key, key_norm, _stem in _SORTED_NUTRITION_ENTRIES:
        if key_norm in low:
            return key
    for key, _key_norm, stem in _SORTED_NUTRITION_ENTRIES:
        if len(stem) >= 4 and stem in low:
            return key
    if "яиц" in low or "яич" in low or "яйц" in low:
        return "яйцо"
    if "кол" in low and _COLA_WORD_RE.search(low):
        return "кола"
    if "ча" in low and _TEA_WORD_RE.search(low):
        return "чай"
    return None


def _ingredient_grams(name: str, qty: float, unit: str) -> float:
    q = max(0.0, float(qty or 0.0))
    u = str(unit or "").strip().lower()
    low = str(name or "").casefold().replace("ё", "е")

    if any(tok in u for tok in ("щеп", "по вкусу")):
        return 1.0
    if u in {"г", "гр", "g", "мл", "ml"}:
        return q
    if u in {"кг", "kg", "л", "l"}:
        return q * 1000.0
    if any(tok in u for tok in ("ч.л", "tsp", "чайн")):
        return q * 5.0
    if any(tok in u for tok in ("ст.л", "tbsp", "стол")):
        return q * 15.0
    if any(tok in u for tok in ("стакан", "cup", "круж")):
        return q * 200.0
    if any(tok in u for tok in ("зуб",)):
        return q * 5.0
    if any(tok in u for tok in ("пуч",)):
        return q * 30.0
    if u in {"шт", "piece", "pieces", "порц", ""}:
        for key, stem, grams in _PIECE_WEIGHT_ENTRIES:
            if key in low or (len(stem) >= 4 and stem in low):
                return q * grams
        if "яиц" in low or "яйц" in low:
            return q * 55.0
        return q * 80.0
    return q * 60.0


def _normalize_nutrition_dict(
    raw: Any, *, estimated: bool = False, allow_zero: bool = False
) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    if allow_zero and ("kcal" not in raw or raw.get("kcal") is None):
        return None
    try:
        kcal = float(raw.get("kcal") if raw.get("kcal") is not None else 0)
        p = float(raw.get("protein_g") if raw.get("protein_g") is not None else raw.get("protein") or 0)
        f = float(raw.get("fat_g") if raw.get("fat_g") is not None else raw.get("fat") or 0)
        c = float(raw.get("carbs_g") if raw.get("carbs_g") is not None else raw.get("carbs") or 0)
    except (TypeError, ValueError):
        return None
    if allow_zero:
        if not (0.0 <= kcal <= 6000.0):
            return None
        if kcal == 0 and not str(raw.get("title") or "").strip():
            return None
    elif kcal <= 0:
        return None
    return {
        "kcal": int(round(kcal)),
        "protein_g": round(max(0.0, p), 1),
        "fat_g": round(max(0.0, f), 1),
        "carbs_g": round(max(0.0, c), 1),
        "estimated": bool(raw.get("estimated", estimated)),
    }


def estimate_recipe_nutrition(recipe: Dict[str, Any]) -> Dict[str, Any]:
    """Оценить КБЖУ одной порции рецепта (из сохранённого поля или по ингредиентам)."""
    existing = _normalize_nutrition_dict(recipe.get("nutrition"), estimated=False)
    if existing is not None:
        return existing

    servings = max(1, int(recipe.get("base_servings") or 1))
    total_kcal = 0.0
    total_p = 0.0
    total_f = 0.0
    total_c = 0.0
    non_staple_count = 0

    for ing in recipe.get("ingredients") or []:
        if not isinstance(ing, dict):
            continue
        iname = str(ing.get("name") or "").strip()
        if not iname:
            continue
        grams = _ingredient_grams(iname, float(ing.get("qty") or 1.0), str(ing.get("unit") or ""))
        key = _match_nutrition_key(iname)
        if key is not None:
            k100, p100, f100, c100 = _NUTRITION_DB[key]
        else:
            k100, p100, f100, c100 = (110.0, 4.0, 3.0, 16.0)
        if k100 > 0:
            non_staple_count += 1
        factor = grams / 100.0
        total_kcal += k100 * factor
        total_p += p100 * factor
        total_f += f100 * factor
        total_c += c100 * factor

    if total_kcal <= 10 and non_staple_count > 0:
        total_kcal = 280.0 * servings
        total_p = 12.0 * servings
        total_f = 9.0 * servings
        total_c = 36.0 * servings

    return {
        "kcal": int(round(total_kcal / servings)),
        "protein_g": round(total_p / servings, 1),
        "fat_g": round(total_f / servings, 1),
        "carbs_g": round(total_c / servings, 1),
        "estimated": True,
    }


async def get_daily_nutrition_advice(
    db,
    user: Dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
    wellness: Optional[Dict[str, Any]] = None,
    workout_stats: Optional[Dict[str, Any]] = None,
    latest_weight: Any = _UNSET,
) -> Dict[str, Any]:
    """Рассчитать текущий баланс КБЖУ на день и подсказку: что добрать, а что ограничить."""
    mod = _hub()
    now = now_utc or mod.utc_now()
    tz = str(user.get("timezone") or "UTC")
    local_date = mod.local_date_str(now, tz)
    user_id = int(user["id"])

    eff_weight = (
        await mod.repo.get_latest_weight(db, user_id)
        if latest_weight is _UNSET
        else latest_weight
    )
    week_workouts = (
        workout_stats
        if workout_stats is not None
        else (await mod.repo.workout_stats_week(db, user_id, local_date) or {})
    )
    wellness_row = wellness if wellness is not None else (await mod.repo.get_wellness(db, user_id) or {})
    meal_profile = str(wellness_row.get("meal_profile") or "").strip().lower()
    targets = calculate_daily_targets(
        user,
        eff_weight,
        workout_kcal_today=int(week_workouts.get("today_kcal_burned") or 0),
    )
    meals = await mod.repo.list_meal_logs(db, user_id, local_date)
    if getattr(mod.repo.daily_nutrition_totals, "__module__", "") != "db.repos.nutrition_repo":
        eaten = await mod.repo.daily_nutrition_totals(db, user_id, local_date)
    else:
        eaten = {
            "kcal": round(sum(float(m.get("kcal") or 0.0) for m in meals)),
            "protein_g": round(sum(float(m.get("protein_g") or 0.0) for m in meals), 1),
            "fat_g": round(sum(float(m.get("fat_g") or 0.0) for m in meals), 1),
            "carbs_g": round(sum(float(m.get("carbs_g") or 0.0) for m in meals), 1),
            "meals_count": len(meals),
        }

    remaining = {
        "kcal": max(0, int(round(targets["kcal"] - eaten["kcal"]))),
        "protein_g": max(0, int(round(targets["protein_g"] - eaten["protein_g"]))),
        "fat_g": max(0, int(round(targets["fat_g"] - eaten["fat_g"]))),
        "carbs_g": max(0, int(round(targets["carbs_g"] - eaten["carbs_g"]))),
    }
    over = {
        "kcal": max(0, int(round(eaten["kcal"] - targets["kcal"]))),
        "protein_g": max(0, int(round(eaten["protein_g"] - targets["protein_g"]))),
        "fat_g": max(0, int(round(eaten["fat_g"] - targets["fat_g"]))),
        "carbs_g": max(0, int(round(eaten["carbs_g"] - targets["carbs_g"]))),
    }

    eat_more: List[str] = []
    go_easy_on: List[str] = []

    if remaining["protein_g"] >= 25:
        if meal_profile == "vegan":
            eat_more.append("растительный белок (тофу, чечевица, нут, фасоль, эдамаме или протеин)")
        elif meal_profile == "vegetarian":
            eat_more.append("белок (яйца, творог, греческий йогурт, сыр, тофу или чечевицу)")
        else:
            eat_more.append("белок (курица, рыба, яйца, творог, греческий йогурт или тофу)")
    if remaining["kcal"] >= 350 and remaining["carbs_g"] >= 35:
        eat_more.append("сложные углеводы и объём (гречка, киноа, овощи, зелень)")
    if remaining["kcal"] > 0 and not eat_more:
        eat_more.append("лёгкое сбалансированное блюдо с овощами и зеленью")

    if over["kcal"] > 0 or remaining["kcal"] <= 250:
        go_easy_on.append("калорийные перекусы, десерты и плотные соусы")
    if over["fat_g"] > 0 or remaining["fat_g"] <= 15:
        go_easy_on.append("лишнее масло, орехи, авокадо и жареное (жиры почти выбраны)")
    if over["carbs_g"] > 0 or remaining["carbs_g"] <= 30:
        go_easy_on.append("сладкое, выпечка и быстрые углеводы")

    summary_line = (
        f"Осталось ~{remaining['kcal']} ккал · "
        f"Б +{remaining['protein_g']} г · Ж ≤{remaining['fat_g']} г · У +{remaining['carbs_g']} г"
    )
    chef_parts = [
        f"Цель пользователя: {targets['goal_label']}.",
        (
            f"На день осталось: {remaining['kcal']} из {targets['kcal']} ккал, "
            f"нужно добрать белка {remaining['protein_g']} г, лимит жиров ~{remaining['fat_g']} г, "
            f"углеводов ~{remaining['carbs_g']} г."
        ),
    ]
    if eat_more:
        chef_parts.append(f"Сделать акцент на: {'; '.join(eat_more)}.")
    if go_easy_on:
        chef_parts.append(f"Воздержаться / минимизировать: {'; '.join(go_easy_on)}.")

    return {
        "local_date": local_date,
        "targets": targets,
        "eaten": eaten,
        "remaining": remaining,
        "over": over,
        "eat_more": eat_more,
        "go_easy_on": go_easy_on,
        "summary_line": summary_line,
        "chef_hint": " ".join(chef_parts),
        "meals": meals,
    }


def score_recipe_for_macros(
    recipe_nutrition: Dict[str, Any], advice: Dict[str, Any]
) -> float:
    """Оценка соответствия блюда текущему остатку КБЖУ (прибавка к рейтингу подбора)."""
    remaining = advice.get("remaining") or {}
    over = advice.get("over") or {}
    eaten = advice.get("eaten") or {}
    rem_kcal = float(remaining.get("kcal") or 0)
    rem_p = float(remaining.get("protein_g") or 0)
    rem_f = float(remaining.get("fat_g") or 0)

    r_kcal = float(recipe_nutrition.get("kcal") or 0)
    r_p = float(recipe_nutrition.get("protein_g") or 0)
    r_f = float(recipe_nutrition.get("fat_g") or 0)

    delta = 0.0
    if rem_kcal > 0 and r_kcal > 0:
        if r_kcal <= rem_kcal + 60:
            delta += 5.0
        elif r_kcal > rem_kcal + 180 and int(eaten.get("meals_count") or 0) > 0:
            delta -= 7.0
    elif int(over.get("kcal") or 0) > 0 and r_kcal > 450:
        delta -= 8.0

    if rem_p >= 20 and r_p >= 14:
        delta += min(10.0, r_p / 2.5)
    if (rem_f <= 15 or int(over.get("fat_g") or 0) > 0) and r_f >= 22:
        delta -= 5.0

    return round(max(-12.0, min(16.0, delta)), 2)
