"""Разбор корзин и чеков магазина (текст/фото) и пакетный импорт в холодильник HiDL."""

from __future__ import annotations

import base64
import datetime
import re
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Set

from services.kitchen_matching import (
    SHOPPING_EXPORT_CATEGORIES,
    _WS_RE,
    _guess_pantry_category,
    _merge_missing_items,
    _normalize_unit,
    _parse_single_pantry_token,
    ingredients_match,
)
from utils.pantry import format_quantity
from utils.rows import rows_to_dicts

if TYPE_CHECKING:
    from llm_client import LLMClient


def _hub():
    import services.kitchen_ai as _mod
    return _mod


_PRICE_CURRENCY_RE = re.compile(
    r"(\d[\d\s]{0,12}(?:[.,]\d{1,2})?)\s*(?:₽|руб\.?|р\.?)\b",
    re.IGNORECASE,
)
_PRICE_NUM_RE = re.compile(r"(\d[\d\s]{0,12}(?:[.,]\d{1,2})?)")
_LEADING_NUM_LIST_RE = re.compile(r"^\s*\d+[.)]\s*")
_COMMA_SEMI_SPLIT_RE = re.compile(r"[,;]+")
_CART_TOTAL_LINE_RE = re.compile(r"^(?:итого|всего|к\s+оплате|сумма\s+заказа|оплата)\b")
_CART_SKIP_LINE_RE = re.compile(r"^(?:доставка|скидка|промокод|списано|бонус|пакет|перекр[её]сток)\b")
_CART_PRICE_TAIL_RE = re.compile(
    r"(?:\s*[—–-]\s*)?\d[\d\s]*(?:[.,]\d{1,2})?\s*(?:₽|руб\.?|р\.?)\.?\s*$",
    re.IGNORECASE,
)
_CART_MULT_TAIL_RE = re.compile(r"\s+(?:×|x|х|\*)\s*(\d+)\s*(?:шт\.?)?$", re.IGNORECASE)

_CART_PARSE_SYSTEM_PROMPT = (
    "Ты извлекаешь список купленных продуктов из скриншота корзины/чека магазина или текстового списка. "
    "Ответь строго JSON-объектом вида: "
    "{\"store\": str, \"total_amount\": number|null, "
    "\"items\": [{\"name\": str, \"amount\": number, \"unit\": \"g\"|\"kg\"|\"ml\"|\"l\"|\"шт\", \"category\": str}]}. "
    "Игнорируй плату за доставку, пакеты, скидки и служебные подписи; объединяй множитель (например 300 г x 2 -> 600 g)."
)


def _normalize_cart_item(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    name = _WS_RE.sub(" ", str(raw.get("name") or "").strip())
    if not name:
        return None
    name_clean = name[:1].upper() + name[1:]
    raw_amt = raw.get("amount") if raw.get("amount") is not None else raw.get("quantity")
    try:
        amount = float(raw_amt) if raw_amt is not None else 1.0
    except (TypeError, ValueError):
        amount = 1.0
    if amount <= 0:
        amount = 1.0
    unit = _normalize_unit(str(raw.get("unit") or "шт"))
    category = str(raw.get("category") or "").strip() or _guess_pantry_category(name_clean)
    expires_at = str(raw.get("expires_at") or "").strip() or None
    return {
        "name": name_clean,
        "amount": round(amount, 2),
        "unit": unit,
        "category": category,
        "expires_at": expires_at,
    }


def _extract_price_number(text: str) -> Optional[float]:
    m = _PRICE_CURRENCY_RE.search(text)
    if not m:
        m = _PRICE_NUM_RE.search(text)
    if not m:
        return None
    num_str = _WS_RE.sub("", m.group(1)).replace(",", ".")
    try:
        val = float(num_str)
        return round(val, 2) if val > 0 else None
    except ValueError:
        return None


def _parse_cart_text_offline(raw_text: str) -> Dict[str, Any]:
    raw = (raw_text or "").strip()
    if not raw:
        return {"items": [], "total_amount": None, "store": ""}

    total_amount: Optional[float] = None
    store = "Перекрёсток" if "перекр" in raw.casefold() else ""
    lines = [_LEADING_NUM_LIST_RE.sub("", ln.strip()) for ln in raw.splitlines() if ln.strip()]
    if len(lines) == 1 and ("," in lines[0] or ";" in lines[0]):
        lines = [part.strip() for part in _COMMA_SEMI_SPLIT_RE.split(lines[0]) if part.strip()]

    items: List[Dict[str, Any]] = []
    for ln in lines:
        low = ln.casefold()
        if _CART_TOTAL_LINE_RE.match(low):
            extracted = _extract_price_number(ln)
            if extracted is not None:
                total_amount = extracted
            continue
        if _CART_SKIP_LINE_RE.match(low):
            continue

        cleaned = _CART_PRICE_TAIL_RE.sub("", ln).strip()
        mult = 1
        m_mult = _CART_MULT_TAIL_RE.search(cleaned)
        if m_mult:
            mult = max(1, min(50, int(m_mult.group(1))))
            cleaned = cleaned[: m_mult.start()].strip()

        parsed = _parse_single_pantry_token(cleaned)
        if parsed:
            if mult > 1:
                parsed["amount"] = round(float(parsed["amount"]) * mult, 2)
            norm = _normalize_cart_item(parsed)
            if norm:
                items.append(norm)

    return {"items": items, "total_amount": total_amount, "store": store}


async def parse_cart_input(
    raw_text: str = "",
    *,
    image_bytes: Optional[bytes] = None,
    image_mime: str = "image/jpeg",
    llm_client_instance: Optional[LLMClient] = None,
) -> Dict[str, Any]:
    """Разобрать корзину/чек из текста или фото через LLM (с оффлайн-fallback для текста)."""
    clean_text = (raw_text or "").strip()
    client = llm_client_instance or _hub().default_llm_client

    if image_bytes:
        if not client.is_configured():
            return {
                "ok": False,
                "items": [],
                "total_amount": None,
                "store": "",
                "used_llm": False,
                "error": "llm_not_configured",
            }
        b64 = base64.b64encode(image_bytes).decode("ascii")
        data_url = f"data:{image_mime};base64,{b64}"
        prompt = "Разбери продукты и итоговую сумму с этого скриншота корзины/чека."
        if clean_text:
            prompt += f"\nПодпись пользователя: {clean_text}"
        res = await client.complete_json(
            _CART_PARSE_SYSTEM_PROMPT,
            prompt,
            temperature=0.1,
            max_tokens=1600,
            image_data_urls=[data_url],
        )
        if not res.ok or not isinstance(res.data, dict):
            return {
                "ok": False,
                "items": [],
                "total_amount": None,
                "store": "",
                "used_llm": True,
                "error": res.error or "vision_parse_failed",
            }
        items = [x for x in (_normalize_cart_item(r) for r in (res.data.get("items") or [])) if x]
        total_raw = res.data.get("total_amount")
        try:
            total_amt = round(float(total_raw), 2) if total_raw is not None and float(total_raw) > 0 else None
        except (TypeError, ValueError):
            total_amt = None
        return {
            "ok": bool(items),
            "items": items,
            "total_amount": total_amt,
            "store": str(res.data.get("store") or "").strip(),
            "used_llm": True,
            "error": None if items else "no_items_found",
        }

    if not clean_text:
        return {"ok": False, "items": [], "total_amount": None, "store": "", "used_llm": False, "error": "empty_input"}

    if client.is_configured():
        res = await client.complete_json(
            _CART_PARSE_SYSTEM_PROMPT,
            f"Разбери корзину/чек/список продуктов:\n{clean_text}",
            temperature=0.1,
            max_tokens=1600,
        )
        if res.ok and isinstance(res.data, dict):
            items = [x for x in (_normalize_cart_item(r) for r in (res.data.get("items") or [])) if x]
            if items:
                total_raw = res.data.get("total_amount")
                try:
                    total_amt = round(float(total_raw), 2) if total_raw is not None and float(total_raw) > 0 else None
                except (TypeError, ValueError):
                    total_amt = None
                return {
                    "ok": True,
                    "items": items,
                    "total_amount": total_amt,
                    "store": str(res.data.get("store") or "").strip(),
                    "used_llm": True,
                    "error": None,
                }

    offline = _parse_cart_text_offline(clean_text)
    return {
        "ok": bool(offline["items"]),
        "items": offline["items"],
        "total_amount": offline["total_amount"],
        "store": offline["store"],
        "used_llm": False,
        "error": None if offline["items"] else "no_items_found",
    }


async def import_cart_items(
    db,
    user: Dict[str, Any],
    items: List[Dict[str, Any]],
    *,
    total_amount: Optional[float] = None,
    expense_category: str = "продукты",
    expense_scope: str = "personal",
    sync_shopping: bool = True,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Пакетно добавить корзину продуктов в холодильник, вычеркнуть покупки и опционально записать трату."""
    _ = now_utc
    mod = _hub()
    user_id = int(user["id"])
    added: List[Dict[str, Any]] = []
    synced_shopping: List[str] = []
    shop_rows = (
        rows_to_dicts(await mod.repo.list_shopping_items(db, user_id, scope="household"))
        if sync_shopping
        else []
    )
    removed_shop_ids: Set[int] = set()

    for raw in items or []:
        norm = _normalize_cart_item(raw)
        if not norm:
            continue
        pid = await mod.repo.upsert_pantry_item_merged(
            db,
            user_id,
            norm["name"],
            norm["amount"],
            norm["unit"],
            norm["expires_at"],
            norm["category"],
        )
        added.append({**norm, "id": pid})
        if sync_shopping:
            synced = await mod.repo.find_and_delete_shopping_item_by_name(
                db, user_id, norm["name"], scope="household"
            )
            if synced and synced.get("item_name"):
                synced_shopping.append(str(synced["item_name"]))
                if synced.get("id") is not None:
                    removed_shop_ids.add(int(synced["id"]))
            else:
                matched_shop = next(
                    (
                        s
                        for s in shop_rows
                        if int(s["id"]) not in removed_shop_ids
                        and not s.get("is_bought")
                        and ingredients_match(norm["name"], str(s.get("item_name") or ""))
                    ),
                    None,
                )
                if matched_shop:
                    await mod.repo.delete_shopping_item(db, user_id, int(matched_shop["id"]), scope="household")
                    removed_shop_ids.add(int(matched_shop["id"]))
                    synced_shopping.append(str(matched_shop["item_name"]))

    expense_id: Optional[int] = None
    recorded_total: Optional[float] = None
    if total_amount is not None:
        try:
            amt = float(total_amount)
        except (TypeError, ValueError):
            amt = 0.0
        if amt > 0:
            recorded_total = round(amt, 2)
            cat = str(expense_category or "продукты").strip() or "продукты"
            eff_scope = "household" if expense_scope == "household" else "personal"
            expense_id = await mod.repo.add_expense(db, user_id, recorded_total, cat, scope=eff_scope)

    return {
        "ok": True,
        "added_count": len(added),
        "added": added,
        "synced_shopping": synced_shopping,
        "expense_id": expense_id,
        "total_amount": recorded_total,
    }


def build_shopping_export(
    items: Iterable[Dict[str, Any]],
    *,
    header: str = "",
    preserve_explicit: bool = False,
) -> Dict[str, Any]:
    """Сгруппировать продукты по отделам и сформировать текст для копирования/доставки."""
    merged = _merge_missing_items(items, preserve_staples=preserve_explicit)
    buckets: Dict[str, List[Dict[str, Any]]] = {key: [] for key, _ in SHOPPING_EXPORT_CATEGORIES}
    for item in merged:
        cat = _guess_pantry_category(item["name"])
        buckets.setdefault(cat, []).append(
            {
                "name": item["name"],
                "qty": item["qty"],
                "unit": item["unit"],
                "quantity_text": format_quantity(item["qty"], item["unit"]),
            }
        )

    groups: List[Dict[str, Any]] = []
    text_blocks: List[str] = []
    clean_header = (header or "").strip()
    if clean_header:
        text_blocks.append(clean_header)

    for cat_key, label in SHOPPING_EXPORT_CATEGORIES:
        cat_items = buckets.get(cat_key) or []
        if not cat_items:
            continue
        cat_items.sort(key=lambda it: it["name"].casefold())
        groups.append({"category": cat_key, "label": label, "items": cat_items})
        section_lines = [label]
        for it in cat_items:
            section_lines.append(f"- {it['name']} — {it['quantity_text']}")
        text_blocks.append("\n".join(section_lines))

    return {
        "total_items": len(merged),
        "groups": groups,
        "plain_text": "\n\n".join(text_blocks).strip(),
    }


async def build_meal_plan_shopping_export(
    db,
    user: Dict[str, Any],
    plan_rows: List[Dict[str, Any]],
    *,
    include_active_shopping: bool = False,
) -> Dict[str, Any]:
    """Сформировать категоризированный список продуктов для меню на 3–4 дня."""
    mod = _hub()
    user_id = int(user["id"])
    local_today = mod.local_date_str(mod.utc_now(), user.get("timezone") or "UTC")
    missing = await mod.compute_meal_plan_missing_shopping(db, user, plan_rows, local_today=local_today)
    combined: List[Dict[str, Any]] = list(missing)
    if include_active_shopping:
        shop_rows = [
            r for r in rows_to_dicts(await mod.repo.list_shopping_items(db, user_id, scope="household"))
            if not r.get("is_bought")
        ]
        for row in shop_rows:
            name = str(row.get("item_name") or "").strip()
            if not name:
                continue
            combined.append(
                {
                    "name": name,
                    "qty": float(row.get("quantity") or 1.0),
                    "unit": str(row.get("unit") or "шт"),
                }
            )
    header = (
        "Список покупок (меню + общий список)"
        if include_active_shopping
        else "Список покупок под меню на 3–4 дня"
    )
    export = build_shopping_export(
        combined,
        header=header,
        preserve_explicit=include_active_shopping,
    )
    return {
        **export,
        "missing_count": len(missing),
        "include_active_shopping": include_active_shopping,
    }
