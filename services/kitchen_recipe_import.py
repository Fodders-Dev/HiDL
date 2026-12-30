"""Импорт рецептов из фото (Vision LLM), URL (SSRF-безопасный JSON-LD/HTML) и текста HiDL."""

from __future__ import annotations

import asyncio
import base64
import html as html_lib
import ipaddress
import json
import re
import socket
import urllib.parse
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Tuple

import aiohttp

from services.kitchen_adapt_chef import _normalize_ai_recipe
from services.kitchen_cart import _COMMA_SEMI_SPLIT_RE, _LEADING_NUM_LIST_RE
from services.kitchen_matching import (
    _WS_RE,
    _normalize_unit,
    _parse_single_pantry_token,
)

if TYPE_CHECKING:
    from llm_client import LLMClient


def _hub():
    import services.kitchen_ai as _mod
    return _mod


_ISO_DURATION_RE = re.compile(r"^P(?:\d+D)?T?(?:(\d+)H)?(?:(\d+)M)?", re.IGNORECASE)
_ING_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[•\-\*—]+|\d+[.)])\s*")
_ING_TO_TASTE_RE = re.compile(r"^(.+?)\s*(?:[—–:-]|\s)\s*по\s+вкусу\.?$", re.IGNORECASE)
_ING_DASH_SEP_RE = re.compile(r"\s+[—–:]\s+")
_CRLF_SPLIT_RE = re.compile(r"[\r\n]+")
_FLOAT_PREFIX_RE = re.compile(r"(\d+(?:[.,]\d+)?)")
_JSONLD_SCRIPT_RE = re.compile(
    r"<script[^>]*type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
    re.DOTALL | re.IGNORECASE,
)
_HTML_NOISE_TAGS_RE = re.compile(
    r"<(?:script|style|noscript|svg)[^>]*>.*?</(?:script|style|noscript|svg)>",
    re.DOTALL | re.IGNORECASE,
)
_HTML_BLOCK_TAGS_RE = re.compile(
    r"<(?:br|p|div|li|tr|h[1-6]|section|article)[^>]*>",
    re.IGNORECASE,
)
_HTML_ANY_TAG_RE = re.compile(r"<[^>]+>")
_CAPTURED_RECIPE_PREFIX_RE = re.compile(
    r"^(?:запиши|сохрани|добавь)\s+(?:этот\s+)?рецепт\s*:?\s*",
    re.IGNORECASE,
)
_OFFLINE_RECIPE_TITLE_PREFIX_RE = re.compile(
    r"^(?:рецепт|название)\s*:\s*",
    re.IGNORECASE,
)
_OFFLINE_ING_HEADER_RE = re.compile(r"^(?:ингредиент\w*|понадобится|состав|продукты|ingredients?)\b")
_OFFLINE_STEP_HEADER_RE = re.compile(
    r"^(?:приготовлен\w*|шаг[иа]?|инструкц\w*|способ(?:\s+приготовления)?|steps?|directions?)\b"
)
_OFFLINE_SERVINGS_RE = re.compile(r"(\d+)\s*(?:порц|servings?)")
_OFFLINE_TIME_MIN_RE = re.compile(r"(\d+)\s*(?:мин|мин\.|м\b|minutes?|min\b)")
_OFFLINE_META_LINE_RE = re.compile(r"^(?:время|порц|кбжу|калор)")
_BULLET_START_RE = re.compile(r"^[•\-\*]")
_NUM_LIST_START_RE = re.compile(r"^\d+[.)]\s+")
_STEP_PREFIX_RE = re.compile(r"^(?:\d+[.)]|[•\-\*])\s*")
_URL_EXTRACT_RE = re.compile(r"(?:https?|ftp|file)://[^\s<>\"']+", re.IGNORECASE)

_RECIPE_IMPORT_SYSTEM_PROMPT = (
    "Ты извлекаешь один структурированный кулинарный рецепт из фото страницы книги/экрана, веб-страницы или текста. "
    "Ответь строго JSON-объектом вида: "
    "{\"title\": str, \"desc\": str, \"time_minutes\": int, \"base_servings\": int, "
    "\"tags\": [str], \"nutrition\": {\"kcal\": int, \"protein_g\": float, \"fat_g\": float, \"carbs_g\": float}|null, "
    "\"ingredients\": [{\"name\": str, \"qty\": float, \"unit\": str}], \"steps\": [str]}. "
    "Пиши на русском языке; теги выбирай из breakfast, lunch, dinner, snack, salad, fast, healthy, budget, "
    "и при отсутствии животных продуктов добавляй vegetarian и/или vegan."
)

_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")

_KITCHEN_UNIT_PAT = (
    r"ст\.?\s*л\.?|столов(?:ая|ые|ых)\s+ложк(?:а|и|ек)|tbsp|"
    r"ч\.?\s*л\.?|чайн(?:ая|ые|ых)\s+ложк(?:а|и|ек)|tsp|"
    r"стакан(?:а|ов)?|cup(?:s)?|"
    r"зубчик(?:а|ов)?|зуб\.?|"
    r"пучок|пучка|пучков|пуч\.?|"
    r"щепот(?:ка|ки|ок)|"
    r"кг|kg|г|гр|g|мл|ml|литр(?:а|ов)?|л|шт|штук(?:а|и)?|уп|пач(?:ка|ки|ек)?|бан(?:ка|ки|ок)?"
)
_ING_NUM_PAT = r"\d+(?:[.,]\d+|/\d+)?(?:\s*[-–]\s*\d+(?:[.,]\d+)?)?"
_ING_SEP_RE = re.compile(
    rf"^(.+?)\s*(?:[—–:-]|\s)\s*({_ING_NUM_PAT})\s*({_KITCHEN_UNIT_PAT})\.?$",
    re.IGNORECASE,
)
_ING_HEAD_RE = re.compile(
    rf"^({_ING_NUM_PAT})\s*({_KITCHEN_UNIT_PAT})\.?\s+(.+)$",
    re.IGNORECASE,
)


def _is_public_ip(ip_str: str) -> bool:
    clean = str(ip_str or "").strip().split("%", 1)[0]
    if not clean:
        return False
    try:
        ip = ipaddress.ip_address(clean)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET:
        return False
    return bool(
        ip.is_global
        and not (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        )
    )


async def _validate_public_url(url: str, *, resolve_fn=None) -> str:
    """Проверить URL на безопасность (разрешены только http/https на публичные IP)."""
    clean = (url or "").strip()
    if not clean:
        raise ValueError("unsafe_url")
    parsed = urllib.parse.urlparse(clean)
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise ValueError("unsafe_url")
    if not parsed.netloc or parsed.username is not None or parsed.password is not None:
        raise ValueError("unsafe_url")
    host = (parsed.hostname or "").strip().rstrip(".").lower()
    if not host or host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".arpa")):
        raise ValueError("unsafe_url")

    try:
        ipaddress.ip_address(host)
        is_literal_ip = True
    except ValueError:
        is_literal_ip = False

    if is_literal_ip:
        if not _is_public_ip(host):
            raise ValueError("unsafe_url")
        return parsed._replace(fragment="").geturl()

    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        if resolve_fn is not None:
            resolved = resolve_fn(host)
            if asyncio.iscoroutine(resolved):
                resolved = await resolved
        else:
            resolved = await asyncio.to_thread(socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM)
    except Exception as exc:
        raise ValueError("unsafe_url") from exc

    ips: List[str] = []
    for entry in resolved or []:
        if isinstance(entry, str):
            ips.append(entry)
        elif isinstance(entry, (tuple, list)) and len(entry) >= 5 and isinstance(entry[4], (tuple, list)):
            ips.append(str(entry[4][0]))
    if not ips or not all(_is_public_ip(ip_s) for ip_s in ips):
        raise ValueError("unsafe_url")
    return parsed._replace(fragment="").geturl()


async def _fetch_recipe_url_safe(
    url: str,
    *,
    timeout_sec: float = 10.0,
    max_bytes: int = 512 * 1024,
    resolve_fn=None,
) -> Tuple[str, str]:
    """Безопасно скачать текстовую/HTML-страницу с проверкой каждого редиректа от SSRF."""
    cur_url = await _validate_public_url(url, resolve_fn=resolve_fn)
    timeout = aiohttp.ClientTimeout(total=timeout_sec)
    headers = {
        "User-Agent": "HiDL-RecipeBot/1.0 (+https://hidl.fodders.ru)",
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,text/plain;q=0.8",
        "Accept-Language": "ru,en;q=0.8",
    }
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        for _ in range(4):
            cur_url = await _validate_public_url(cur_url, resolve_fn=resolve_fn)
            async with session.get(cur_url, allow_redirects=False) as resp:
                if resp.status in {301, 302, 303, 307, 308}:
                    loc = resp.headers.get("Location") or ""
                    if not loc:
                        raise RuntimeError("redirect_missing_location")
                    cur_url = urllib.parse.urljoin(cur_url, loc)
                    continue
                if resp.status != 200:
                    raise RuntimeError(f"http_{resp.status}")
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if ctype and not any(tok in ctype for tok in ("text/", "html", "json", "xml")):
                    raise RuntimeError("unsupported_content_type")
                raw_bytes = await resp.content.read(max_bytes)
                return raw_bytes.decode("utf-8", errors="replace"), cur_url
    raise RuntimeError("too_many_redirects")


def _parse_iso_duration_minutes(val: Any) -> Optional[int]:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        v = int(round(float(val)))
        return v if v > 0 else None
    s = str(val).strip()
    if not s:
        return None
    if s.isdigit():
        v = int(s)
        return v if v > 0 else None
    m = _ISO_DURATION_RE.match(s)
    if not m:
        return None
    hours = int(m.group(1) or 0)
    mins = int(m.group(2) or 0)
    total = hours * 60 + mins
    return total if total > 0 else None


def _parse_fraction_number(raw_num: str) -> Optional[float]:
    s = (raw_num or "").strip().replace(",", ".").replace("–", "-").replace("—", "-")
    if not s:
        return None
    if "-" in s and not s.startswith("-"):
        parts = [p for p in s.split("-") if p.strip()]
        if len(parts) == 2:
            s = parts[0]
    if "/" in s:
        parts = s.split("/", 1)
        try:
            den = float(parts[1])
            return round(float(parts[0]) / den, 2) if den > 0 else None
        except ValueError:
            return None
    try:
        val = float(s)
        return round(val, 2) if val > 0 else None
    except ValueError:
        return None


def _canonical_kitchen_unit(raw_unit: str) -> str:
    u = _WS_RE.sub(" ", (raw_unit or "").strip().lower()).rstrip(".")
    if not u:
        return "шт"
    if u in {"ст. л", "ст.л", "ст л", "tbsp"} or u.startswith("столов"):
        return "ст. л."
    if u in {"ч. л", "ч.л", "ч л", "tsp"} or u.startswith("чайн"):
        return "ч. л."
    if u.startswith("стакан") or u.startswith("cup"):
        return "стакан"
    if u.startswith("зуб"):
        return "зубч."
    if u.startswith("пуч"):
        return "пучок"
    if u.startswith("щепот"):
        return "щепотка"
    return _normalize_unit(u)


def _parse_recipe_ingredient_line(line: str) -> Optional[Dict[str, Any]]:
    raw = html_lib.unescape(str(line or ""))
    for ch, rep in (("½", "0.5"), ("¼", "0.25"), ("¾", "0.75"), ("⅓", "0.33"), ("⅔", "0.67")):
        raw = raw.replace(ch, rep)
    raw = _ING_BULLET_PREFIX_RE.sub("", raw.strip())
    raw = _WS_RE.sub(" ", raw).strip(" \t,;")
    if not raw:
        return None

    m_taste = _ING_TO_TASTE_RE.match(raw)
    if m_taste:
        name = m_taste.group(1).strip(" :-—")
        if name:
            return {"name": name[:1].upper() + name[1:], "qty": 1.0, "unit": "по вкусу"}

    m_sep = _ING_SEP_RE.match(raw)
    if m_sep:
        name = m_sep.group(1).strip(" :-—")
        qty = _parse_fraction_number(m_sep.group(2)) or 1.0
        unit = _canonical_kitchen_unit(m_sep.group(3))
        if name:
            return {"name": name[:1].upper() + name[1:], "qty": qty, "unit": unit}

    m_head = _ING_HEAD_RE.match(raw)
    if m_head:
        qty = _parse_fraction_number(m_head.group(1)) or 1.0
        unit = _canonical_kitchen_unit(m_head.group(2))
        name = m_head.group(3).strip(" :-—")
        if name:
            return {"name": name[:1].upper() + name[1:], "qty": qty, "unit": unit}

    norm_for_pantry = _ING_DASH_SEP_RE.sub(" ", raw)
    pantry_parsed = _parse_single_pantry_token(norm_for_pantry)
    if pantry_parsed:
        return {
            "name": pantry_parsed["name"],
            "qty": round(float(pantry_parsed["amount"]), 2),
            "unit": pantry_parsed["unit"],
        }

    return {"name": raw[:1].upper() + raw[1:], "qty": 1.0, "unit": "шт"}


def _iter_jsonld_nodes(obj: Any) -> Iterable[Dict[str, Any]]:
    if isinstance(obj, dict):
        yield obj
        graph = obj.get("@graph")
        if isinstance(graph, list):
            for node in graph:
                yield from _iter_jsonld_nodes(node)
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_jsonld_nodes(item)


def _extract_jsonld_steps(raw_instructions: Any) -> List[str]:
    steps: List[str] = []
    if isinstance(raw_instructions, str):
        for part in _CRLF_SPLIT_RE.split(html_lib.unescape(raw_instructions)):
            clean = _LEADING_NUM_LIST_RE.sub("", part.strip())
            if clean:
                steps.append(clean)
        return steps
    if isinstance(raw_instructions, dict):
        if raw_instructions.get("itemListElement"):
            return _extract_jsonld_steps(raw_instructions["itemListElement"])
        txt = html_lib.unescape(str(raw_instructions.get("text") or raw_instructions.get("name") or "").strip())
        if txt:
            steps.append(_WS_RE.sub(" ", txt))
        return steps
    if isinstance(raw_instructions, list):
        for item in raw_instructions:
            steps.extend(_extract_jsonld_steps(item))
    return steps


def _extract_float_prefix(val: Any) -> Optional[float]:
    if val is None:
        return None
    m = _FLOAT_PREFIX_RE.search(str(val))
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", "."))
    except ValueError:
        return None


def _extract_jsonld_recipe(html_text: str) -> Optional[Dict[str, Any]]:
    """Извлечь Schema.org JSON-LD Recipe из HTML страницы."""
    scripts = _JSONLD_SCRIPT_RE.findall(html_text or "")
    for raw_json in scripts:
        raw_clean = raw_json.strip()
        if not raw_clean:
            continue
        try:
            payload = json.loads(raw_clean)
        except Exception:
            continue
        for node in _iter_jsonld_nodes(payload):
            raw_type = node.get("@type")
            types = [raw_type] if isinstance(raw_type, str) else (raw_type if isinstance(raw_type, list) else [])
            if not any(str(t).split("/")[-1].lower() == "recipe" for t in types):
                continue

            title = html_lib.unescape(str(node.get("name") or "").strip())
            desc = html_lib.unescape(str(node.get("description") or "").strip())
            raw_ings = node.get("recipeIngredient") or node.get("ingredients") or []
            if isinstance(raw_ings, str):
                raw_ings = [ln.strip() for ln in raw_ings.splitlines() if ln.strip()]
            ingredients = [
                parsed
                for parsed in (_parse_recipe_ingredient_line(str(i)) for i in raw_ings)
                if parsed is not None
            ]
            steps = _extract_jsonld_steps(node.get("recipeInstructions"))
            if not title or not ingredients or not steps:
                continue

            t_min = _parse_iso_duration_minutes(node.get("totalTime"))
            if t_min is None:
                prep_m = _parse_iso_duration_minutes(node.get("prepTime")) or 0
                cook_m = _parse_iso_duration_minutes(node.get("cookTime")) or 0
                t_min = (prep_m + cook_m) or 25

            yield_val = node.get("recipeYield")
            if isinstance(yield_val, list) and yield_val:
                yield_val = yield_val[0]
            serv_num = _extract_float_prefix(yield_val)
            servings = max(1, min(8, int(round(serv_num)))) if serv_num else 2

            nutr_raw = node.get("nutrition") if isinstance(node.get("nutrition"), dict) else None
            nutrition: Optional[Dict[str, Any]] = None
            if nutr_raw:
                kcal = _extract_float_prefix(nutr_raw.get("calories"))
                prot = _extract_float_prefix(nutr_raw.get("proteinContent"))
                fat = _extract_float_prefix(nutr_raw.get("fatContent"))
                carbs = _extract_float_prefix(nutr_raw.get("carbohydrateContent"))
                if kcal is not None and kcal > 0:
                    nutrition = {
                        "kcal": int(round(kcal)),
                        "protein_g": round(prot or 0.0, 1),
                        "fat_g": round(fat or 0.0, 1),
                        "carbs_g": round(carbs or 0.0, 1),
                    }

            tags: List[str] = []
            for key in ("recipeCategory", "keywords", "suitableForDiet"):
                val = node.get(key)
                if isinstance(val, str):
                    tags.extend(p.strip().lower() for p in _COMMA_SEMI_SPLIT_RE.split(val) if p.strip())
                elif isinstance(val, list):
                    tags.extend(str(p).strip().lower() for p in val if str(p).strip())

            return {
                "title": title,
                "desc": desc[:240],
                "time_minutes": t_min,
                "base_servings": servings,
                "tags": tags[:10],
                "nutrition": nutrition,
                "ingredients": ingredients,
                "steps": steps,
            }
    return None


def _html_to_plain_text(html_text: str, max_chars: int = 8000) -> str:
    cleaned = _HTML_NOISE_TAGS_RE.sub(" ", html_text or "")
    cleaned = _HTML_BLOCK_TAGS_RE.sub("\n", cleaned)
    cleaned = _HTML_ANY_TAG_RE.sub(" ", cleaned)
    cleaned = html_lib.unescape(cleaned)
    lines = [_WS_RE.sub(" ", ln).strip() for ln in cleaned.splitlines()]
    text = "\n".join(ln for ln in lines if ln)
    return text[:max_chars]


def parse_recipe_ingredients_text(raw_text: str) -> List[Dict[str, Any]]:
    """Разобрать список ингредиентов рецепта (по строкам или через ';') в структурированный массив."""
    raw = str(raw_text or "").strip()
    if not raw:
        return []
    lines = [_WS_RE.sub(" ", ln).strip() for ln in raw.splitlines() if ln.strip()]
    if len(lines) == 1 and ";" in lines[0]:
        lines = [p.strip() for p in lines[0].split(";") if p.strip()]
    out: List[Dict[str, Any]] = []
    for item in lines:
        parsed = _parse_recipe_ingredient_line(item)
        if parsed:
            out.append(parsed)
    return out


def _clean_captured_recipe_text(raw_text: str) -> str:
    txt = (raw_text or "").strip()
    txt = _CAPTURED_RECIPE_PREFIX_RE.sub("", txt).strip()
    if len(txt) >= 2 and (
        (txt[0] == '"' and txt[-1] == '"')
        or (txt[0] == "«" and txt[-1] == "»")
        or (txt[0] == "'" and txt[-1] == "'")
    ):
        txt = txt[1:-1].strip()
    else:
        txt = txt.lstrip('"«').rstrip('"»').strip()
    return txt


def _normalize_offline_recipe_title(raw_title: str) -> tuple[str, str]:
    clean = _OFFLINE_RECIPE_TITLE_PREFIX_RE.sub("", raw_title).strip(" «»\"")
    extra_desc = ""
    if ":" in clean and len(clean) > 45:
        head, tail = [p.strip() for p in clean.split(":", 1)]
        if len(head) >= 8 and tail:
            clean = head
            extra_desc = tail[:1].upper() + tail[1:]
    letters = [ch for ch in clean if ch.isalpha()]
    if letters and sum(1 for ch in letters if ch.isupper()) >= max(4, int(len(letters) * 0.75)):
        clean = clean[:1].upper() + clean[1:].lower()
    return clean, extra_desc


def _parse_recipe_text_offline(raw_text: str) -> Optional[Dict[str, Any]]:
    """Разобрать структурированный или полуструктурированный текст рецепта без LLM."""
    cleaned_raw = _clean_captured_recipe_text(raw_text)
    lines = [_WS_RE.sub(" ", ln).strip() for ln in cleaned_raw.splitlines() if ln.strip()]
    if len(lines) < 3:
        return None

    title = ""
    desc_parts: List[str] = []
    time_minutes = 20
    time_found = False
    servings = 2
    servings_found = False
    ingredients_raw: List[str] = []
    steps_raw: List[str] = []

    section = "head"
    for ln in lines:
        low = ln.casefold().rstrip(":").strip()
        if _OFFLINE_ING_HEADER_RE.match(low):
            section = "ingredients"
            m_serv = _OFFLINE_SERVINGS_RE.search(low)
            if m_serv:
                servings = max(1, min(8, int(m_serv.group(1))))
                servings_found = True
            tail = ln.split(":", 1)[1].strip() if ":" in ln else ""
            if tail:
                ingredients_raw.extend(p.strip() for p in _COMMA_SEMI_SPLIT_RE.split(tail) if p.strip())
            continue
        if _OFFLINE_STEP_HEADER_RE.match(low):
            section = "steps"
            tail = ln.split(":", 1)[1].strip() if ":" in ln else ""
            if tail:
                steps_raw.append(tail)
            continue

        if section == "head":
            m_time = _OFFLINE_TIME_MIN_RE.search(low)
            if m_time and not time_found:
                time_minutes = max(5, min(180, int(m_time.group(1))))
                time_found = True
            m_serv = _OFFLINE_SERVINGS_RE.search(low)
            if m_serv and not servings_found:
                servings = max(1, min(8, int(m_serv.group(1))))
                servings_found = True
            if not title and not _OFFLINE_META_LINE_RE.match(low):
                title, sub_desc = _normalize_offline_recipe_title(ln)
                if sub_desc:
                    desc_parts.append(sub_desc)
                continue
            if _BULLET_START_RE.match(ln):
                section = "ingredients"
                ingredients_raw.append(ln)
            elif _NUM_LIST_START_RE.match(ln):
                section = "steps"
                steps_raw.append(_NUM_LIST_START_RE.sub("", ln).strip())
            elif not _OFFLINE_META_LINE_RE.match(low):
                desc_parts.append(ln)
        elif section == "ingredients":
            if _NUM_LIST_START_RE.match(ln) and len(ln) > 25:
                section = "steps"
                steps_raw.append(_NUM_LIST_START_RE.sub("", ln).strip())
            else:
                ingredients_raw.append(ln)
        elif section == "steps":
            clean_step = _STEP_PREFIX_RE.sub("", ln).strip()
            if clean_step:
                steps_raw.append(clean_step)

    if not title or not ingredients_raw or not steps_raw:
        return None

    ingredients = [
        ing for ing in (_parse_recipe_ingredient_line(item) for item in ingredients_raw) if ing is not None
    ]
    if not ingredients:
        return None
    return {
        "title": title,
        "desc": " ".join(desc_parts)[:240],
        "time_minutes": time_minutes,
        "base_servings": servings,
        "tags": [],
        "ingredients": ingredients,
        "steps": steps_raw,
    }


async def _parse_recipe_from_image(
    *,
    image_bytes: bytes,
    image_mime: str,
    clean_text: str,
    profile: str,
    client: LLMClient,
) -> Dict[str, Any]:
    if not client.is_configured():
        return {
            "ok": False,
            "recipe": None,
            "source": "photo_import",
            "source_label": "Импорт с фото",
            "used_llm": False,
            "error": "llm_not_configured",
        }
    b64 = base64.b64encode(image_bytes).decode("ascii")
    data_url = f"data:{image_mime};base64,{b64}"
    prompt = "Извлеки рецепт с этого фото (ингредиенты с граммовками и пошаговое приготовление)."
    if clean_text:
        prompt += f"\nПодпись пользователя: {clean_text}"
    res = await client.complete_json(
        _RECIPE_IMPORT_SYSTEM_PROMPT,
        prompt,
        temperature=0.1,
        max_tokens=1800,
        image_data_urls=[data_url],
    )
    recipe = (
        _normalize_ai_recipe(res.data, profile=profile, eff_slot="lunch", source="photo_import")
        if res.ok and isinstance(res.data, dict)
        else None
    )
    return {
        "ok": recipe is not None,
        "recipe": recipe,
        "source": "photo_import",
        "source_label": "Импорт с фото",
        "used_llm": True,
        "error": None if recipe else (res.error or "vision_parse_failed"),
    }


async def _parse_recipe_from_url(
    target_url: str,
    *,
    profile: str,
    client: LLMClient,
    fetch_url_fn=None,
) -> Dict[str, Any]:
    parsed_u = urllib.parse.urlparse(target_url)
    host_lbl = (parsed_u.hostname or "").strip()
    source_label = f"Сайт: {host_lbl}" if host_lbl else "Импорт по ссылке"
    try:
        if fetch_url_fn is not None:
            if (parsed_u.scheme or "").lower() not in {"http", "https"}:
                raise ValueError("unsafe_url")
            fetched = fetch_url_fn(target_url)
            if asyncio.iscoroutine(fetched):
                fetched = await fetched
            if isinstance(fetched, tuple):
                page_html, final_url = str(fetched[0] or ""), str(fetched[1] or target_url)
            else:
                page_html, final_url = str(fetched or ""), target_url
        else:
            page_html, final_url = await _fetch_recipe_url_safe(target_url)
    except ValueError:
        return {
            "ok": False,
            "recipe": None,
            "source": "url_import",
            "source_label": source_label,
            "used_llm": False,
            "error": "unsafe_url",
        }
    except Exception:
        return {
            "ok": False,
            "recipe": None,
            "source": "url_import",
            "source_label": source_label,
            "used_llm": False,
            "error": "fetch_failed",
        }

    final_host = (urllib.parse.urlparse(final_url).hostname or "").strip()
    if final_host:
        source_label = f"Сайт: {final_host}"

    jsonld_raw = _extract_jsonld_recipe(page_html)
    if jsonld_raw:
        norm = _normalize_ai_recipe(jsonld_raw, profile=profile, eff_slot="lunch", source="url_import")
        if norm:
            return {
                "ok": True,
                "recipe": norm,
                "source": "url_import",
                "source_label": source_label,
                "used_llm": False,
                "error": None,
            }

    plain = _html_to_plain_text(page_html)
    if plain and client.is_configured():
        res = await client.complete_json(
            _RECIPE_IMPORT_SYSTEM_PROMPT,
            f"Извлеки один рецепт с веб-страницы ({final_url}):\n\n{plain}",
            temperature=0.1,
            max_tokens=1800,
        )
        if res.ok and isinstance(res.data, dict):
            norm = _normalize_ai_recipe(res.data, profile=profile, eff_slot="lunch", source="url_import")
            if norm:
                return {
                    "ok": True,
                    "recipe": norm,
                    "source": "url_import",
                    "source_label": source_label,
                    "used_llm": True,
                    "error": None,
                }

    offline_raw = _parse_recipe_text_offline(plain or page_html)
    norm_off = (
        _normalize_ai_recipe(offline_raw, profile=profile, eff_slot="lunch", source="url_import")
        if offline_raw
        else None
    )
    return {
        "ok": norm_off is not None,
        "recipe": norm_off,
        "source": "url_import",
        "source_label": source_label,
        "used_llm": False,
        "error": None if norm_off else "recipe_not_found",
    }


async def _parse_recipe_from_text(
    clean_text: str,
    *,
    profile: str,
    client: LLMClient,
) -> Dict[str, Any]:
    if not clean_text:
        return {
            "ok": False,
            "recipe": None,
            "source": "text_import",
            "source_label": "Импорт текстом",
            "used_llm": False,
            "error": "empty_input",
        }

    if client.is_configured():
        res = await client.complete_json(
            _RECIPE_IMPORT_SYSTEM_PROMPT,
            f"Извлеки структурированный рецепт из этого текста:\n\n{clean_text}",
            temperature=0.1,
            max_tokens=1800,
        )
        if res.ok and isinstance(res.data, dict):
            norm = _normalize_ai_recipe(res.data, profile=profile, eff_slot="lunch", source="text_import")
            if norm:
                return {
                    "ok": True,
                    "recipe": norm,
                    "source": "text_import",
                    "source_label": "Импорт текстом",
                    "used_llm": True,
                    "error": None,
                }

    offline_raw = _parse_recipe_text_offline(clean_text)
    norm_off = (
        _normalize_ai_recipe(offline_raw, profile=profile, eff_slot="lunch", source="text_import")
        if offline_raw
        else None
    )
    return {
        "ok": norm_off is not None,
        "recipe": norm_off,
        "source": "text_import",
        "source_label": "Импорт текстом",
        "used_llm": False,
        "error": None if norm_off else "recipe_not_found",
    }


async def parse_recipe_from_input(
    raw_text: str = "",
    *,
    image_bytes: Optional[bytes] = None,
    image_mime: str = "image/jpeg",
    url: str = "",
    profile: str = "omnivore",
    llm_client_instance: Optional[LLMClient] = None,
    fetch_url_fn=None,
) -> Dict[str, Any]:
    """Импортировать рецепт из фото (Vision LLM), ссылки (JSON-LD/HTML) или текста."""
    clean_text = (raw_text or "").strip()
    client = llm_client_instance or _hub().default_llm_client

    if image_bytes:
        return await _parse_recipe_from_image(
            image_bytes=image_bytes,
            image_mime=image_mime,
            clean_text=clean_text,
            profile=profile,
            client=client,
        )

    target_url = (url or "").strip()
    if not target_url and clean_text:
        m_url = _URL_EXTRACT_RE.search(clean_text)
        if m_url:
            target_url = m_url.group(0).rstrip(".,);")

    if target_url:
        return await _parse_recipe_from_url(
            target_url,
            profile=profile,
            client=client,
            fetch_url_fn=fetch_url_fn,
        )

    return await _parse_recipe_from_text(clean_text, profile=profile, client=client)
