"""Парсинг приёмов пищи (фото, этикетки, ноль-кал напитки, текст, словарь STT, Web/LLM) и примерка блюд HiDL."""

from __future__ import annotations

import base64
import datetime
import html as _html_mod
import re
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from services import coach_knowledge, nutrition_web
from services.nutrition_catalog import (
    _NUTRITION_DB,
    _WS_RE,
    COACH_MODES,
    _ingredient_grams,
    _match_nutrition_key,
    _normalize_nutrition_dict,
)
from services.nutrition_labels import (
    _KCAL_VALUE_RE,
    _MEAL_PARTS_SPLIT_RE,
    _detect_vague_meal,
    _parse_label_math_offline,
    _parse_zero_calorie_drink,
)

if TYPE_CHECKING:
    from llm_client import LLMClient


def _hub():
    import services.fitness_nutrition as _mod
    return _mod


_MEAL_PARSE_PROMPT = (
    "Ты — нутриционист HiDL. По описанию, фото тарелки или фото этикетки/состава оцени КБЖУ за съеденную порцию.\n"
    "Ответь СТРОГО валидным JSON-объектом вида:\n"
    "{\"title\": str, \"meal_slot\": \"breakfast\"|\"lunch\"|\"dinner\"|\"snack\", "
    "\"kcal\": float, \"protein_g\": float, \"fat_g\": float, \"carbs_g\": float, "
    "\"is_nutrition_label\": bool, \"per_100g\": {\"kcal\": float, \"protein_g\": float, \"fat_g\": float, \"carbs_g\": float}|null, "
    "\"serving_g\": float, \"brand_or_place\": str, "
    "\"confidence\": \"high\"|\"medium\"|\"low\", \"needs_clarification\": bool, \"clarification_question\": str}.\n"
    "Правила:\n"
    "1. Если на фото таблица пищевой ценности (КБЖУ на 100 г/мл): поставь is_nutrition_label=true, заполни точные per_100g, "
    "вытащи название продукта и в kcal/protein_g/fat_g/carbs_g посчитай порцию (из комментария пользователя или стандартной упаковки serving_g).\n"
    "2. Напитки без калорий и сахара (кола зеро / без сахара / без калорий, вода, чай или чёрный кофе без сахара и молока): "
    "ставь kcal=0, protein_g=0, fat_g=0, carbs_g=0, needs_clarification=false.\n"
    "3. Учитывай профиль питания пользователя из контекста: если профиль vegan/vegetarian, считай блюда растительными "
    "(например, 'фарш', 'котлета', 'молоко', 'сыр' — растительные/веганские, типа Hi!) и не спрашивай, какое мясо использовалось.\n"
    "4. Если пользователь ссылается на вчерашний или недавний приём пищи ('то, что ел вчера', 'как вчера', 'доел вчерашнее') "
    "и он есть в списке недавних приёмов пищи в контексте — используй и при необходимости отмасштабируй его КБЖУ, не задавай лишних вопросов.\n"
    "5. Если описание достаточно понятное (\"банан\", \"овсянка 80 г\", \"латте 300 мл\", \"гречка с тофу\", \"блин с ветчиной и сыром в теремке\"): "
    "needs_clarification=false, clarification_question=\"\". Не мучай лишними вопросами.\n"
    "6. Ставь needs_clarification=true и короткий вопрос (1 фраза по-русски, например \"Какие блины и сколько штук?\") "
    "ТОЛЬКО если совсем непонятен размер/начинка/состав (\"поел суп\", \"блины в теремке\", \"кофе с булочкой\", \"съел торт\", \"пообедал в кафе\"), "
    "но при этом всё равно заполни лучшую примерную оценку kcal/БЖУ."
)

_UNIT_DOT_NUM_RE = re.compile(r"(?iu)\b(кг|kg|г|гр|g|мл|ml|л|l|шт)\.\s*(\d)")
_PROTEIN_INLINE_RE = re.compile(r"(?:б|белк[а-я]*|p)\s*[:=]?\s*(\d+(?:[.,]\d+)?)")
_FAT_INLINE_RE = re.compile(r"(?:ж|жир[а-я]*|f)\s*[:=]?\s*(\d+(?:[.,]\d+)?)")
_CARBS_INLINE_RE = re.compile(r"(?:у|углев[а-я]*|c)\s*[:=]?\s*(\d+(?:[.,]\d+)?)")
_DIGITS_TAIL_RE = re.compile(r"\d+.*$")
_PART_QTY_UNIT_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(кг|kg|г|гр|g|мл|ml|л|l|шт|стакан\w*|круж\w*|порц\w*)?"
)
_PART_QTY_UNIT_PRE_RE = re.compile(
    r"(?iu)\b(кг|kg|г|гр|g|мл|ml|л|l|шт)\b\.?\s*(\d+(?:[.,]\d+)?)"
)
_SLOT_BREAKFAST_RE = re.compile(r"\b(?:breakfast|завтрак|позавтракал\w*|с\s+утра)\b")
_SLOT_LUNCH_RE = re.compile(r"\b(?:lunch|обед|пообедал\w*)\b")
_SLOT_DINNER_RE = re.compile(r"\b(?:dinner|ужин|поужинал\w*)\b")
_SLOT_SNACK_RE = re.compile(r"\b(?:snack|перекус\w*|полдник)\b")
_RECENT_MEAL_REF_RE = re.compile(
    r"(?iu)\b(?:вчера|позавчера|вчерашн\w*|прошл\w*|то\s*,?\s*что\s+ел|"
    r"как\s+вчера|то\s+же|такой\s+же|такую\s+же|доел\w*|осталось)\b"
)
_CAFFEINE_DRINK_RE = re.compile(
    r"(?iu)\b(?:кофе\w*|латте|капучино|эспрессо|американо|раф|энергетик\w*|матч[аиу])\b"
)
_CAFFEINE_ADVICE_MENTION_RE = re.compile(r"(?iu)кофеин|декоф|сбить\s+сон|помешать\s+сну")

_RU_CASE_SUFFIXES = (
    "иями", "ями", "ами", "ого", "ему", "ыми", "ими",
    "ой", "ей", "ий", "ый", "ом", "ем", "ам", "ям", "ах", "ях",
    "ую", "юю", "ая", "яя", "ою", "ею", "ов", "ев",
    "а", "я", "у", "ю", "е", "о", "ы", "и",
)
_PHONETIC_WORD_RE = re.compile(r"[a-zа-яё]+", re.IGNORECASE)
_VOCAB_MODIFIER_SKIP = {
    "консервированный", "консервированная", "консервированное", "консервированные",
    "свежий", "свежая", "свежее", "свежие", "молодой", "молодая", "молодые",
    "белый", "белая", "белое", "белые", "красный", "красная", "красное", "красные",
    "черный", "черная", "черное", "черные", "зеленый", "зеленая", "зеленое",
    "классический", "классическая", "классическое", "мини", "сухой", "сухая", "сухое",
    "вареный", "вареная", "жареный", "жареная", "тушеный", "тушеная",
    "лайт", "light", "без", "сахара", "вкусвилл", "самокат", "перекресток",
    "шеф", "green", "meat", "nemoloko", "напиток", "филе", "фарш", "паста",
}
_PHONETIC_STOPWORDS = {
    "один", "одна", "одно", "одну", "два", "две", "три", "четыре", "пять", "шесть",
    "семь", "восемь", "девять", "десять", "пара", "пару", "половина", "половину",
    "грамм", "грамма", "граммов", "килограмм", "литр", "литра", "литров", "штук", "штуки",
    "порция", "порции", "порцию", "ложка", "ложки", "ложек", "стакан", "стакана", "кусок", "куска",
    "завтрак", "обед", "ужин", "перекус", "полдник",
    "позавтракал", "позавтракала", "пообедал", "пообедала", "поужинал", "поужинала",
    "перекусил", "перекусила", "закусил", "закусила", "съел", "съела", "поел", "поела",
    "выпил", "выпила", "доел", "доела", "запил", "запила", "запивал", "запивала",
    "вчера", "позавчера", "сегодня", "утром", "днем", "вечером", "ночью",
    "всегда", "обычно", "обычная", "обычное", "обычный", "обычную", "стандартная",
    "примерно", "около", "почти", "более", "менее", "очень", "много", "мало",
    "дома", "кафе", "ресторане", "столовой", "работе",
    "пловом", "плов", "супом", "кашей", "салатом", "бульоном", "соусом", "гарниром",
    "маслом", "сахаром", "молоком", "сливками", "сметаной", "сыром", "хлебом", "хлеба", "сыров",
    "мясом", "рыбой", "курицей", "яйцом", "яйцами", "овощами", "фруктами", "водой", "чаем", "кофе",
    "если", "когда", "потом", "после", "перед", "меня", "тебя", "себя", "него", "нее",
    "было", "будет", "были", "есть", "нету", "можно", "нужно", "надо", "хочу", "буду",
    "стал", "стала", "словом", "делом", "разом", "такой", "такая", "такое", "такую",
    "этот", "этого", "этой", "этим", "этих", "который", "которая", "которые", "которого",
    "вкусный", "вкусная", "вкусное", "горячий", "холодный", "целый", "целая",
    "большой", "большая", "маленький", "маленькая", "средний", "средняя",
    "сладкий", "соленый", "острый", "самокат", "вкусвилл", "перекресток", "яндекс", "теремок", "теремке",
}


def _parse_meal_offline(raw_text: str, title_hint: str = "") -> Optional[Dict[str, Any]]:
    text = _WS_RE.sub(" ", str(raw_text or "").strip())
    if not text:
        return None
    label_res = _parse_label_math_offline(text, title_hint=title_hint)
    if label_res is not None:
        return label_res
    zero_res = _parse_zero_calorie_drink(text, title_hint=title_hint)
    if zero_res is not None:
        return zero_res

    low = text.casefold().replace("ё", "е")

    kcal_m = _KCAL_VALUE_RE.search(low)
    if kcal_m:
        kcal = float(kcal_m.group(1).replace(",", "."))
        p_m = _PROTEIN_INLINE_RE.search(low)
        f_m = _FAT_INLINE_RE.search(low)
        c_m = _CARBS_INLINE_RE.search(low)
        p = float(p_m.group(1).replace(",", ".")) if p_m else round(kcal * 0.20 / 4.0, 1)
        f = float(f_m.group(1).replace(",", ".")) if f_m else round(kcal * 0.28 / 9.0, 1)
        c = float(c_m.group(1).replace(",", ".")) if c_m else round(kcal * 0.52 / 4.0, 1)
        clean_title = (
            title_hint.strip()[:70]
            if len(str(title_hint or "").strip()) >= 3
            else (_DIGITS_TAIL_RE.sub("", text).strip(" -:,.") or text[:50])
        )
        return {
            "title": clean_title,
            "meal_slot": "snack",
            "kcal": int(round(kcal)),
            "protein_g": round(p, 1),
            "fat_g": round(f, 1),
            "carbs_g": round(c, 1),
        }

    work_text = _UNIT_DOT_NUM_RE.sub(r"\1 \2", text)
    parts = [p.strip() for p in _MEAL_PARTS_SPLIT_RE.split(work_text) if p.strip()]
    total_k, total_p, total_f, total_c = 0.0, 0.0, 0.0, 0.0
    matched_any = False
    for part in parts:
        key = _match_nutrition_key(part)
        if key is None:
            continue
        qty_m = _PART_QTY_UNIT_RE.search(part.lower())
        pre_m = _PART_QTY_UNIT_PRE_RE.search(part.lower())
        if qty_m and qty_m.group(2):
            qty = float(qty_m.group(1).replace(",", "."))
            unit = qty_m.group(2)
        elif pre_m:
            unit = pre_m.group(1)
            qty = float(pre_m.group(2).replace(",", "."))
        elif qty_m and qty_m.group(1):
            qty = float(qty_m.group(1).replace(",", "."))
            unit = "г" if qty >= 15 else "шт"
        else:
            qty = 1.0
            unit = "шт"
        grams = _ingredient_grams(part, qty, unit)
        k100, p100, f100, c100 = _NUTRITION_DB[key]
        matched_any = True
        factor = grams / 100.0
        total_k += k100 * factor
        total_p += p100 * factor
        total_f += f100 * factor
        total_c += c100 * factor

    if not matched_any:
        total_k, total_p, total_f, total_c = 150.0, 5.0, 5.0, 20.0
    clean_hint = str(title_hint or "").strip()
    out_title = clean_hint[:70] if len(clean_hint) >= 3 else text[:70]
    return {
        "title": out_title,
        "meal_slot": "snack",
        "kcal": int(round(max(0.0, total_k) if matched_any else max(10.0, total_k))),
        "protein_g": round(total_p, 1),
        "fat_g": round(total_f, 1),
        "carbs_g": round(total_c, 1),
    }


async def _maybe_save_label_product(
    db,
    user_id: Optional[int],
    title: str,
    per_100g: Optional[Dict[str, Any]],
    *,
    brand: str = "",
    serving_g: float = 100.0,
    source: str = "label",
) -> None:
    if db is None or user_id is None or not isinstance(per_100g, dict):
        return
    try:
        k100 = float(per_100g.get("kcal") or 0.0)
    except (TypeError, ValueError):
        k100 = 0.0
    if k100 <= 0 or not title or title.lower().startswith("продукт ("):
        return
    clean_title = nutrition_web.normalize_food_query(title)
    if len(clean_title) < 3:
        return
    await _hub().repo.upsert_user_food_product(
        db,
        int(user_id),
        clean_title,
        title.strip(),
        brand=brand,
        per_100g={
            "kcal": round(k100, 1),
            "protein_g": round(float(per_100g.get("protein_g") or per_100g.get("protein") or 0.0), 1),
            "fat_g": round(float(per_100g.get("fat_g") or per_100g.get("fat") or 0.0), 1),
            "carbs_g": round(float(per_100g.get("carbs_g") or per_100g.get("carbs") or 0.0), 1),
        },
        default_serving_g=float(serving_g or 100.0),
        source=source,
    )


def infer_meal_slot(raw_text: str, category_hint: str = "", default: str = "snack") -> str:
    """Определить приём пищи (breakfast/lunch/dinner/snack) по подсказке и тексту."""
    combined = f"{category_hint or ''} {raw_text or ''}".casefold().replace("ё", "е")
    if _SLOT_BREAKFAST_RE.search(combined):
        return "breakfast"
    if _SLOT_LUNCH_RE.search(combined):
        return "lunch"
    if _SLOT_DINNER_RE.search(combined):
        return "dinner"
    if _SLOT_SNACK_RE.search(combined):
        return "snack"
    return default if default in {"breakfast", "lunch", "dinner", "snack"} else "snack"


async def _parse_meal_from_image(
    *,
    image_bytes: bytes,
    image_mime: str,
    clean_text: str,
    client: LLMClient,
    db,
    user_id: Optional[int],
    allow_clarification: bool,
) -> Dict[str, Any]:
    if not client.is_configured():
        return {"ok": False, "error": "llm_not_configured"}
    b64 = base64.b64encode(image_bytes).decode("ascii")
    data_url = f"data:{image_mime};base64,{b64}"
    user_msg = (
        "Оцени это фото: если это блюдо — посчитай КБЖУ тарелки; если это этикетка/состав — вытащи per_100g и посчитай порцию."
        + (f" Комментарий: {clean_text}" if clean_text else "")
    )
    res = await client.complete_json(
        _MEAL_PARSE_PROMPT, user_msg, temperature=0.1, max_tokens=600, image_data_urls=[data_url]
    )
    if not res.ok or not isinstance(res.data, dict):
        return {"ok": False, "error": res.error or "vision_parse_failed"}
    norm = _normalize_nutrition_dict(
        res.data, estimated=not bool(res.data.get("is_nutrition_label")), allow_zero=True
    )
    if not norm:
        return {"ok": False, "error": "no_meal_found"}
    slot = str(res.data.get("meal_slot") or "snack").strip().lower()
    title = str(res.data.get("title") or clean_text or "Блюдо по фото").strip()
    is_label = bool(res.data.get("is_nutrition_label"))
    per_100 = res.data.get("per_100g") if isinstance(res.data.get("per_100g"), dict) else None
    srv_g = float(res.data.get("serving_g") or 100.0) if res.data.get("serving_g") else 100.0

    if is_label and per_100 and clean_text:
        exp_g, _ = nutrition_web.extract_requested_grams_and_mult(clean_text, default_serving_g=srv_g)
        if exp_g is not None and float(per_100.get("kcal") or 0) > 0:
            fac = exp_g / 100.0
            norm = {
                "kcal": int(round(float(per_100.get("kcal") or 0) * fac)),
                "protein_g": round(float(per_100.get("protein_g") or 0) * fac, 1),
                "fat_g": round(float(per_100.get("fat_g") or 0) * fac, 1),
                "carbs_g": round(float(per_100.get("carbs_g") or 0) * fac, 1),
                "estimated": False,
            }
            srv_g = exp_g

    if is_label and per_100:
        await _maybe_save_label_product(
            db,
            user_id,
            title,
            per_100,
            brand=str(res.data.get("brand_or_place") or ""),
            serving_g=srv_g,
            source="vision_label",
        )
    clar_q = str(res.data.get("clarification_question") or "").strip() if allow_clarification else ""
    needs_clar = bool(res.data.get("needs_clarification")) and bool(clar_q) and allow_clarification
    return {
        "ok": True,
        "used_llm": True,
        "title": title,
        "meal_slot": slot if slot in {"breakfast", "lunch", "dinner", "snack"} else "snack",
        "is_nutrition_label": is_label,
        "per_100g": per_100 or {},
        "serving_g": srv_g,
        "needs_clarification": needs_clar,
        "clarification_question": clar_q,
        **norm,
    }


async def _try_fast_zero_or_label_meal(
    *,
    clean_text: str,
    title_hint: str,
    inferred_slot: str,
    db,
    user_id: Optional[int],
) -> Optional[Dict[str, Any]]:
    label_hit = _parse_label_math_offline(clean_text, title_hint=title_hint)
    if label_hit is not None:
        await _maybe_save_label_product(
            db,
            user_id,
            label_hit["title"],
            label_hit.get("per_100g"),
            serving_g=float(label_hit.get("serving_g") or 100.0),
            source="text_label",
        )
        return {"ok": True, "used_llm": False, "estimated": False, **label_hit, "meal_slot": inferred_slot}

    zero_hit = _parse_zero_calorie_drink(clean_text, title_hint=title_hint)
    if zero_hit is not None:
        return {"ok": True, "used_llm": False, **zero_hit, "meal_slot": inferred_slot}
    return None


def _split_ru_case_stem(word: str) -> Tuple[str, str]:
    w = str(word or "").casefold().replace("ё", "е")
    for suf in _RU_CASE_SUFFIXES:
        if w.endswith(suf) and (len(w) - len(suf)) >= 3:
            return w[: -len(suf)], suf
    return w, ""


def _bounded_edit_distance(a: str, b: str, *, max_dist: int = 2) -> int:
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > max_dist:
        return max_dist + 1
    prev = list(range(lb + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        row_min = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            val = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            cur.append(val)
            if val < row_min:
                row_min = val
        if row_min > max_dist:
            return max_dist + 1
        prev = cur
    return prev[-1]


def _normalize_meal_text_with_vocab(
    text: str,
    *,
    pantry_names: Optional[List[str]] = None,
    recipe_names: Optional[List[str]] = None,
) -> Tuple[str, List[Tuple[str, str]]]:
    """Исправить вероятные фонетические опечатки STT (например, 'мута' -> 'нута') по словарю холодильника и рецептов."""
    raw = str(text or "")
    terms = [str(x or "").strip() for x in (list(pantry_names or []) + list(recipe_names or [])) if str(x or "").strip()]
    if not raw or not terms:
        return raw, []

    vocab: List[Tuple[str, str]] = []
    seen_stems: set[str] = set()
    for term in terms:
        low_term = term.casefold().replace("ё", "е")
        for tok in _PHONETIC_WORD_RE.findall(low_term):
            if len(tok) < 3 or tok in _VOCAB_MODIFIER_SKIP or tok in _PHONETIC_STOPWORDS:
                continue
            stem, _ = _split_ru_case_stem(tok)
            if len(stem) >= 3 and stem not in seen_stems:
                seen_stems.add(stem)
                vocab.append((tok, stem))
    if not vocab:
        return raw, []

    fixes: List[Tuple[str, str]] = []
    out_parts: List[str] = []
    last_idx = 0
    for m in _PHONETIC_WORD_RE.finditer(raw):
        orig_tok = m.group(0)
        low_tok = orig_tok.casefold().replace("ё", "е")
        out_parts.append(raw[last_idx : m.start()])
        last_idx = m.end()

        if len(low_tok) < 4 or low_tok in _PHONETIC_STOPWORDS or _match_nutrition_key(low_tok) is not None:
            out_parts.append(orig_tok)
            continue

        tok_stem, tok_suf = _split_ru_case_stem(low_tok)
        if tok_stem in seen_stems or _match_nutrition_key(tok_stem) is not None:
            out_parts.append(orig_tok)
            continue

        best_rep: Optional[str] = None
        best_dist = 99
        for vt, vt_stem in vocab:
            if tok_stem == vt_stem or low_tok == vt:
                best_rep = None
                break
            max_d = 1 if max(len(tok_stem), len(vt_stem)) <= 6 else 2
            d_stem = _bounded_edit_distance(tok_stem, vt_stem, max_dist=max_d)
            d_full = _bounded_edit_distance(low_tok, vt, max_dist=max_d)
            d = min(d_stem, d_full)
            if d > max_d:
                continue
            if len(set(tok_stem) & set(vt_stem)) < 2:
                continue
            if d < best_dist:
                best_dist = d
                if d_full <= d_stem and not tok_suf:
                    best_rep = vt
                elif vt.endswith(tok_suf) and tok_suf:
                    best_rep = vt_stem + tok_suf
                elif tok_suf and len(vt_stem) <= 5:
                    best_rep = vt_stem + tok_suf
                else:
                    best_rep = vt_stem + tok_suf if tok_suf else vt

        if best_rep and best_rep != low_tok:
            rep = best_rep[:1].upper() + best_rep[1:] if orig_tok[:1].isupper() else best_rep
            fixes.append((orig_tok, rep))
            out_parts.append(rep)
        else:
            out_parts.append(orig_tok)

    out_parts.append(raw[last_idx:])
    return "".join(out_parts), fixes


async def _resolve_meal_with_llm_or_web(
    *,
    clean_text: str,
    inferred_slot: str,
    client: LLMClient,
    db,
    user_id: Optional[int],
    allow_clarification: bool,
    allow_web_lookup: bool,
    web_lookup_fn: Optional[nutrition_web.SearchFn],
    pantry_names: Optional[List[str]] = None,
    recipe_names: Optional[List[str]] = None,
    phonetic_fixes: Optional[List[Tuple[str, str]]] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    mod = _hub()
    allow_net_now = bool(
        allow_web_lookup
        and (web_lookup_fn is not None or nutrition_web.needs_web_nutrition_lookup(clean_text))
    )
    lookup_rec = await nutrition_web.lookup_food_nutrition(
        db,
        user_id,
        clean_text,
        allow_network=allow_net_now,
        llm_client_instance=client,
        web_fn=web_lookup_fn,
    )
    vague_q = _detect_vague_meal(clean_text) if allow_clarification else None
    if lookup_rec is not None:
        scaled = nutrition_web.scale_lookup_record(lookup_rec, clean_text)
        if scaled is not None:
            eff_q = vague_q
            if allow_clarification:
                title_low = str(scaled.get("title") or "").casefold()
                if any(tok in title_low for tok in ("не включ", "не указан", "без учёта", "без учета")):
                    eff_q = "Уточни объём/порцию недостающего напитка или добавок (или ответь «примерно»)"
                elif (
                    vague_q
                    and float(scaled.get("serving_g") or 0) > 0
                    and scaled.get("lookup_source") in {"web_search", "openfoodfacts"}
                    and "половник" in vague_q
                ):
                    eff_q = None
            return {
                "ok": True,
                "used_llm": scaled["lookup_source"] == "web_search",
                "title": scaled["title"],
                "meal_slot": inferred_slot,
                "kcal": scaled["kcal"],
                "protein_g": scaled["protein_g"],
                "fat_g": scaled["fat_g"],
                "carbs_g": scaled["carbs_g"],
                "estimated": scaled["lookup_source"] not in {"my_label", "openfoodfacts"},
                "lookup_source": scaled["lookup_source"],
                "lookup_url": scaled["lookup_url"],
                "needs_clarification": bool(eff_q),
                "clarification_question": eff_q or "",
            }, vague_q

    if client.is_configured():
        llm_prompt = f"Оцени КБЖУ съеденного:\n{clean_text}"
        ctx_lines: List[str] = []
        if db is not None and user_id is not None:
            try:
                wellness = await mod.repo.get_wellness(db, int(user_id)) or {}
                meal_profile = str(wellness.get("meal_profile") or "").strip().lower()
                if meal_profile and meal_profile != "omnivore":
                    ctx_lines.append(f"Профиль питания пользователя: {meal_profile}")
                if _RECENT_MEAL_REF_RE.search(clean_text):
                    cur = await db.execute(
                        """
                        SELECT local_date, meal_slot, title, kcal, protein_g, fat_g, carbs_g
                        FROM meal_logs
                        WHERE user_id = ?
                        ORDER BY id DESC
                        LIMIT 6
                        """,
                        (int(user_id),),
                    )
                    recent_rows = await cur.fetchall()
                    if recent_rows:
                        ctx_lines.append("Недавние приёмы пищи пользователя:")
                        for mr in recent_rows:
                            r = dict(mr)
                            ctx_lines.append(
                                f"- {r.get('local_date')} ({r.get('meal_slot')}): {r.get('title')} — "
                                f"{int(round(float(r.get('kcal') or 0)))} ккал "
                                f"(Б{round(float(r.get('protein_g') or 0), 1)}/"
                                f"Ж{round(float(r.get('fat_g') or 0), 1)}/"
                                f"У{round(float(r.get('carbs_g') or 0), 1)})"
                            )
            except Exception:
                pass
        if pantry_names:
            ctx_lines.append("Продукты в холодильнике пользователя: " + ", ".join(pantry_names[:20]))
        if recipe_names:
            ctx_lines.append("Личные рецепты пользователя: " + ", ".join(recipe_names[:12]))
        if phonetic_fixes:
            ctx_lines.append(
                "Учтены вероятные опечатки STT по словарю кухни: "
                + ", ".join(f"{src} -> {dst}" for src, dst in phonetic_fixes)
            )
        if ctx_lines:
            llm_prompt += "\n\nКонтекст:\n" + "\n".join(ctx_lines)

        res = await client.complete_json(
            _MEAL_PARSE_PROMPT, llm_prompt, temperature=0.1, max_tokens=550
        )
        if res.ok and isinstance(res.data, dict):
            norm = _normalize_nutrition_dict(res.data, estimated=True, allow_zero=True)
            if norm:
                slot = str(res.data.get("meal_slot") or "snack").strip().lower()
                if slot not in {"breakfast", "lunch", "dinner", "snack"}:
                    slot = inferred_slot
                elif slot == "snack" and inferred_slot != "snack":
                    slot = inferred_slot
                clar_q = str(res.data.get("clarification_question") or "").strip() if allow_clarification else ""
                needs_clar = bool(res.data.get("needs_clarification")) and bool(clar_q) and allow_clarification
                return {
                    "ok": True,
                    "used_llm": True,
                    "title": str(res.data.get("title") or clean_text[:60]).strip(),
                    "meal_slot": slot,
                    "needs_clarification": needs_clar,
                    "clarification_question": clar_q,
                    **norm,
                }, vague_q

    return None, vague_q


async def parse_meal_input(
    *,
    raw_text: str = "",
    image_bytes: Optional[bytes] = None,
    image_mime: str = "image/jpeg",
    llm_client_instance: Optional[LLMClient] = None,
    db=None,
    user_id: Optional[int] = None,
    allow_clarification: bool = True,
    allow_web_lookup: bool = True,
    web_lookup_fn: Optional[nutrition_web.SearchFn] = None,
    title_hint: str = "",
    meal_slot_hint: str = "",
    pantry_names: Optional[List[str]] = None,
    recipe_names: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Распознать приём пищи (КБЖУ) по фото тарелки/этикетки, тексту, этикетке или меню в сети."""
    mod = _hub()
    client = llm_client_instance or mod.default_llm_client
    clean_text = str(raw_text or "").strip()
    inferred_slot = infer_meal_slot(clean_text, category_hint=meal_slot_hint)

    if image_bytes:
        return await _parse_meal_from_image(
            image_bytes=image_bytes,
            image_mime=image_mime,
            clean_text=clean_text,
            client=client,
            db=db,
            user_id=user_id,
            allow_clarification=allow_clarification,
        )

    if not clean_text:
        return {"ok": False, "error": "empty_input"}

    eff_pantry_names = list(pantry_names) if pantry_names is not None else []
    eff_recipe_names = list(recipe_names) if recipe_names is not None else []
    if db is not None and user_id is not None:
        if pantry_names is None:
            try:
                p_rows = await mod.repo.list_active_fresh_pantry_items(db, int(user_id))
                eff_pantry_names = [
                    str(dict(r).get("name") or "").strip()
                    for r in p_rows
                    if dict(r).get("name")
                ][:30]
            except Exception:
                eff_pantry_names = []
        if recipe_names is None:
            try:
                r_rows = await mod.repo.list_user_recipes(db, int(user_id), limit=20)
                eff_recipe_names = [
                    str(r.get("title") or "").strip()
                    for r in r_rows
                    if r.get("title")
                ][:20]
            except Exception:
                eff_recipe_names = []

    norm_text, phonetic_fixes = _normalize_meal_text_with_vocab(
        clean_text,
        pantry_names=eff_pantry_names,
        recipe_names=eff_recipe_names,
    )
    eff_title_hint = title_hint
    if title_hint and (eff_pantry_names or eff_recipe_names):
        eff_title_hint, _ = _normalize_meal_text_with_vocab(
            title_hint,
            pantry_names=eff_pantry_names,
            recipe_names=eff_recipe_names,
        )

    fast_hit = await _try_fast_zero_or_label_meal(
        clean_text=norm_text,
        title_hint=eff_title_hint,
        inferred_slot=inferred_slot,
        db=db,
        user_id=user_id,
    )
    if fast_hit is not None:
        return fast_hit

    resolved, vague_q = await _resolve_meal_with_llm_or_web(
        clean_text=norm_text,
        inferred_slot=inferred_slot,
        client=client,
        db=db,
        user_id=user_id,
        allow_clarification=allow_clarification,
        allow_web_lookup=allow_web_lookup,
        web_lookup_fn=web_lookup_fn,
        pantry_names=eff_pantry_names,
        recipe_names=eff_recipe_names,
        phonetic_fixes=phonetic_fixes,
    )
    if resolved is not None:
        if phonetic_fixes:
            resolved["normalized_text"] = norm_text
            resolved["phonetic_fixes"] = phonetic_fixes
        return resolved

    offline = _parse_meal_offline(norm_text, title_hint=eff_title_hint)
    if not offline:
        return {"ok": False, "error": "no_meal_found"}
    out = {
        "ok": True,
        "used_llm": False,
        "needs_clarification": bool(vague_q),
        "clarification_question": vague_q or "",
        **offline,
        "meal_slot": inferred_slot,
    }
    if phonetic_fixes:
        out["normalized_text"] = norm_text
        out["phonetic_fixes"] = phonetic_fixes
    return out


def _mins_until_sleep_for_user(user: Dict[str, Any], now: datetime.datetime) -> int:
    try:
        from utils.time import format_time_local, parse_hhmm
        local_hhmm = format_time_local(now, str(user.get("timezone") or "UTC"))
        now_t = parse_hhmm(local_hhmm) or datetime.time(12, 0)
        sleep_t = parse_hhmm(str(user.get("sleep_time") or "23:00")) or datetime.time(23, 0)
        now_m = now_t.hour * 60 + now_t.minute
        sleep_m = sleep_t.hour * 60 + sleep_t.minute
        if sleep_m < now_m and now_m - sleep_m > 360:
            sleep_m += 24 * 60
        return sleep_m - now_m
    except Exception:
        return 180


def _build_meal_check_offline_advice(
    *,
    mindful: bool,
    verdict: str,
    coach_mode: str,
    d_kcal: int,
    d_p: float,
    rem: Dict[str, Any],
    rem_after_kcal: int,
    rem_after_fat: float,
    half_kcal: int,
    pantry_names: List[str],
    is_late_night: bool,
) -> str:
    late_note = " Уже поздно (до отбоя меньше часа) — тяжёлое перед сном хуже ложится." if is_late_night else ""
    alt_note = f" Дома есть: {', '.join(pantry_names[:4])}." if pantry_names else ""
    if mindful:
        return (
            f"Порция потянет примерно на {d_kcal} ккал (Б {d_p:g}г).{late_note} "
            "Если хочется именно этого — съешь спокойно и без чувства вины, прислушиваясь к сытости."
        )
    if verdict == "fits":
        p_plus = " Отлично помогает добрать белок." if rem["protein_g"] >= 20 and d_p >= 14 else ""
        return (
            f"Спокойно влезает в норму: останется ещё ~{max(0, rem_after_kcal)} ккал на сегодня.{p_plus}{late_note}"
        )
    if verdict == "tight":
        if coach_mode == "gentle":
            return (
                f"Вплотную к дневному лимиту ({rem_after_kcal:+} ккал). Если очень хочется — бери смело половину (~{half_kcal} ккал) или просто сделай более лёгкий приём позже.{late_note}"
            )
        if coach_mode == "strict":
            return (
                f"На грани ({rem_after_kcal:+} ккал{', по жирам перекос' if rem_after_fat < 0 else ''}). Лучше взять полпорции (~{half_kcal} ккал) и добрать белок.{alt_note}{late_note}"
            )
        return (
            f"Почти впритык ({rem_after_kcal:+} ккал от остатка). Удобный компромисс — полпорции (~{half_kcal} ккал) или вариант с белком.{alt_note}{late_note}"
        )
    over_k = abs(rem_after_kcal)
    if coach_mode == "gentle":
        return (
            f"Целиком даст +{over_k} ккал сверх нормы. Ничего страшного — можно взять полпорции (~{half_kcal} ккал) с овощами/водой или выбрать что-то полегче.{alt_note}{late_note}"
        )
    if coach_mode == "strict":
        return (
            f"Сейчас будет ощутимый перебор (+{over_k} ккал"
            + (f", жиры +{abs(rem_after_fat):g} г" if rem_after_fat < -2 else "")
            + f"). Тормози перед полной порцией — максимум полпорции (~{half_kcal} ккал) или белковая альтернатива.{alt_note}{late_note}"
        )
    return (
        f"Целиком выйдет за дневной коридор (+{over_k} ккал). Если хочется — бери полпорции (~{half_kcal} ккал) или замени на вариант с высоким белком.{alt_note}{late_note}"
    )


def _build_meal_check_feedback(
    *,
    dish: Dict[str, Any],
    advice_body: str,
    verdict: str,
    mindful: bool,
    rem: Dict[str, Any],
    d_kcal: int,
    d_p: float,
    d_f: float,
    d_c: float,
    caffeine_night_warn: bool,
) -> str:
    if caffeine_night_warn and not _CAFFEINE_ADVICE_MENTION_RE.search(advice_body):
        advice_body = (
            f"{advice_body} ☕ Поздний кофеин может сбить сон — лучше декоф или перенести на утро."
        ).strip()

    src_note = ""
    if dish.get("lookup_source") == "openfoodfacts":
        src_note = " · Open Food Facts"
    elif dish.get("lookup_source") == "web_search":
        src_note = " · из меню в сети"
    elif dish.get("lookup_source") == "my_label":
        src_note = " · по твоей этикетке"

    v_badge = (
        "🧘 <b>Осознанный выбор</b>"
        if mindful
        else "✅ <b>Отлично вписывается</b>"
        if verdict == "fits"
        else "⚖ <b>На грани лимита</b>"
        if verdict == "tight"
        else "⚠️ <b>Будет перебор на сегодня</b>"
    )
    header = (
        f"{v_badge}\n"
        f"🍽 <b>{_html_mod.escape(dish['title'])}</b>{src_note}\n"
        f"🔥 ~<b>{d_kcal} ккал</b> (Б {d_p:g}г / Ж {d_f:g}г / У {d_c:g}г)\n"
    )
    if not mindful:
        header += f"📊 Сейчас осталось: <b>{rem['kcal']} ккал</b> · белок +{rem['protein_g']} г\n"
    return f"{header}\n{advice_body}".strip()


async def evaluate_meal_check(
    db,
    user: Dict[str, Any],
    meal_text: str,
    *,
    now_utc: Optional[datetime.datetime] = None,
    llm_client_instance: Optional[LLMClient] = None,
    web_lookup_fn: Optional[nutrition_web.SearchFn] = None,
) -> Dict[str, Any]:
    """Примерить планируемое блюдо к остатку КБЖУ, времени до отбоя и цели/стилю коуча."""
    mod = _hub()
    now = now_utc or mod.utc_now()
    clean_meal = str(meal_text or "").strip()
    if not clean_meal:
        return {"ok": False, "error": "empty_meal"}

    dish = await mod.parse_meal_input(
        raw_text=clean_meal,
        llm_client_instance=llm_client_instance,
        db=db,
        user_id=int(user["id"]),
        allow_clarification=False,
        allow_web_lookup=True,
        web_lookup_fn=web_lookup_fn,
    )
    if not dish.get("ok"):
        return {"ok": False, "error": "dish_parse_failed"}

    wellness_row = await mod.repo.get_wellness(db, int(user["id"])) or {}
    advice = await mod.get_daily_nutrition_advice(db, user, now_utc=now, wellness=wellness_row)
    targets = advice["targets"]
    rem = advice["remaining"]
    mindful = bool(targets.get("mindful_mode"))
    coach_mode = str(user.get("coach_mode") or "balanced").strip().lower()
    if coach_mode not in COACH_MODES:
        coach_mode = "balanced"
    mins_left = _mins_until_sleep_for_user(user, now)
    local_hour = now.replace(tzinfo=datetime.timezone.utc).astimezone(
        mod.tzinfo_from_string(str(user.get("timezone") or "UTC"))
    ).hour
    is_late_night = local_hour >= 22 or local_hour < 4 or mins_left <= 65
    is_caffeine = bool(_CAFFEINE_DRINK_RE.search(f"{clean_meal} {dish.get('title') or ''}"))
    caffeine_night_warn = is_caffeine and (local_hour >= 22 or local_hour < 4 or mins_left <= 90)

    d_kcal = int(round(float(dish.get("kcal") or 0)))
    d_p = float(dish.get("protein_g") or 0)
    d_f = float(dish.get("fat_g") or 0)
    d_c = float(dish.get("carbs_g") or 0)

    rem_after_kcal = int(rem["kcal"]) - d_kcal
    rem_after_fat = round(float(rem["fat_g"]) - d_f, 1)

    if mindful:
        verdict = "fits"
    elif rem_after_kcal >= -60 and rem_after_fat >= -5:
        verdict = "fits"
    elif rem_after_kcal >= -260:
        verdict = "tight"
    else:
        verdict = "over"

    local_today = mod.local_date_str(now, str(user.get("timezone") or "UTC"))
    pantry_rows = await mod.repo.list_active_fresh_pantry_items(db, int(user["id"]), local_today)
    pantry_names = [str(dict(r).get("name") or "") for r in pantry_rows if dict(r).get("name")][:10]
    half_kcal = max(10, int(round(d_kcal * 0.5)))

    client = llm_client_instance or mod.default_llm_client
    advice_body = ""
    if client.is_configured():
        directive = mod.get_coach_directive(user)
        pantry_line = ", ".join(pantry_names) if pantry_names else "холодильник не заполнен"
        latest_w = await mod.repo.get_latest_weight(db, int(user["id"]))
        meal_prof = str(wellness_row.get("meal_profile") or "")
        cards = coach_knowledge.select_coach_principles(
            {
                "latest": latest_w or {},
                "nutrition_advice": {"targets": targets, "eaten": advice.get("eaten") or {}},
                "meal_profile": meal_prof,
                "weight_goal": str(user.get("weight_goal") or targets.get("goal") or "loss"),
            },
            f"{dish.get('title', '')} {'перебор' if verdict == 'over' else ''}",
            limit=1,
        )
        coach_hint = coach_knowledge.format_coach_knowledge_for_llm(cards)
        sys_p = (
            "Ты — коуч по питанию HiDL. Пользователь ещё НЕ съел блюдо, а примеряет его к своему дню. "
            "Ответь коротко (2–4 предложения, без ** и ## Markdown), опирайся ТОЛЬКО на точные цифры ниже и соблюдай стиль коуча. "
            "Если кандидат — сладкий перекус к чаю (круассан, шоколад, печенье, торт, десерт), НЕ предлагай есть вприкуску с ним тофу, котлеты, фасоль или суп; "
            "вместо этого оцени саму порцию, предложи половину или подходящую сладкую/лёгкую альтернативу (йогурт, фрукт, орехи, протеиновый батончик)."
        )
        usr_p = (
            f"{directive}\n"
            + (f"{coach_hint}\n" if coach_hint else "")
            + f"Кандидат: {dish['title']} — ~{d_kcal} ккал (Б {d_p:g}г / Ж {d_f:g}г / У {d_c:g}г).\n"
            f"Остаток дня ДО этого блюда: {rem['kcal']} ккал, белка добрать {rem['protein_g']} г, лимит жиров {rem['fat_g']} г.\n"
            f"До отбоя: {mins_left} мин (местное время ~{local_hour:02d}:00).\n"
            + ("Внимание: сейчас позднее время суток, кофеин может ухудшить засыпание.\n" if caffeine_night_warn else "")
            + f"Дома в холодильнике: {pantry_line}.\n"
            "Скажи, стоит ли есть целиком, взять полпорции или чем заменить/дополнить."
        )
        res = await client.complete_text(sys_p, usr_p, temperature=0.3, max_tokens=260)
        if res.ok and res.text.strip():
            from services.advice_service import _llm_text_to_safe_html
            advice_body = _llm_text_to_safe_html(res.text)

    if not advice_body:
        advice_body = _build_meal_check_offline_advice(
            mindful=mindful,
            verdict=verdict,
            coach_mode=coach_mode,
            d_kcal=d_kcal,
            d_p=d_p,
            rem=rem,
            rem_after_kcal=rem_after_kcal,
            rem_after_fat=rem_after_fat,
            half_kcal=half_kcal,
            pantry_names=pantry_names,
            is_late_night=is_late_night,
        )

    advice_html = _build_meal_check_feedback(
        dish=dish,
        advice_body=advice_body,
        verdict=verdict,
        mindful=mindful,
        rem=rem,
        d_kcal=d_kcal,
        d_p=d_p,
        d_f=d_f,
        d_c=d_c,
        caffeine_night_warn=caffeine_night_warn,
    )
    return {
        "ok": True,
        "dish": dish,
        "verdict": verdict,
        "coach_mode": coach_mode,
        "remaining_before": rem,
        "advice_html": advice_html,
    }
