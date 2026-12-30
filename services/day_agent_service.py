"""Сервис «Мой день»: тайм-блоки, плейбуки выполнения и культурный досуг."""

from __future__ import annotations

import datetime
import html
import json
import re
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from db import repositories as repo
from llm_client import LLMClient, client as default_llm_client
from services import antiparalysis_service, calendar_service, fitness_nutrition, kitchen_ai, pulse_service
from services.day_agent_actions import (  # noqa: F401
    _ADD_BLOCK_CHAT_RE,
    _NO_BLOCK_REST_RE,
    _SHIFT_CHAT_RE,
    add_quick_block_from_text,
    build_evening_review,
    complete_agent_block,
    parse_agent_adjustment,
    shift_agent_block,
    shift_blocks_from,
    skip_or_replace_block_by_query,
)
from services.day_agent_planner import (  # noqa: F401
    _allocate_meal_blocks,
    _allocate_plan_and_chore_blocks,
    _allocate_wellness_and_hobby_blocks,
    _needs_schedule_auto_sync,
    _plan_tasks_with_llm,
    build_day_schedule,
    invalidate_planned_day_blocks,
    sync_removed_day_plan_item,
)
from services.day_agent_playbooks import (  # noqa: F401
    _BARE_URL_RE,
    _EMPTY_PARENS_RE,
    _MD_DOMAIN_LINK_RE,
    _MD_LINK_RE,
    _MD_PAREN_CITATION_RE,
    _SPACE_BEFORE_PUNCT_RE,
    _WS_COLLAPSE_RE,
    _build_offline_playbook,
    _clean_culture_picks,
    _clean_culture_text,
    get_current_and_next_block,
    get_or_build_playbook,
    suggest_cultural_events,
)
from services.day_agent_windows import (  # noqa: F401
    KIND_ICONS,
    KIND_LABELS,
    MORNING_ROUTINE_MIN,
    PACE_LABELS,
    SCHEDULE_STYLE_LABELS,
    STATUS_ICONS,
    _CLEANING_TASK_RE,
    _ERRAND_TASK_RE,
    _IN_PERSON_EVENT_RE,
    _MORNING_HINT_RE,
    _QUICK_TASK_RE,
    _REPAIR_TASK_RE,
    _WAKE_PREFIX_RE,
    _allocate_window,
    _block_end_rel_min,
    _capitalize_title,
    _collect_fixed_events_and_blocks,
    _free_windows,
    _from_min,
    _infer_task_plan_offline,
    _now_local_min,
    _parse_wellness_meal_targets,
    _round_up_5,
    _sort_and_dedup_open_tasks,
    _sort_blocks_for_day,
    _subtract_interval,
    _task_age_days,
    _to_min,
    _to_rel_min,
    _user_equipment,
    hhmm_to_minutes,
)
from utils.profile import get_disabled_pulse_slots, is_module_enabled, is_student_mode
from utils.rows import rows_to_dicts
from utils.time import format_date_display, format_time_local, local_date_str, parse_hhmm, utc_now
