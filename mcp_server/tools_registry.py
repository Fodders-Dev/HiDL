"""MCP tool registry, execution dispatch, and resource definitions for HiDL."""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, Optional

import aiosqlite

from config import MCPSettings
from mcp_server.tools_common import ToolError, _hub
from mcp_server.tools_life import (
    _tool_add_life_vault_item,
    _tool_add_recipe,
    _tool_get_day_agent,
    _tool_get_fitness_nutrition,
    _tool_get_household,
    _tool_get_life_vault,
    _tool_get_meal_plan,
    _tool_get_wardrobe,
    _tool_import_cart,
    _tool_list_recipes,
    _tool_log_meal,
    _tool_manage_day_agent,
    _tool_set_meal_plan,
    _tool_suggest_culture,
)
from mcp_server.tools_read import (
    _tool_fetch,
    _tool_get_calendar,
    _tool_get_diary,
    _tool_get_finance,
    _tool_get_karma,
    _tool_get_kitchen,
    _tool_get_portrait,
    _tool_get_today,
    _tool_list_shopping,
    _tool_list_tasks,
    _tool_search,
    _tool_search_diary,
)
from mcp_server.tools_write import (
    _tool_add_calendar_event,
    _tool_add_diary_entry,
    _tool_add_expense,
    _tool_add_pantry_item,
    _tool_add_reminder,
    _tool_add_task,
    _tool_manage_shopping,
    _tool_nudge_partner,
    _tool_set_task_done,
)

ToolHandler = Callable[[aiosqlite.Connection, dict[str, Any], MCPSettings, dict[str, Any]], Awaitable[dict[str, Any]]]

_TOOL_REGISTRY: list[dict[str, Any]] = [
    {
        "name": "hidl_get_today",
        "description": "Получить сводку HiDL на день: рутины, задачи плана дня, напоминания, дела по дому и продукты с истекающим сроком.",
        "inputSchema": {
            "type": "object",
            "properties": {"date": {"type": "string", "description": "Дата YYYY-MM-DD (по умолчанию сегодня локально)."}},
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_get_today,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "hidl_list_tasks",
        "description": "Показать список задач плана дня на выбранную дату и активные напоминания пользователя.",
        "inputSchema": {
            "type": "object",
            "properties": {"date": {"type": "string", "description": "Дата YYYY-MM-DD (по умолчанию сегодня)."}},
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_list_tasks,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "hidl_list_shopping",
        "description": "Получить текущий список покупок HiDL (общий и/или личный).",
        "inputSchema": {
            "type": "object",
            "properties": {"scope": {"type": "string", "enum": ["household", "personal", "all"]}},
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_list_shopping,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "hidl_get_kitchen",
        "description": "Показать продукты в холодильнике, профиль питания (например веган) и подходящие рецепты на нужное число порций.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "servings": {"type": "integer", "minimum": 1, "maximum": 12},
                "max_minutes": {"type": "integer", "minimum": 1},
                "category": {"type": "string"},
            },
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_get_kitchen,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "hidl_get_finance",
        "description": "Получить сводку расходов из HiDL за последние дни и за месяц.",
        "inputSchema": {
            "type": "object",
            "properties": {"days": {"type": "integer", "minimum": 1, "maximum": 90}},
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_get_finance,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "hidl_get_diary",
        "description": "Прочитать последние записи дневника, идей или выполненных дел (разделяя текст пользователя и пометки модели).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "entry_type": {"type": "string", "enum": ["diary", "idea", "done", "all"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 30},
            },
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_get_diary,
        "requires_write": False,
        "requires_diary": True,
    },
    {
        "name": "hidl_search_diary",
        "description": "Поиск по заметкам дневника и входящим сообщениям с учётом русских словоформ.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 30},
            },
            "required": ["query"],
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_search_diary,
        "requires_write": False,
        "requires_diary": True,
    },
    {
        "name": "search",
        "description": "Поиск по данным HiDL (задачи, напоминания, покупки, холодильник и дневник при разрешённом доступе).",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_search,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "fetch",
        "description": "Получить полные детали объекта HiDL по идентификатору из инструмента search.",
        "inputSchema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_fetch,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "hidl_add_task",
        "description": "Добавить задачу в план дня HiDL.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "date": {"type": "string", "description": "YYYY-MM-DD (по умолчанию сегодня)."},
                "is_important": {"type": "boolean"},
            },
            "required": ["title"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        "handler": _tool_add_task,
        "requires_write": True,
        "requires_diary": False,
    },
    {
        "name": "hidl_set_task_done",
        "description": "Отметить задачу плана дня выполненной или вернуть в открытые.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "integer"},
                "done": {"type": "boolean"},
            },
            "required": ["task_id"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "handler": _tool_set_task_done,
        "requires_write": True,
        "requires_diary": False,
    },
    {
        "name": "hidl_add_reminder",
        "description": "Создать напоминание в HiDL на указанное время (HH:MM) и дату (одноразовое или повторяющееся).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "reminder_time": {"type": "string", "description": "Время HH:MM."},
                "date": {"type": "string", "description": "Дата YYYY-MM-DD для одноразового напоминания."},
                "frequency_days": {"type": "integer", "minimum": 1},
            },
            "required": ["title", "reminder_time"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        "handler": _tool_add_reminder,
        "requires_write": True,
        "requires_diary": False,
    },
    {
        "name": "hidl_manage_shopping",
        "description": "Добавить товар в список покупок HiDL, отметить купленным или убрать из списка.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["add", "remove", "mark_bought"]},
                "item_name": {"type": "string"},
                "quantity": {"type": "number"},
                "unit": {"type": "string"},
                "scope": {"type": "string", "enum": ["household", "personal"]},
            },
            "required": ["action", "item_name"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        "handler": _tool_manage_shopping,
        "requires_write": True,
        "requires_diary": False,
    },
    {
        "name": "hidl_add_pantry_item",
        "description": "Добавить продукт в холодильник/кладовку HiDL.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "amount": {"type": "number"},
                "unit": {"type": "string"},
                "category": {"type": "string"},
                "expires_at": {"type": "string", "description": "YYYY-MM-DD"},
            },
            "required": ["name"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        "handler": _tool_add_pantry_item,
        "requires_write": True,
        "requires_diary": False,
    },
    {
        "name": "hidl_add_expense",
        "description": "Записать денежную трату в HiDL.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "amount": {"type": "number"},
                "category": {"type": "string"},
            },
            "required": ["amount"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        "handler": _tool_add_expense,
        "requires_write": True,
        "requires_diary": False,
    },
    {
        "name": "hidl_add_diary_entry",
        "description": "Сохранить мысль, идею или выполненное дело в дневник HiDL (с пометкой источника mcp_chatgpt).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "entry_type": {"type": "string", "enum": ["diary", "idea", "done"]},
                "title": {"type": "string"},
                "text": {"type": "string"},
                "model_note": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["text"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        "handler": _tool_add_diary_entry,
        "requires_write": True,
        "requires_diary": True,
    },
    {
        "name": "hidl_get_karma",
        "description": "Получить карму HiDL (0–100), режим строгости мамы, долги, серии, ЧП-заморозку и статус Пульса дня.",
        "inputSchema": {
            "type": "object",
            "properties": {"date": {"type": "string", "description": "Дата YYYY-MM-DD (по умолчанию сегодня)."}},
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_get_karma,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "hidl_get_portrait",
        "description": "Получить обновлённый портрет привычек пользователя (паттерны сна, еды, переносов и расписание подъёма/отбоя).",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_get_portrait,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "hidl_get_calendar",
        "description": "Получить расписание и события Google Calendar + локального расписания за выбранный период (без секретных ссылок).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "Начальная дата YYYY-MM-DD (по умолчанию сегодня)."},
                "days": {"type": "integer", "minimum": 1, "maximum": 14, "description": "Число дней (по умолчанию 3)."},
            },
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_get_calendar,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "hidl_add_calendar_event",
        "description": "Создать событие в расписании HiDL (и отправить в Google Calendar, если подключён OAuth).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "date": {"type": "string", "description": "Дата YYYY-MM-DD."},
                "start_time": {"type": "string", "description": "Время начала HH:MM."},
                "end_time": {"type": "string", "description": "Время окончания HH:MM."},
                "location": {"type": "string"},
                "description": {"type": "string"},
            },
            "required": ["title", "date", "start_time", "end_time"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        "handler": _tool_add_calendar_event,
        "requires_write": True,
        "requires_diary": False,
    },
    {
        "name": "hidl_get_meal_plan",
        "description": "Получить текущее меню питания на несколько дней и недостающие продукты за вычетом холодильника.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "Начальная дата YYYY-MM-DD (по умолчанию сегодня)."},
                "days": {"type": "integer", "minimum": 1, "maximum": 7, "description": "Дней (по умолчанию 3)."},
            },
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_get_meal_plan,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "hidl_set_meal_plan",
        "description": "Сгенерировать меню на 3–4 дня под диету/холодильник или задать конкретное блюдо в слот, с опцией добавления покупок.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["generate", "set_slot"]},
                "days": {"type": "integer", "minimum": 3, "maximum": 4},
                "date": {"type": "string", "description": "YYYY-MM-DD."},
                "meal_slot": {"type": "string", "enum": ["breakfast", "lunch", "dinner"]},
                "title": {"type": "string"},
                "recipe_id": {"type": "string"},
                "time_minutes": {"type": "integer"},
                "ingredients": {"type": "array", "items": {"type": "object"}},
                "add_missing_to_shopping": {"type": "boolean"},
            },
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        "handler": _tool_set_meal_plan,
        "requires_write": True,
        "requires_diary": False,
    },
    {
        "name": "hidl_import_cart",
        "description": "Пакетно перенести корзину продуктов из магазина (например Перекрёсток) в холодильник HiDL, вычеркнуть из покупок и опционально записать сумму траты.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "description": "Список продуктов корзины.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "amount": {"type": "number"},
                            "unit": {"type": "string"},
                            "category": {"type": "string"},
                            "expires_at": {"type": "string", "description": "YYYY-MM-DD"},
                        },
                        "required": ["name"],
                    },
                },
                "total_amount": {"type": "number", "description": "Итоговая сумма корзины (если > 0, запишется в траты)."},
                "expense_category": {"type": "string", "description": "Категория траты (по умолчанию 'продукты')."},
                "sync_shopping": {"type": "boolean", "description": "Вычеркнуть купленное из списка покупок (по умолчанию true)."},
                "store": {"type": "string", "description": "Магазин (например 'Перекрёсток')."},
            },
            "required": ["items"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        "handler": _tool_import_cart,
        "requires_write": True,
        "requires_diary": False,
    },
    {
        "name": "hidl_add_recipe",
        "description": "Сохранить рецепт (от ассистента или из личной книги) в личную книгу рецептов пользователя HiDL.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "recipe_id": {"type": "string", "description": "Опциональный стабильный ключ рецепта."},
                "title": {"type": "string"},
                "desc": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "base_servings": {"type": "integer", "minimum": 1, "maximum": 12},
                "time_minutes": {"type": "integer", "minimum": 1, "maximum": 240},
                "ingredients": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "qty": {"type": "number"},
                            "unit": {"type": "string"},
                        },
                        "required": ["name"],
                    },
                },
                "steps": {"type": "array", "items": {"type": "string"}},
                "source_label": {"type": "string"},
            },
            "required": ["title", "ingredients", "steps"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        "handler": _tool_add_recipe,
        "requires_write": True,
        "requires_diary": False,
    },
    {
        "name": "hidl_get_fitness_nutrition",
        "description": "Получить профиль тела, замеры умных весов и тренд за 30 дней, домашний инвентарь, суточный КБЖУ (цель/съедено/осталось/советы) и статистику тренировок за неделю.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
        "handler": _tool_get_fitness_nutrition,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "hidl_log_meal",
        "description": "Записать приём пищи в личный дневник КБЖУ HiDL (по явным цифрам КБЖУ или текстовому описанию) и вернуть обновлённый остаток на день.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Название блюда."},
                "text": {"type": "string", "description": "Текстовое описание еды для оценки КБЖУ, если цифры не переданы."},
                "meal_slot": {"type": "string", "enum": ["breakfast", "lunch", "dinner", "snack"]},
                "date": {"type": "string", "description": "YYYY-MM-DD (по умолчанию сегодня)."},
                "servings": {"type": "number", "minimum": 0.1, "maximum": 10},
                "kcal": {"type": "number", "minimum": 1},
                "protein_g": {"type": "number", "minimum": 0},
                "fat_g": {"type": "number", "minimum": 0},
                "carbs_g": {"type": "number", "minimum": 0},
            },
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        "handler": _tool_log_meal,
        "requires_write": True,
        "requires_diary": False,
    },
    {
        "name": "hidl_get_household",
        "description": "Получить сводку «Наш дом»: кто подключён, открытые просьбы, текущее голосование за ужин, просроченные дела по дому, заканчивающиеся расходники и траты дома за месяц.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_get_household,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "hidl_list_recipes",
        "description": "Поиск и фильтр рецептов (каталог + «Мои рецепты») по диете пользователя, категории и режиму «не хватает 1–2 продуктов».",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Поиск по названию, описанию или ингредиентам."},
                "category": {
                    "type": "string",
                    "enum": ["all", "mine", "breakfast", "lunch", "dinner", "snack", "salad", "fast", "budget", "comfort_food", "healthy"],
                },
                "almost_ready_only": {"type": "boolean", "description": "Только рецепты, к которым не хватает 1–2 продуктов."},
                "include_steps": {"type": "boolean", "description": "Включать пошаговое приготовление (по умолчанию false)."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            },
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_list_recipes,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "hidl_nudge_partner",
        "description": "Создать семейную просьбу по дому или отправить заботливый пинг партнёру (thanks +5 кармы, water, break, hug) с учётом тихих часов.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["request", "care"]},
                "text": {"type": "string", "description": "Текст просьбы для action='request' (до 300 символов)."},
                "nudge_key": {"type": "string", "enum": ["thanks", "water", "break", "hug"], "description": "Тип пинга для action='care'."},
            },
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        "handler": _tool_nudge_partner,
        "requires_write": True,
        "requires_diary": False,
        "accepts_bot": True,
    },
    {
        "name": "hidl_get_day_agent",
        "description": "Получить расписание Личного Агента дня (тайм-блоки HH:MM–HH:MM), текущий/следующий блок и пошаговый плейбук вкатывания.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "YYYY-MM-DD (по умолчанию сегодня)."},
                "include_playbook": {"type": "boolean", "description": "Включать плейбук активного блока (по умолчанию true)."},
            },
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_get_day_agent,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "hidl_manage_day_agent",
        "description": "Управлять графиком Личного Агента дня: пересобрать (rebuild), завершить (complete), сдвинуть (shift), пропустить (skip) или добавить блок (add_block).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["rebuild", "complete", "shift", "add_block", "skip"]},
                "date": {"type": "string", "description": "YYYY-MM-DD для rebuild/add_block."},
                "block_id": {"type": "integer", "description": "ID блока для complete/shift/skip."},
                "title": {"type": "string", "description": "Название блока для add_block."},
                "start_time": {"type": "string", "description": "HH:MM начала для add_block."},
                "end_time": {"type": "string", "description": "HH:MM окончания для add_block."},
                "block_kind": {"type": "string", "enum": ["meal", "workout", "task", "chore", "event", "leisure", "rest", "culture", "routine"]},
                "delta_minutes": {"type": "integer", "minimum": -180, "maximum": 240},
            },
            "required": ["action"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        "handler": _tool_manage_day_agent,
        "requires_write": True,
        "requires_diary": False,
    },
    {
        "name": "hidl_suggest_culture",
        "description": "Подобрать 3 культурных и досуговых события под город, интересы и свободные окна календаря пользователя (с живым поиском афиши при наличии ключа).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "user_request": {"type": "string", "description": "Пожелания (например: 'необычное на выходные')."},
                "use_web": {"type": "boolean", "description": "Искать живую афишу в сети (по умолчанию true)."},
            },
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": True},
        "handler": _tool_suggest_culture,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "hidl_get_wardrobe",
        "description": "Получить вещи личного Умного гардероба (list), подобрать образ на день под погоду и повод (outfit) или собрать чемодан (pack).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "outfit", "pack"]},
                "category": {"type": "string", "description": "Фильтр категории для action='list'."},
                "occasion": {"type": "string", "description": "Повод для action='outfit'."},
                "temp_c": {"type": "integer", "description": "Ожидаемая температура в °C для outfit."},
                "days": {"type": "integer", "minimum": 1, "maximum": 30},
                "query": {"type": "string", "description": "Описание поездки для action='pack'."},
            },
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_get_wardrobe,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "hidl_get_life_vault",
        "description": "Найти или перечислить записи Памяти жизни (где что лежит, аптечка, подарки, гарантии, досуг пары, личная медкарта).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["place", "medkit", "health_doc", "person_gift", "warranty_sub", "couple_wish"]},
                "query": {"type": "string", "description": "Поисковая фраза."},
            },
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "handler": _tool_get_life_vault,
        "requires_write": False,
        "requires_diary": False,
    },
    {
        "name": "hidl_add_life_vault_item",
        "description": "Добавить запись в Память жизни (место вещи, аптечку, медкарта строго personal, подарок, гарантия/подписка или идея досуга пары).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Название записи."},
                "kind": {"type": "string", "enum": ["place", "medkit", "health_doc", "person_gift", "warranty_sub", "couple_wish"]},
                "note": {"type": "string", "description": "Детали / дозировка / заметка."},
                "location_hint": {"type": "string", "description": "Где лежит или кому."},
                "event_date": {"type": "string", "description": "Дата YYYY-MM-DD (для гарантий/событий)."},
                "scope": {"type": "string", "enum": ["personal", "household"]},
            },
            "required": ["title"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
        "handler": _tool_add_life_vault_item,
        "requires_write": True,
        "requires_diary": False,
    },
]


def list_enabled_tools(settings: MCPSettings) -> list[dict[str, Any]]:
    """Return MCP tool definitions filtered by readonly and allow_diary flags."""
    tools: list[dict[str, Any]] = []
    for entry in _hub()._TOOL_REGISTRY:
        if entry["requires_write"] and settings.readonly:
            continue
        if entry["requires_diary"] and not settings.allow_diary:
            continue
        tools.append(
            {
                "name": entry["name"],
                "description": entry["description"],
                "inputSchema": entry["inputSchema"],
                "annotations": entry["annotations"],
            }
        )
    return tools


async def call_mcp_tool(
    db: aiosqlite.Connection,
    settings: MCPSettings,
    name: str,
    arguments: Optional[dict[str, Any]],
    *,
    user_id: Optional[int] = None,
    telegram_bot: Any = None,
) -> dict[str, Any]:
    """Execute one MCP tool call and format the standard MCP CallToolResult."""
    hub = _hub()
    entry = next((t for t in hub._TOOL_REGISTRY if t["name"] == name), None)
    if entry is None:
        return {"content": [{"type": "text", "text": f"Неизвестный инструмент: {name}"}], "isError": True}
    if entry["requires_write"] and settings.readonly:
        return {"content": [{"type": "text", "text": "Сервер в режиме только чтения (MCP_READONLY=1)."}], "isError": True}
    if entry["requires_diary"] and not settings.allow_diary:
        return {"content": [{"type": "text", "text": "Доступ к личному дневнику отключён (MCP_ALLOW_DIARY=0)."}], "isError": True}

    args = arguments if isinstance(arguments, dict) else {}
    try:
        user = await hub._resolve_acting_user(db, settings, user_id=user_id)
        handler: Any = entry["handler"]
        if entry.get("accepts_bot"):
            result_obj = await handler(db, user, settings, args, telegram_bot=telegram_bot)
        else:
            result_obj = await handler(db, user, settings, args)
        return {
            "content": [{"type": "text", "text": json.dumps(result_obj, ensure_ascii=False, indent=2)}],
            "isError": False,
        }
    except ToolError as exc:
        return {"content": [{"type": "text", "text": str(exc)}], "isError": True}
    except Exception as exc:  # noqa: BLE001
        return {"content": [{"type": "text", "text": f"Ошибка выполнения: {exc.__class__.__name__}"}], "isError": True}


def list_enabled_resources(settings: MCPSettings) -> list[dict[str, Any]]:
    """Return MCP resource descriptors honoring allow_diary."""
    resources = [
        {
            "uri": "hidl://today",
            "name": "План дня HiDL",
            "description": "Рутины, задачи плана дня, напоминания и домашние дела на сегодня.",
            "mimeType": "application/json",
        },
        {
            "uri": "hidl://household",
            "name": "Наш дом HiDL",
            "description": "Участники дома, открытые просьбы, дела по дому, расходники и голосование за ужин.",
            "mimeType": "application/json",
        },
        {
            "uri": "hidl://shopping",
            "name": "Список покупок HiDL",
            "description": "Текущий общий и личный списки покупок.",
            "mimeType": "application/json",
        },
        {
            "uri": "hidl://pantry",
            "name": "Холодильник и рецепты HiDL",
            "description": "Запасы продуктов, профиль питания и подходящие рецепты.",
            "mimeType": "application/json",
        },
        {
            "uri": "hidl://karma",
            "name": "Карма и Пульс дня HiDL",
            "description": "Балл кармы, долги по доменам, статус чек-инов Пульса и история событий.",
            "mimeType": "application/json",
        },
        {
            "uri": "hidl://calendar",
            "name": "Календарь HiDL на 3 дня",
            "description": "Ближайшие события из Google Calendar и локального расписания.",
            "mimeType": "application/json",
        },
    ]
    if settings.allow_diary:
        resources.append(
            {
                "uri": "hidl://diary/recent",
                "name": "Последние записи дневника HiDL",
                "description": "Последние мысли, идеи и выполненные дела пользователя.",
                "mimeType": "application/json",
            }
        )
    return resources


async def read_mcp_resource(
    db: aiosqlite.Connection,
    settings: MCPSettings,
    uri: str,
    *,
    user_id: Optional[int] = None,
) -> dict[str, Any]:
    """Read a resource by URI."""
    hub = _hub()
    user = await hub._resolve_acting_user(db, settings, user_id=user_id)
    if uri == "hidl://today":
        data = await hub._tool_get_today(db, user, settings, {})
    elif uri == "hidl://household":
        data = await hub._tool_get_household(db, user, settings, {})
    elif uri == "hidl://shopping":
        data = await hub._tool_list_shopping(db, user, settings, {"scope": "all"})
    elif uri == "hidl://pantry":
        data = await hub._tool_get_kitchen(db, user, settings, {"servings": 2})
    elif uri == "hidl://karma":
        data = await hub._tool_get_karma(db, user, settings, {})
    elif uri == "hidl://calendar":
        data = await hub._tool_get_calendar(db, user, settings, {"days": 3})
    elif uri == "hidl://diary/recent":
        if not settings.allow_diary:
            raise ToolError("Доступ к личному дневнику отключён (MCP_ALLOW_DIARY=0).")
        data = await hub._tool_get_diary(db, user, settings, {"entry_type": "all", "limit": 10})
    else:
        raise ToolError(f"Неизвестный ресурс: {uri}")
    return {
        "contents": [
            {
                "uri": uri,
                "mimeType": "application/json",
                "text": json.dumps(data, ensure_ascii=False, indent=2),
            }
        ]
    }
