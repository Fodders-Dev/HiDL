"""Доменные модули репозиториев SQLite HiDL."""

from db.repos import (
    calendar_repo,
    common,
    day_agent_repo,
    day_plan_repo,
    household_repo,
    inbox_repo,
    life_vault_repo,
    mcp_auth_repo,
    nutrition_repo,
    pantry_repo,
    recipes_repo,
    wardrobe_repo,
    weights_repo,
    wellness_repo,
)

__all__ = [
    "calendar_repo",
    "common",
    "day_agent_repo",
    "day_plan_repo",
    "household_repo",
    "inbox_repo",
    "life_vault_repo",
    "mcp_auth_repo",
    "nutrition_repo",
    "pantry_repo",
    "recipes_repo",
    "wardrobe_repo",
    "weights_repo",
    "wellness_repo",
]
