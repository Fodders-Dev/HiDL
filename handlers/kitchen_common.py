from __future__ import annotations

import datetime
import re
import time
from html import escape as _html_escape
from typing import Any, Dict, List, Optional, Tuple

from aiogram import types
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from keyboards.common import food_menu_keyboard
from services import kitchen_ai
from utils.pantry import format_quantity


def _hub():
    import handlers.kitchen as _mod

    return _mod


RECIPES_FILE = str(kitchen_ai.RECIPES_FILE)

_PARENS_BLOCK_RE = re.compile(r"\([^)]*\)")
_WS_RE = re.compile(r"\s+")
_AMT_HEAD_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(.*)$")
_UNIT_KG_RE = re.compile(r"(?:^|\b|\d)(?:кг|kg)\b")
_UNIT_ML_RE = re.compile(r"(?:^|\b|\d)(?:мл|ml)\b")
_UNIT_G_RE = re.compile(r"(?:^|\b|\d)(?:г|гр|gram|grams)\b")
_UNIT_L_RE = re.compile(r"(?:^|\b|\d)(?:л|литр\w*|l)\b")
_EXPIRES_DM_RE = re.compile(r"(\d{1,2})\.(\d{1,2})")
_DIGITS_RE = re.compile(r"(\d+)")
_STEP_PREFIX_RE = re.compile(r"^(?:\d+[.)]|[•\-\*])\s*")

DIET_TAGS = kitchen_ai.DIET_TAGS

RECIPE_CATEGORIES = [
    ("all", "📚 Все"),
    ("mine", "⭐ Мои рецепты"),
    ("breakfast", "🥣 Завтрак"),
    ("lunch", "🍲 Обед"),
    ("dinner", "🍽 Ужин"),
    ("snack", "🥪 Перекус"),
    ("salad", "🥗 Салаты"),
    ("fast", "⚡ Быстро до 15 мин"),
    ("budget", "💸 Бюджетно"),
    ("comfort_food", "🧡 Комфорт"),
    ("healthy", "🫶 Полезно"),
]


# --- STATES ---
class PantryAddState(StatesGroup):
    name = State()
    amount = State()
    expiry = State()
    category = State()


class PantryBulkState(StatesGroup):
    text = State()


class CartImportState(StatesGroup):
    waiting_input = State()
    confirm = State()


class PantryEditState(StatesGroup):
    amount = State()
    expiry = State()


class ShoppingAddState(StatesGroup):
    name = State()
    amount = State()


class CookingState(StatesGroup):
    recipe_id = State()
    servings = State()
    confirm = State()


class FridgeExpiryState(StatesGroup):
    waiting_date = State()


class RecipeImportState(StatesGroup):
    waiting_input = State()
    confirm = State()


class RecipeEditState(StatesGroup):
    waiting_input = State()


_ADAPTED_RECIPES: Dict[Tuple[int, str], Tuple[float, Dict[str, Any]]] = {}
_ADAPTED_TTL_SEC = 7200.0
_ADAPTED_MAX_ITEMS = 200


def _prune_adapted_recipes(now_ts: float) -> None:
    expired = [k for k, (ts, _) in _ADAPTED_RECIPES.items() if (now_ts - ts) > _ADAPTED_TTL_SEC]
    for k in expired:
        _ADAPTED_RECIPES.pop(k, None)
    if len(_ADAPTED_RECIPES) > _ADAPTED_MAX_ITEMS:
        oldest = sorted(_ADAPTED_RECIPES.items(), key=lambda item: item[1][0])
        for k, _ in oldest[: len(_ADAPTED_RECIPES) - _ADAPTED_MAX_ITEMS]:
            _ADAPTED_RECIPES.pop(k, None)


def _store_adapted_recipe(user_id: int, aid: str, data: Dict[str, Any]) -> None:
    now_ts = time.monotonic()
    _prune_adapted_recipes(now_ts)
    _ADAPTED_RECIPES[(int(user_id), str(aid))] = (now_ts, dict(data))


def _get_adapted_recipe(user_id: int, aid: str) -> Optional[Dict[str, Any]]:
    now_ts = time.monotonic()
    _prune_adapted_recipes(now_ts)
    entry = _ADAPTED_RECIPES.get((int(user_id), str(aid)))
    return dict(entry[1]) if entry else None


_SHARED_COOKED_MEALS: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_SHARED_COOKED_TTL_SEC = 86400.0
_SHARED_COOKED_MAX = 128

_COOK_LOG_BASE: Dict[Tuple[int, int], Tuple[float, Dict[str, Any]]] = {}
_COOK_LOG_BASE_TTL_SEC = 86400.0
_COOK_LOG_BASE_MAX = 128

_CART_ALBUM_DEBOUNCE_SEC = 1.5
_CART_ALBUM_BUFFERS: Dict[str, Dict[str, Any]] = {}


def _prune_ttl_map(store: Dict[Any, Tuple[float, Dict[str, Any]]], ttl: float, max_items: int) -> None:
    now_ts = time.monotonic()
    for k in [k for k, (ts, _) in store.items() if (now_ts - ts) > ttl]:
        store.pop(k, None)
    if len(store) > max_items:
        oldest = sorted(store.items(), key=lambda it: it[1][0])
        for k, _ in oldest[: len(store) - max_items]:
            store.pop(k, None)


def _store_shared_cooked_meal(share_id: str, payload: Dict[str, Any]) -> None:
    _prune_ttl_map(_SHARED_COOKED_MEALS, _SHARED_COOKED_TTL_SEC, _SHARED_COOKED_MAX)
    _SHARED_COOKED_MEALS[share_id] = (time.monotonic(), dict(payload))


def _get_shared_cooked_meal(share_id: str) -> Optional[Dict[str, Any]]:
    _prune_ttl_map(_SHARED_COOKED_MEALS, _SHARED_COOKED_TTL_SEC, _SHARED_COOKED_MAX)
    entry = _SHARED_COOKED_MEALS.get(str(share_id))
    return entry[1] if entry else None


def _store_cook_log_base(user_id: int, log_id: int, payload: Dict[str, Any]) -> None:
    _prune_ttl_map(_COOK_LOG_BASE, _COOK_LOG_BASE_TTL_SEC, _COOK_LOG_BASE_MAX)
    _COOK_LOG_BASE[(int(user_id), int(log_id))] = (time.monotonic(), dict(payload))


def _get_cook_log_base(user_id: int, log_id: int) -> Optional[Dict[str, Any]]:
    _prune_ttl_map(_COOK_LOG_BASE, _COOK_LOG_BASE_TTL_SEC, _COOK_LOG_BASE_MAX)
    entry = _COOK_LOG_BASE.get((int(user_id), int(log_id)))
    return dict(entry[1]) if entry else None


def _short_pantry_label(name: str, max_len: int = 18) -> str:
    clean = _PARENS_BLOCK_RE.sub("", str(name or "")).strip()
    clean = _WS_RE.sub(" ", clean)
    if len(clean) <= max_len:
        return clean
    words = clean.split()
    out: List[str] = []
    cur_len = 0
    for w in words:
        nxt = cur_len + (1 if out else 0) + len(w)
        if nxt > max_len:
            break
        out.append(w)
        cur_len = nxt
    if out:
        return " ".join(out)
    return clean[: max(1, max_len - 1)].rstrip() + "…"


def _build_tail_cleanup_rows(deducted: List[Dict[str, Any]]) -> List[List[InlineKeyboardButton]]:
    rows: List[List[InlineKeyboardButton]] = []
    for d in deducted:
        pid = d.get("pantry_id")
        if pid is None:
            continue
        rem = float(d.get("remaining") or 0)
        before = float(d.get("before") or 0)
        unit = str(d.get("unit") or "шт")
        if rem <= 0.01:
            continue
        small_ratio = before > 0 and rem <= (before * 0.35 + 1e-6)
        small_weight = unit.strip().lower() in {"г", "g", "гр", "мл", "ml"} and rem <= 150.0
        if small_ratio or small_weight:
            lbl = _short_pantry_label(str(d.get("name") or "Продукт"), 16)
            qty_txt = format_quantity(rem, unit)
            rows.append([
                InlineKeyboardButton(
                    text=f"🗑 Кончилось: {lbl} ({qty_txt})",
                    callback_data=f"kitchen:tail_del:{int(pid)}",
                )
            ])
        if len(rows) >= 3:
            break
    return rows


def _build_portion_edit_row(log_id: int, current_serv: float) -> List[InlineKeyboardButton]:
    opts = [(0.5, "½ порц."), (1.0, "1 порц."), (2.0, "2 порц.")]
    row: List[InlineKeyboardButton] = []
    for val, lbl in opts:
        if abs(current_serv - val) < 0.05:
            continue
        val_str = "0.5" if val == 0.5 else str(int(val))
        row.append(
            InlineKeyboardButton(
                text=f"✏️ Я съел {lbl}",
                callback_data=f"kitchen:cook_edit_log:{int(log_id)}:{val_str}",
            )
        )
    return row


# --- HELPERS ---
def _h(value: object) -> str:
    return _html_escape(str(value or ""))


async def _get_meal_profile(db, user_id: int) -> str:
    wellness = await _hub().repo.get_wellness(db, user_id)
    profile = (dict(wellness) if wellness else {}).get("meal_profile", "omnivore")
    return profile if profile in {"omnivore", "vegetarian", "vegan"} else "omnivore"


def _diet_label(profile: str) -> str:
    return {"omnivore": "🥩 обычный", "vegetarian": "🥗 вегетарианец", "vegan": "🌱 веган"}.get(profile, "🥩 обычный")


def _cancel_fsm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="kitchen:cancel_fsm")]]
    )


def _is_cancel_text(text: Optional[str]) -> bool:
    return (text or "").strip().lower() in {"отмена", "назад"}


def _recipe_in_category(recipe: dict, category: str) -> bool:
    if category == "all":
        return True
    if category == "mine":
        return bool(recipe.get("is_user_recipe"))
    tags = set(recipe.get("tags") or [])
    if category in {"breakfast", "lunch", "dinner", "salad"}:
        return category in tags
    if category == "snack":
        return "snack" in tags or "breakfast" in tags
    if category == "fast":
        return "fast" in tags or int(recipe.get("time_minutes") or 0) <= 15
    if category in {"budget", "comfort_food", "healthy"}:
        return category in tags
    return False


def _safe_int(value: str, default: int = 1) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _scale_qty(qty: float, factor: float, unit: str) -> float:
    return _hub().kitchen_ai.scale_qty(qty, factor, unit)


def _unit_kind(unit: str) -> str:
    return _hub().kitchen_ai.unit_kind(unit)


def _to_base(amount: float, unit: str) -> tuple[float, str]:
    return _hub().kitchen_ai.to_base(amount, unit)


def _from_base(amount_base: float, unit: str) -> float:
    return _hub().kitchen_ai.from_base(amount_base, unit)


def _format_ing_line(name: str, qty: float, unit: str) -> str:
    name = _h(name)
    q = f"{qty:g}"
    u = _h(unit).strip()
    if not u:
        return f"• {name}: {q}"
    return f"• {name}: {q} {u}"


def _recipe_button_text(recipe: dict) -> str:
    title = recipe.get("title", "Рецепт")
    t = int(recipe.get("time_minutes") or 0)
    return f"{title} · {t}м" if t else title


def _parse_amount_unit(text: str) -> Tuple[float, str]:
    raw = (text or "").strip().replace(",", ".")
    if not raw:
        return 1.0, "шт"
    m = _AMT_HEAD_RE.match(raw)
    if m:
        try:
            amount = float(m.group(1))
        except Exception:
            amount = 1.0
        tail = (m.group(2) or "").strip().lower()
    else:
        parts = raw.split()
        try:
            amount = float(parts[0])
            tail = " ".join(parts[1:]).lower()
        except Exception:
            amount = 1.0
            tail = raw.lower()
    unit = "шт"
    if _UNIT_KG_RE.search(tail) or tail in {"кг", "kg"}:
        unit = "kg"
    elif _UNIT_ML_RE.search(tail) or tail in {"мл", "ml"}:
        unit = "ml"
    elif _UNIT_G_RE.search(tail) or tail in {"г", "гр", "g"}:
        unit = "g"
    elif _UNIT_L_RE.search(tail) or tail in {"л", "l"}:
        unit = "l"
    return amount, unit


def _parse_expires(text: str) -> Tuple[str | None, str | None]:
    raw = (text or "").strip()
    if not raw or raw.lower() in {"нет", "не знаю", "no"}:
        return None, None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            dt = datetime.datetime.strptime(raw, fmt).date()
            return dt.isoformat(), None
        except Exception:
            continue
    m_dm = _EXPIRES_DM_RE.fullmatch(raw)
    if m_dm:
        try:
            today_d = _hub().utc_now().date()
            day_i, month_i = int(m_dm.group(1)), int(m_dm.group(2))
            dt = datetime.date(today_d.year, month_i, day_i)
            if dt < today_d - datetime.timedelta(days=1):
                try:
                    dt = datetime.date(today_d.year + 1, month_i, day_i)
                except ValueError:
                    dt = datetime.date(today_d.year + 1, month_i, 28)
            return dt.isoformat(), None
        except Exception:
            pass
    return None, "нужна дата в формате 31.12.2026, 31.12 или 2026-12-31"


# --- KEYBOARDS ---
def kitchen_main_keyboard() -> InlineKeyboardMarkup:
    return food_menu_keyboard()


def recipes_list_keyboard(recipes: List[dict]) -> InlineKeyboardMarkup:
    rows = []
    for r in recipes:
        rows.append([InlineKeyboardButton(text=_recipe_button_text(r), callback_data=f"kitchen:cook_view:{r['id']}:2:all:0")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="kitchen:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def recipes_categories_keyboard(profile: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(RECIPE_CATEGORIES), 2):
        pair = RECIPE_CATEGORIES[i : i + 2]
        rows.append([InlineKeyboardButton(text=label, callback_data=f"kitchen:recipes_cat:{key}:0") for key, label in pair])
    rows.append([InlineKeyboardButton(text="📥 Импорт рецепта (фото / ссылка)", callback_data="kitchen:recipe_import")])
    rows.append([InlineKeyboardButton(text=f"Питание: {_diet_label(profile)}", callback_data="settings:mealprof")])
    rows.append([InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def recipes_paged_keyboard(items: List[dict], category: str, page: int, page_size: int) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    start = page * page_size
    chunk = items[start : start + page_size]
    for r in chunk:
        rows.append([InlineKeyboardButton(text=_recipe_button_text(r), callback_data=f"kitchen:cook_view:{r['id']}:2:{category}:{page}")])

    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"kitchen:recipes_cat:{category}:{page-1}"))
    if start + page_size < len(items):
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"kitchen:recipes_cat:{category}:{page+1}"))
    if nav:
        rows.append(nav)

    rows.append([InlineKeyboardButton(text="⬅️ Категории", callback_data="kitchen:recipes")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def shopping_list_keyboard(
    items: List[dict],
    scope: str = "household",
    page: int = 0,
    page_size: int = 12,
) -> InlineKeyboardMarkup:
    rows = []
    max_page = max(0, (len(items) - 1) // page_size) if items else 0
    eff_page = max(0, min(int(page or 0), max_page))
    start = eff_page * page_size
    slice_items = items[start : start + page_size]

    for item in slice_items:
        status = "✅" if item.get("is_bought") else "⭕️"
        txt = f"{status} {item['item_name']} ({format_quantity(item.get('quantity'), item.get('unit'))})"
        rows.append([
            InlineKeyboardButton(text=txt, callback_data=f"kitchen:shop_toggle:{item['id']}:{scope}:{eff_page}"),
            InlineKeyboardButton(text="🗑", callback_data=f"kitchen:shop_del:{item['id']}:{scope}:{eff_page}"),
        ])

    if max_page > 0:
        nav: list[InlineKeyboardButton] = []
        if eff_page > 0:
            nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"kitchen:shoplist:{scope}:{eff_page - 1}"))
        nav.append(InlineKeyboardButton(text=f"📄 {eff_page + 1}/{max_page + 1}", callback_data=f"kitchen:shoplist:{scope}:{eff_page}"))
        if eff_page < max_page:
            nav.append(InlineKeyboardButton(text="➡️", callback_data=f"kitchen:shoplist:{scope}:{eff_page + 1}"))
        rows.append(nav)

    rows.append([InlineKeyboardButton(text="➕ Добавить", callback_data=f"kitchen:shop_add:{scope}")])
    if any(not i.get("is_bought") for i in items):
        rows.append([InlineKeyboardButton(text="📋 Скопировать список", callback_data=f"kitchen:shop_export:{scope}")])
    if any(i.get("is_bought") for i in items):
        rows.append([InlineKeyboardButton(text="🏠 Перенести отмеченное в холодильник", callback_data=f"kitchen:shop_finish:{scope}")])
    rows.append([InlineKeyboardButton(text="⬅️ Меню кухни", callback_data="kitchen:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _scope_switch_row(current: str) -> list[InlineKeyboardButton]:
    return [
        InlineKeyboardButton(text=("✅ 👥 Общий" if current != "personal" else "👥 Общий"), callback_data="kitchen:shoplist:household"),
        InlineKeyboardButton(text=("✅ 👤 Личный" if current == "personal" else "👤 Личный"), callback_data="kitchen:shoplist:personal"),
    ]


async def _safe_answer_callback(
    callback: types.CallbackQuery,
    text: Optional[str] = None,
    *,
    show_alert: bool = False,
) -> None:
    try:
        if text is None and not show_alert:
            await callback.answer()
        else:
            await callback.answer(text, show_alert=show_alert)
    except Exception:
        pass
