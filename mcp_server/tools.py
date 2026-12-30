"""HiDL MCP tools and resources facade backed by HiDL's SQLite repositories."""

from __future__ import annotations

import datetime  # noqa: F401
import html  # noqa: F401
import json  # noqa: F401
import math  # noqa: F401
from pathlib import Path  # noqa: F401
from typing import Any, Awaitable, Callable, Optional  # noqa: F401

import aiosqlite  # noqa: F401

from config import MCPSettings  # noqa: F401
from db import repositories as repo  # noqa: F401
from mcp_server.tools_common import (  # noqa: F401
    _DIET_TAGS,
    _RECIPES_PATH,
    ToolError,
    _item_url,
    _load_recipes,
    _now_utc_naive,
    _recipe_allowed,
    _resolve_acting_user,
    _resolve_owner_user,
    _scale_qty,
    _scale_recipe,
    _validate_iso_date,
)
from mcp_server.tools_life import (  # noqa: F401
    _recipe_matches_category_mcp,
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
from mcp_server.tools_read import (  # noqa: F401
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
from mcp_server.tools_registry import (  # noqa: F401
    _TOOL_REGISTRY,
    ToolHandler,
    call_mcp_tool,
    list_enabled_resources,
    list_enabled_tools,
    read_mcp_resource,
)
from mcp_server.tools_write import (  # noqa: F401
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
from services import (  # noqa: F401
    calendar_service,
    context_builder,
    day_agent_service,
    fitness_nutrition,
    household_service,
    karma_service,
    kitchen_ai,
    life_vault_service,
    pulse_service,
    wardrobe_service,
)
from services.inbox_parser import compute_one_time_last_sent  # noqa: F401
from utils.profile import is_student_mode  # noqa: F401
from utils.rows import row_to_dict, rows_to_dicts  # noqa: F401
from utils.time import format_time_local, local_date_str, parse_hhmm  # noqa: F401
