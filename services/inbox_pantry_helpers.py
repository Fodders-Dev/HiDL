"""Чистые текстовые и временные помощники разбора продуктов, порций и слотов."""

from __future__ import annotations

import datetime
import re
from typing import Any, Optional, Sequence

from db import repositories as repo
from utils.time import parse_hhmm

_TOKEN_WORD_RE = re.compile(r"[а-яёa-z0-9]+", re.IGNORECASE)
_SLOT_CLAUSE_SPLIT_RE = re.compile(r"(?:(?<!\d)|(?<=:\d{2}))\.(?!\d)|[!?\n;]+")
_COMMA_SPLIT_RE = re.compile(r"\s*,\s*")

_PANTRY_KG_G_RE = re.compile(
    r"(?iu)(\d+)\s*(?:кг|килограмм\w*)\s+(\d+)\s*(?:г|гр|грамм\w*)\b"
)
_PANTRY_PER_PACK_WEIGHT_RE = re.compile(
    r"(?iu)\bпо\s+(\d+(?:[.,]\d+)?)\s*(кг|килограмм\w*|г|гр|грамм\w*|мл|миллилитр\w*|л|литр\w*)\b"
)
_PANTRY_TOTAL_WEIGHT_RE = re.compile(
    r"(?iu)\b(?:по\s+массе|массой|весом|всего|итого|это)\s*(?:около\s*)?"
    r"(\d+(?:[.,]\d+)?)\s*(кг|килограмм\w*|г|гр|грамм\w*|мл|миллилитр\w*|л|литр\w*)\b"
)


def _resolve_pantry_qty_unit(qty: float, unit: str, source_quote: str) -> tuple[float, str]:
    """Отдавать приоритет весу/объёму над штуками/банками и нормализовать единицу."""
    cur_qty = max(0.01, float(qty or 1.0))
    _, cur_kind, cur_canon = repo._pantry_unit_base(cur_qty, str(unit or "шт"))  # noqa: SLF001
    quote = (source_quote or "").strip()

    if cur_kind not in {"weight", "volume"} and quote:
        m_kgg = _PANTRY_KG_G_RE.search(quote)
        if m_kgg:
            total_kg = round(int(m_kgg.group(1)) + int(m_kgg.group(2)) / 1000.0, 3)
            if total_kg > 0:
                return total_kg, "kg"

        m_pack = _PANTRY_PER_PACK_WEIGHT_RE.search(quote)
        if m_pack and cur_qty > 1.0:
            per_val = float(m_pack.group(1).replace(",", "."))
            _, _, pack_canon = repo._pantry_unit_base(per_val, m_pack.group(2))  # noqa: SLF001
            total_val = round(cur_qty * per_val, 3)
            if total_val > 0:
                return total_val, pack_canon

        m_tot = _PANTRY_TOTAL_WEIGHT_RE.search(quote)
        if m_tot:
            tot_val = float(m_tot.group(1).replace(",", "."))
            _, _, tot_canon = repo._pantry_unit_base(tot_val, m_tot.group(2))  # noqa: SLF001
            if tot_val > 0:
                return round(tot_val, 3), tot_canon

    return round(cur_qty, 3), cur_canon


def _compute_end_hhmm(start_hhmm: str, duration_minutes: int) -> str:
    st_t = parse_hhmm(start_hhmm) or datetime.time(9, 0)
    st_min = st_t.hour * 60 + st_t.minute
    dur = max(15, min(720, int(duration_minutes or 60)))
    en_min = min(23 * 60 + 59, st_min + dur)
    if en_min <= st_min:
        en_min = min(23 * 60 + 59, st_min + 15)
    return f"{en_min // 60:02d}:{en_min % 60:02d}"


def _build_meal_raw_for_parse(
    inbox_row: dict[str, Any],
    *,
    source_quote: str,
    title_hint: str,
    is_single_item: bool,
) -> tuple[str, str, str]:
    sq = (source_quote or "").strip()
    th = (title_hint or "").strip()
    full_raw = str(inbox_row.get("raw_text") or "").strip()
    if is_single_item and full_raw and len(full_raw) > len(sq):
        raw_for_parse = full_raw
    elif sq and th and th.casefold() not in sq.casefold() and sq.casefold() not in th.casefold():
        raw_for_parse = f"{th}. {sq}"
    else:
        raw_for_parse = (sq or th or full_raw).strip()
    return raw_for_parse, sq, th


def _text_mentions_vocab(text: str, vocab_names: Sequence[str]) -> bool:
    if not text or not vocab_names:
        return False


def _merge_meal_times_slot(existing_raw: str, slot: str, hhmm: str) -> str:
    """Обновить ТОЛЬКО указанный слот (breakfast/lunch/dinner) в строке meal_times, сохраняя остальные."""
    valid: list[str] = []
    for part in str(existing_raw or "").split(","):
        p = parse_hhmm(part.strip())
        if p is not None:
            valid.append(p.strftime("%H:%M"))
    if not valid:
        valid = ["13:00", "19:00"]

    bf: Optional[str] = None
    lu: str = "13:00"
    di: str = "19:00"
    if len(valid) >= 3:
        bf, lu, di = valid[0], valid[1], valid[2]
    elif len(valid) == 2:
        lu, di = valid[0], valid[1]
    elif len(valid) == 1:
        lu = valid[0]

    parsed_new = parse_hhmm(hhmm)
    norm_new = parsed_new.strftime("%H:%M") if parsed_new is not None else hhmm
    if slot == "breakfast":
        bf = norm_new
    elif slot == "lunch":
        lu = norm_new
    elif slot == "dinner":
        di = norm_new
    return ",".join(x for x in (bf, lu, di) if x)


_HABIT_DISABLE_BREAKFAST_RE = re.compile(
    r"(?iu)(?:\b(?:я\s+|обычно\s+|вообще\s+)?не\s+(?:завтракаю|ем\s+по\s+утрам|ем\s+утром)\b|"
    r"\b(?:отключи|убери|не\s+напоминай\s+про)\s+(?:слот\s+)?завтрак\w*\b)"
)
_HABIT_DISABLE_LUNCH_RE = re.compile(
    r"(?iu)(?:\b(?:я\s+|обычно\s+|вообще\s+)?не\s+обедаю\b|\bв\s+обед\s+не\s+ем\b|\bбез\s+обеда\b|"
    r"\bтолько\s+завтрак\s+и\s+ужин\b|"
    r"\b(?:отключи|убери|не\s+напоминай\s+про)\s+(?:слот\s+)?обед\w*\b)"
)
_HABIT_DISABLE_DINNER_RE = re.compile(
    r"(?iu)(?:\b(?:я\s+|обычно\s+|вообще\s+)?не\s+ужинаю\b|\bвечером\s+не\s+ем\b|"
    r"\b(?:отключи|убери|не\s+напоминай\s+про)\s+(?:слот\s+)?ужин\w*\b)"
)
_ONE_OFF_SKIP_SLOT_RE = re.compile(
    r"(?iu)\b(?:сегодня|щас|сейчас|пропускаю|пропущу|не\s+буду|не\s+стал[аи]?|не\s+успел[аи]?)\b"
)
_EXPLICIT_DISABLE_CMD_RE = re.compile(
    r"(?iu)\b(?:отключи|убери|не\s+напоминай|обычно|вообще|только\s+завтрак\s+и\s+ужин)\b"
)


_SLOT_META_ONLY_RE = re.compile(
    r"(?iu)^(?:пожалуйста|спасибо|ок|окей|ладно|убери(?:те)?(?:\s+(?:слот|из\s+пульса|напоминания))?|"
    r"не\s+(?:надо|нужно|спрашивай(?:те)?|напоминай(?:те)?|пиши(?:те)?))[\s,!.]*$"
)


def _extract_habitual_disabled_meal_slots(raw_text: str) -> list[str]:
    clean = str(raw_text or "").strip().replace("ё", "е")
    if not clean:
        return []
    if _ONE_OFF_SKIP_SLOT_RE.search(clean) and not _EXPLICIT_DISABLE_CMD_RE.search(clean):
        return []
    found: list[str] = []
    if _HABIT_DISABLE_BREAKFAST_RE.search(clean):
        found.append("breakfast")
    if _HABIT_DISABLE_LUNCH_RE.search(clean):
        found.append("lunch")
    if _HABIT_DISABLE_DINNER_RE.search(clean):
        found.append("dinner")
    return found


def _strip_slot_pref_clauses(raw_text: str) -> str:
    kept_parts: list[str] = []
    for chunk in _SLOT_CLAUSE_SPLIT_RE.split(str(raw_text or "").strip()):
        part = chunk.strip(" ,")
        if not part:
            continue
        if not _extract_habitual_disabled_meal_slots(part):
            kept_parts.append(part)
            continue
        if "," in part:
            sub_kept = [
                sub.strip()
                for sub in _COMMA_SPLIT_RE.split(part)
                if sub.strip() and not _extract_habitual_disabled_meal_slots(sub)
            ]
            if sub_kept:
                kept_parts.append(", ".join(sub_kept))
    return ". ".join(kept_parts).strip()
