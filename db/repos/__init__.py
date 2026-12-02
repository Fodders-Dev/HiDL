"""Доменные модули репозиториев SQLite HiDL."""

from db.repos import (
    calendar_repo,
    common,
    life_vault_repo,
    nutrition_repo,
    recipes_repo,
    wardrobe_repo,
)

__all__ = [
    "common",
    "recipes_repo",
    "calendar_repo",
    "nutrition_repo",
    "wardrobe_repo",
    "life_vault_repo",
]
