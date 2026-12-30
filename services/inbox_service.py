"""Сервис обработки входящих голосовых и свободных текстовых сообщений."""

from __future__ import annotations

import asyncio  # noqa: F401
import datetime  # noqa: F401
import difflib  # noqa: F401
import html  # noqa: F401
import inspect  # noqa: F401
import json  # noqa: F401
import re  # noqa: F401
from dataclasses import dataclass, field
from types import SimpleNamespace  # noqa: F401
from typing import Any, Callable, Optional, Sequence  # noqa: F401

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup  # noqa: F401

from db import repositories as repo  # noqa: F401
from llm_client import LLMClient, client as default_llm_client  # noqa: F401
from services import (  # noqa: F401
    advice_service,
    calendar_service,
    context_builder,
    day_agent_service,
    ea_agent_service,
    fitness_nutrition,
    karma_service,
    kitchen_ai,
    life_vault_service,
    pulse_service,
    stt,
    wardrobe_service,
)
from services.inbox_parser import (  # noqa: F401
    InboxParseResult,
    ParsedInboxItem,
    analyze_inbox_text,
    compute_one_time_last_sent,
    is_disrupted_routine_signal,
    is_explicit_recipe_capture,
    is_meal_profile_change_signal,
    is_sick_signal,
    normalize_text_with_vocab,
    resolve_temporal_expression,
)
from utils.logger import log_error  # noqa: F401
from utils.pantry import format_quantity  # noqa: F401
from utils.profile import MODULE_META, is_karma_enabled, is_module_enabled, is_student_mode  # noqa: F401
from utils.rows import rows_to_dicts  # noqa: F401
from utils.sender import clamp_telegram_text  # noqa: F401
from utils.time import format_date_display, format_time_local, local_date_str, parse_hhmm, utc_now  # noqa: F401

from services.inbox_formatting import (  # noqa: F401
    KIND_LABELS,
    _DIARY_FATIGUE_RE,
    _ITEM_KIND_TO_MODULE,
    _esc,
    _format_action_line,
    _format_amount,
    _load_payload,
    _voice_prefix_line,
    build_inbox_keyboard,
    render_inbox_summary,
)
from services.inbox_pantry_helpers import (  # noqa: F401
    _COMMA_SPLIT_RE,
    _EXPLICIT_DISABLE_CMD_RE,
    _HABIT_DISABLE_BREAKFAST_RE,
    _HABIT_DISABLE_DINNER_RE,
    _HABIT_DISABLE_LUNCH_RE,
    _ONE_OFF_SKIP_SLOT_RE,
    _PANTRY_KG_G_RE,
    _PANTRY_PER_PACK_WEIGHT_RE,
    _PANTRY_TOTAL_WEIGHT_RE,
    _SLOT_CLAUSE_SPLIT_RE,
    _SLOT_META_ONLY_RE,
    _TOKEN_WORD_RE,
    _build_meal_raw_for_parse,
    _compute_end_hhmm,
    _extract_habitual_disabled_meal_slots,
    _merge_meal_times_slot,
    _resolve_pantry_qty_unit,
    _strip_slot_pref_clauses,
    _text_mentions_vocab,
)
from services.inbox_rollback import (  # noqa: F401
    _ROLLBACK_BY_ID_HANDLERS,
    _ROLLBACK_NO_ID_HANDLERS,
    _delete_action_target,
    _rollback_calendar_event,
    _rollback_custom_reminder_removed,
    _rollback_day_plan_added,
    _rollback_day_plan_removed,
    _rollback_journal_entry,
    _rollback_karma_score,
    _rollback_pantry_added,
    _rollback_pantry_expiry,
    _rollback_pantry_removed,
    _rollback_pulse_checkin,
    _rollback_shopping_list_removed,
    _rollback_user_activity_level,
    _rollback_user_day_off,
    _rollback_user_pulse_slot,
    _rollback_user_recipe,
    _rollback_user_wake_updated,
    _rollback_wellness_meal_times,
    _rollback_workout_log,
)


@dataclass
class InboxProcessOutcome:
    inbox_id: int
    status: str
    is_duplicate: bool
    source: str
    raw_text: str = ""
    actions: list[dict[str, Any]] = field(default_factory=list)
    clarifications: list[dict[str, Any]] = field(default_factory=list)
    llm_error: Optional[str] = None
    stt_error: Optional[str] = None
    used_llm: bool = False
    reply_text: str = ""
    reply_markup: Optional[InlineKeyboardMarkup] = None
    media_file_ids: list[str] = field(default_factory=list)


from services.inbox_dialog import (  # noqa: E402, F401
    _DIALOG_HISTORY,
    _DIALOG_MAX_TURNS,
    _DIALOG_TTL_SEC,
    _append_dialog_turn,
    _get_recent_context,
    _load_recent_context,
    _naive_utc,
    _normalize_utc,
    _persist_dialog_turns,
    clear_dialog_history,
    record_active_recipe_context,
)
from services.inbox_meal_stt import (  # noqa: E402, F401
    _PersistBatchContext,
    _WHITESPACE_COLLAPSE_RE,
    _build_stt_prompt_hint,
    _get_user_food_vocab,
    _invoke_stt_callable,
    _persist_meal_item,
    _pre_parse_batch_meals,
    commit_pending_meal,
)
from services.inbox_persist_life import (  # noqa: E402, F401
    _PANTRY_EATEN_FALLBACK_RE,
    _PANTRY_EXPIRY_NUM_UNIT_PREFIX_RE,
    _WORKOUT_DUR_HR_RE,
    _WORKOUT_DUR_MIN_RE,
    _find_pantry_item_fuzzy,
    _persist_meal_log_item,
    _persist_pantry_add_item,
    _persist_pantry_expiry_item,
    _persist_pantry_remove_item,
    _persist_profile_update_item,
    _persist_pulse_log_item,
    _persist_pulse_slot_toggle_item,
    _persist_recipe_add_item,
    _persist_weight_log_item,
    _persist_workout_log_item,
)
from services.inbox_persist_core import (  # noqa: E402, F401
    _PERSIST_ITEM_HANDLERS,
    _REGULAR_DONE_HINT_RE,
    _REGULAR_STEM_PAIRS,
    _STUDENT_REMAPPED_KINDS,
    _TASK_DATE_HINT_RE,
    _match_regular_task_by_text,
    _persist_calendar_event_item,
    _persist_expense_item,
    _persist_journal_or_done_item,
    _persist_parsed_items,
    _persist_reminder_delete_item,
    _persist_reminder_item,
    _persist_rollover_tasks_item,
    _persist_shift_bedtime_item,
    _persist_shift_wake_item,
    _persist_shopping_item,
    _persist_shopping_remove_item,
    _persist_task_delete_item,
    _persist_task_item,
    _resolve_task_plan_date,
)
from services.inbox_queries_food import (  # noqa: E402, F401
    _EXCLUDED_TERM_RE,
    _IDEA_LINE_NUM_PREFIX_RE,
    _IDEA_NAME_SPLIT_RE,
    _KBJU_COACHING_KEYWORDS,
    _KBJU_STATUS_ONLY_RE,
    _SHOPPING_GAP_QUERY_RE,
    _extract_excluded_terms,
    _is_kbju_coaching_question,
    _latest_advice_ids,
    _latest_food_meta,
    _recipe_matches_exclusion,
    _render_food_suggestions_with_meta,
    _render_query_food,
    _render_query_kbju,
    _render_query_meal_check,
    _render_query_pantry,
    _render_query_shopping,
    render_food_suggestions,
)
from services.inbox_queries import (  # noqa: E402, F401
    _QUERY_RENDERERS,
    _TODAY_FOOD_MORNING_RE,
    _build_query_response,
    _render_query_advice,
    _render_query_agent,
    _render_query_calendar,
    _render_query_culture,
    _render_query_diary,
    _render_query_fallback,
    _render_query_karma,
    _render_query_today,
    _render_query_vault,
    _render_query_wardrobe,
)
from services.inbox_actions import (  # noqa: E402, F401
    _sync_parent_inbox_status,
    confirm_inbox_action,
    delete_inbox_action,
    reclassify_inbox_action,
    reject_inbox_action,
    rename_inbox_action,
    resolve_clarification_action,
    retry_inbox_parse,
    retry_inbox_stt,
    undo_inbox_message,
)
from services.inbox_pipeline import (  # noqa: E402, F401
    _MEAL_AFFIRMATIVE_PHRASES,
    _MEAL_CHECK_CANCEL_PHRASES,
    _MEAL_CHECK_COMMIT_PHRASES,
    _MEAL_CHECK_HALF_PHRASES,
    _MEAL_HABITUAL_PHRASES,
    _PUNCT_ONLY_STRIP_RE,
    _TOMORROW_PRIO_MARKER_RE,
    _WRAPUP_MARKER_RE,
    _analyze_and_persist,
    _analyze_and_persist_inner,
    _append_wrapup_priorities_or_support,
    _handle_chat_intent,
    _handle_pending_meal_reply,
    _handle_query_intent,
    _norm_reply_phrase,
    _try_handle_pulse_slot_preference,
    capture_and_process_text,
    capture_and_process_voice,
)
