import random
from typing import Dict, Literal

Tone = Literal["soft", "neutral", "pushy"]

TONE_LABELS: Dict[str, str] = {
    "soft": "Бережный",
    "neutral": "Ровный",
    "pushy": "Прямой",
}


def tone_label(tone: str | None) -> str:
    """Вернуть человеческое русское название стиля общения."""
    key = str(tone or "soft").strip().lower()
    return TONE_LABELS.get(key, TONE_LABELS["soft"])


def _ensure_period(text: str) -> str:
    clean = str(text or "").strip()
    if not clean:
        return ""
    if clean[-1] in ".!?…":
        return clean
    return f"{clean}."


def tone_message(tone: Tone, base: str) -> str:
    """Вернуть сообщение без навязчивых шаблонных приписок."""
    del tone
    return base


def tone_short_ack(tone: Tone, action: str) -> str:
    if tone == "soft":
        return random.choice((
            f"Готово: {action}.",
            f"Отметила: {action}. Хороший шаг.",
            f"Закрыто: {action}. Можно не спешить.",
        ))
    if tone == "pushy":
        return random.choice((
            f"Зафиксировала: {action}. Двигаемся дальше.",
            f"Готово: {action}. Что дальше?",
            f"Отметила: {action}. Держим темп.",
        ))
    return f"Отметила: {action}."


def tone_ack(tone: Tone, text: str) -> str:
    """Короткое человеческое подтверждение действия."""
    clean = str(text or "").strip().rstrip(".")
    if tone == "pushy":
        return _ensure_period(f"Готово: {clean} — идём дальше")
    return _ensure_period(f"Готово: {clean}")


def tone_error(tone: Tone, text: str) -> str:
    """Короткая подсказка при ошибке без осуждения."""
    clean = str(text or "").strip().rstrip(".")
    if tone == "soft":
        return f"Не вышло: {clean}. Попробуем ещё раз?"
    if tone == "pushy":
        return f"Не сработало: {clean}. Давай ещё раз."
    return f"Не вышло: {clean}."
