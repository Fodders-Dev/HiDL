"""Сервис внешнего календаря HiDL: .ics синхронизация, Google OAuth 2.0, пред-событийные алерты и защита встреч."""

from __future__ import annotations

import calendar as py_calendar
import datetime
import hashlib
import html
import ipaddress
import re
import secrets
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlparse

import aiohttp

from config import GoogleCalendarSettings, get_gcal_settings
from db import repositories as repo
from services.calendar_alerts import (  # noqa: F401
    _effective_user_schedule,
    _hhmm_min,
    _min_hhmm,
    compute_early_wake_shift,
    process_calendar_alerts_tick,
    process_calendar_sync_tick,
)
from services.calendar_events import (  # noqa: F401
    _event_row_to_utc_pair,
    _event_utc_bounds,
    _fmt_utc_iso_z,
    _matches_event_query,
    _merge_unified_events,
    create_unified_event,
    delete_unified_event,
    find_free_slots,
    get_active_busy_event,
    get_unified_events_for_date,
    get_unified_events_range,
    get_upcoming_or_active_busy_event,
    has_past_event_on_date,
    reschedule_unified_event,
    search_events,
)
from services.calendar_gcal import (  # noqa: F401
    _GCAL_API_GETTER,
    _GCAL_API_PATCHER,
    _GCAL_API_POSTER,
    _OAUTH_EXCHANGER,
    _default_gcal_delete,
    _default_gcal_get,
    _default_gcal_patch,
    _default_gcal_post,
    _default_oauth_exchange,
    _ensure_valid_google_token,
    _map_google_api_items,
    build_gcal_oauth_start_url,
    complete_gcal_oauth_callback,
    sync_google_oauth_connection,
    sync_ics_connection,
    sync_user_calendars,
)
from services.calendar_ics import (  # noqa: F401
    _ICS_FETCHER,
    _MAX_ICS_BYTES,
    _MAX_RRULE_OCCURRENCES,
    _TZ_ALIASES,
    _WEEKDAY_MAP,
    _default_fetch_ics,
    _expand_rrule_dates,
    _naive_utc,
    _parse_ics_datetime,
    _parse_ics_duration,
    _parse_ics_line,
    _resolve_ics_tz,
    _unescape_ics_text,
    _unfold_ics_lines,
    parse_ics_events,
    validate_ics_url,
)
from utils.rows import rows_to_dicts
from utils.sender import safe_delete_or_clear_markup
from utils.time import format_time_local, local_date_str, parse_hhmm, tzinfo_from_string
