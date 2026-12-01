from typing import Any, Mapping


def format_quantity(amount: float | int | None, unit: str | None) -> str:
    """
    Вернуть человекочитаемую строку количества: \"100 г\", \"2 шт\", \"1.5 л\".

    Используется для отображения запасов на кухне.
    """
    if amount is None:
        amount = 0
    try:
        value = float(amount)
    except (TypeError, ValueError):
        value = 0.0
    u = (unit or "").strip()
    u_low = u.lower().rstrip(".")
    # normalize common units for RU UI
    u_map = {
        "g": "г",
        "гр": "г",
        "г": "г",
        "грам": "г",
        "грамм": "г",
        "грамма": "г",
        "граммов": "г",
        "kg": "кг",
        "кг": "кг",
        "кило": "кг",
        "килограмм": "кг",
        "килограмма": "кг",
        "килограммов": "кг",
        "ml": "мл",
        "мл": "мл",
        "миллилитр": "мл",
        "миллилитра": "мл",
        "миллилитров": "мл",
        "l": "л",
        "л": "л",
        "литр": "л",
        "литра": "л",
        "литров": "л",
        "шт": "шт",
        "штук": "шт",
        "штука": "шт",
        "штуки": "шт",
        "штучки": "шт",
        "штучек": "шт",
        "piece": "шт",
        "pieces": "шт",
        "уп": "уп",
        "упак": "уп",
        "упаковка": "уп",
        "упаковки": "уп",
        "упаковок": "уп",
        "пачка": "уп",
        "пачки": "уп",
        "пачек": "уп",
        "банка": "бан.",
        "банки": "бан.",
        "банок": "бан.",
        "бан": "бан.",
    }
    u_norm = u_map.get(u_low, u)
    # Для красивого вывода избегаем научной нотации (3e+02) и длинных хвостов
    rounded = round(value, 2)
    if abs(rounded - round(rounded)) < 1e-6:
        num = str(int(round(rounded)))
    else:
        num = f"{rounded:.2f}".rstrip("0").rstrip(".")
    return f"{num} {u_norm or 'шт'}".strip()


def is_low(item: Mapping[str, Any]) -> bool:
    """
    Определить, что продукт почти закончился.

    Приоритет: если есть user-defined low_threshold — используем его.
    Иначе применяем простые эвристики по единице измерения.
    """
    try:
        amount = float(item.get("amount") or 0)
    except (TypeError, ValueError):
        amount = 0.0

    low_threshold = item.get("low_threshold")
    if low_threshold is not None:
        try:
            threshold = float(low_threshold)
        except (TypeError, ValueError):
            threshold = 0.0
        return amount <= threshold

    unit = (item.get("unit") or "шт").lower().rstrip(".")

    # Базовые пороги по умолчанию
    if unit in {"g", "гр", "г", "грамм", "грамма", "граммов", "ml", "мл", "миллилитр", "миллилитра", "миллилитров"}:
        return amount <= 100  # меньше стакана/маленькой порции
    if unit in {"kg", "кг", "килограмм", "килограмма", "килограммов", "l", "л", "литр", "литра", "литров"}:
        return amount <= 0.25  # меньше четверти упаковки

    # Для штук — когда осталась одна или меньше
    return amount <= 1
