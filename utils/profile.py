"""Profile-mode and modular feature-flag helpers shared by handlers and framework-free services."""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

ALL_MODULES: tuple[str, ...] = ("day", "kitchen", "home", "wellness", "family")

MODULE_META: dict[str, tuple[str, str, str]] = {
    "day": ("🎯", "Дела и день", "План дня, Агент дня, календарь, голосовой инбокс"),
    "kitchen": ("🍽", "Еда и холодильник", "Холодильник, рецепты, меню на 3 дня, покупки"),
    "home": ("🏠", "Дом и быт", "Регулярка, финансы, Память дома, гардероб"),
    "wellness": ("💚", "Здоровье и КБЖУ", "КБЖУ, тренировки, витамины, сон и ритм"),
    "family": ("💞", "Семья / Наш дом", "Общий холодильник, покупки и поручения с партнёром"),
}


def is_student_mode(user: Any) -> bool:
    """Return whether a user mapping represents the student profile."""
    if user is None:
        return False
    try:
        return user.get("profile_mode", "adult") == "student"
    except AttributeError:
        return False


def get_enabled_modules(user: Any) -> tuple[str, ...]:
    """Return enabled HiDL modules for a user; empty/unset preserves all modules for legacy accounts."""
    if user is None:
        return ALL_MODULES
    try:
        raw = user.get("enabled_modules_json")
    except AttributeError:
        return ALL_MODULES
    if raw is None or not str(raw).strip():
        return ALL_MODULES
    try:
        parsed = json.loads(str(raw))
    except Exception:
        return ALL_MODULES
    if not isinstance(parsed, (list, tuple)):
        return ALL_MODULES
    allowed = [str(m).strip().lower() for m in parsed if str(m).strip().lower() in ALL_MODULES]
    ordered = ["day"]
    for mod in ALL_MODULES:
        if mod != "day" and mod in allowed and mod not in ordered:
            ordered.append(mod)
    return tuple(ordered)


def is_module_enabled(user: Any, module: str) -> bool:
    """Return whether a feature domain module is active for the user."""
    mod = str(module or "").strip().lower()
    if mod not in ALL_MODULES:
        return False
    if is_student_mode(user):
        return mod in {"day", "wellness"}
    if mod == "day":
        return True
    return mod in get_enabled_modules(user)


def is_karma_enabled(user: Any) -> bool:
    """Return whether Karma score & strict tone are enabled for the user."""
    if user is None:
        return True
    try:
        val = user.get("karma_enabled")
    except AttributeError:
        return True
    if val is None:
        return True
    return bool(int(val))


def format_modules_list(modules: Sequence[str] | Mapping[str, Any]) -> list[str]:
    """Normalize a list/sequence of module keys into canonical order with 'day' included."""
    if isinstance(modules, Mapping):
        seq = list(get_enabled_modules(modules))
    else:
        seq = [str(m).strip().lower() for m in modules if str(m).strip().lower() in ALL_MODULES]
    ordered = ["day"]
    for mod in ALL_MODULES:
        if mod != "day" and mod in seq and mod not in ordered:
            ordered.append(mod)
    return ordered


TOGGLEABLE_PULSE_SLOTS: tuple[str, ...] = (
    "wake",
    "breakfast",
    "lunch",
    "afternoon",
    "dinner",
    "winddown",
    "bedtime",
)


def get_disabled_pulse_slots(user: Any) -> set[str]:
    """Return a normalized set of disabled pulse slot_keys for a user."""
    if user is None:
        return set()
    try:
        raw = user.get("disabled_pulse_slots_json")
    except AttributeError:
        return set()
    if raw is None or not str(raw).strip():
        return set()
    try:
        parsed = json.loads(str(raw))
    except Exception:
        return set()
    if not isinstance(parsed, (list, tuple, set)):
        return set()
    allowed = set(TOGGLEABLE_PULSE_SLOTS)
    return {str(x).strip().lower() for x in parsed if str(x or "").strip().lower() in allowed}


def is_pulse_slot_enabled(user: Any, slot_key: str) -> bool:
    """Return whether a given pulse slot_key is enabled for the user."""
    key = str(slot_key or "").strip().lower()
    if not key:
        return True
    return key not in get_disabled_pulse_slots(user)

