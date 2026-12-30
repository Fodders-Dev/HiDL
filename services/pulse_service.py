"""Единый «Пульс дня» (5 чекпоинтов), эскалация, честные переносы и ночной детектор."""

from __future__ import annotations

import datetime
import html
import json
import re
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from db import repositories as repo
from services import calendar_service, karma_service
from services.pulse_cards import (  # noqa: F401
    _already_resolved_result,
    _build_pulse_slot_keyboard,
    _card_ref,
    _clear_saved_card,
    _gather_slot_context,
    _safe_bot_send,
    _transition_snapshot,
    build_pulse_message,
    build_wake_checklist_keyboard,
)
from services.pulse_checkins import (  # noqa: F401
    _EARLY_WAKE_RE,
    _maybe_schedule_breakfast_after_wake,
    _resolve_ignore_refund_delta,
    check_night_violation,
    close_open_food_pulse_slot,
    complete_checkin,
    confirm_bedtime,
    record_hygiene_tick,
    schedule_adhoc_snooze,
    send_test_pulse_ping,
    set_pulse_slot_enabled,
    skip_checkin,
    snooze_checkin,
)
from services.pulse_copy import (  # noqa: F401
    AUTO_QUIET_DAYS,
    AUTO_QUIET_MIN_IGNORED,
    AUTO_QUIET_PAUSE_DAYS,
    DEFAULT_SLOT_MAX_AGE,
    DEFAULT_STEP_MINUTES,
    IGNORE_PENALTY,
    OVERLAP_COLLAPSE_MINUTES,
    SKIP_PENALTY,
    SLOT_DEFAULT_REWARDS,
    SLOT_MAX_AGE,
    SLOT_STEP_MINUTES,
    SLOT_TITLES,
    SUGGEST_DISABLE_SLOTS,
    _build_pulse_slot_text,
    _effective_tone,
    _extract_open_thread,
    _load_meta,
)
from services.pulse_engine import (  # noqa: F401
    _ensure_due_pulse_slots,
    _has_imminent_next_slot,
    _process_due_pulse_checkin,
    _should_trigger_auto_quiet,
    is_user_in_pulse_silence,
    process_pulse_tick,
)
from services.pulse_slots import (  # noqa: F401
    _confirmed_sleep_active,
    _hhmm_to_min,
    _local_minutes_to_utc,
    _min_to_hhmm,
    _naive_utc,
    _next_wake_utc_after,
    _normalize_hhmm,
    _parse_iso_utc,
    compute_daily_slots,
    get_effective_schedule,
    is_day_off,
)
from utils.profile import get_disabled_pulse_slots, is_karma_enabled, is_student_mode
from utils.time import (
    format_time_local,
    local_date_plus_days,
    local_date_str,
    parse_hhmm,
    tzinfo_from_string,
    utc_now,
)

if TYPE_CHECKING:
    from aiogram import Bot
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
