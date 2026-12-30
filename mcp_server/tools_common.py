"""Shared helpers, errors, diet/recipe scaling, and user resolution for HiDL MCP tools."""

from __future__ import annotations

import datetime
import json
import math
from pathlib import Path
from typing import Any, Optional

import aiosqlite

from config import MCPSettings
from utils.rows import row_to_dict

_RECIPES_PATH = Path(__file__).resolve().parents[1] / "data" / "knowledge" / "recipes_core.json"
_DIET_TAGS = {
    "omnivore": None,
    "vegetarian": {"vegetarian", "vegan"},
    "vegan": {"vegan"},
}


def _hub():
    import mcp_server.tools as _mod

    return _mod


class ToolError(Exception):
    """Domain or permission error surfaced to the MCP caller cleanly."""


def _now_utc_naive() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _load_recipes() -> list[dict[str, Any]]:
    path = _hub()._RECIPES_PATH
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _recipe_allowed(recipe: dict[str, Any], profile: str) -> bool:
    allowed = _DIET_TAGS.get(profile)
    if allowed is None:
        return True
    tags = set(recipe.get("tags") or [])
    return bool(tags.intersection(allowed))


def _scale_qty(qty: Any, factor: float, unit: str) -> float:
    val = float(qty or 0.0) * float(factor)
    unit_l = (unit or "").strip().lower()
    if unit_l in {"г", "g", "гр", "мл", "ml"}:
        return float(int(round(val)))
    if unit_l in {"кг", "kg", "л", "l"}:
        return round(val, 2)
    if unit_l in {"шт", "piece", "pieces"}:
        return float(int(math.ceil(val - 1e-9)))
    return round(val, 2)


def _scale_recipe(recipe: dict[str, Any], servings: int) -> dict[str, Any]:
    base = int(recipe.get("base_servings") or 1) or 1
    servings = max(1, int(servings or 2))
    factor = servings / base
    ingredients = []
    for ing in recipe.get("ingredients") or []:
        if not isinstance(ing, dict):
            continue
        unit = str(ing.get("unit") or "")
        ingredients.append(
            {
                "name": str(ing.get("name") or ""),
                "qty": _scale_qty(ing.get("qty", 0), factor, unit),
                "unit": unit,
            }
        )
    return {
        "id": recipe.get("id"),
        "title": recipe.get("title"),
        "desc": recipe.get("desc", ""),
        "time_minutes": int(recipe.get("time_minutes") or 0),
        "servings": servings,
        "tags": recipe.get("tags") or [],
        "ingredients": ingredients,
        "steps": recipe.get("steps") or [],
    }


def _validate_iso_date(raw: Any) -> Optional[str]:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return datetime.date.fromisoformat(text).isoformat()
    except ValueError as exc:
        raise ToolError(f"Ожидалась дата в формате YYYY-MM-DD, получено: {text!r}") from exc


async def _resolve_owner_user(db: aiosqlite.Connection, settings: MCPSettings) -> dict[str, Any]:
    if settings.owner_telegram_id <= 0:
        raise ToolError("MCP_OWNER_TELEGRAM_ID не задан — владелец данных не определён.")
    row = await _hub().repo.get_user_by_telegram_id(db, settings.owner_telegram_id)
    if not row:
        raise ToolError(f"Пользователь с telegram_id={settings.owner_telegram_id} не найден в БД.")
    return row_to_dict(row)


async def _resolve_acting_user(
    db: aiosqlite.Connection,
    settings: MCPSettings,
    user_id: Optional[int] = None,
) -> dict[str, Any]:
    hub = _hub()
    if user_id is not None:
        row = await hub.repo.get_user(db, int(user_id))
        if not row:
            raise ToolError(f"Пользователь id={user_id} не найден в БД.")
        return row_to_dict(row)
    return await hub._resolve_owner_user(db, settings)


def _item_url(settings: MCPSettings, kind: str, item_id: Any) -> str:
    return f"{settings.public_base_url.rstrip('/')}/items/{kind}/{item_id}"
