"""APS-based reminder scheduler facade composing domain job mixins."""

from __future__ import annotations

import asyncio
from collections import defaultdict  # noqa: F401
import datetime
import html as _html_mod  # noqa: F401
import json  # noqa: F401
import os  # noqa: F401
import time  # noqa: F401
from typing import Any, Optional, Tuple  # noqa: F401

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError  # noqa: F401
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup  # noqa: F401
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from db import repositories as repo  # noqa: F401
from scheduler.helpers import (  # noqa: F401
    CARE_ITEMS_SPEC,
    VAULT_KIND_ICONS,
    _delta_minutes,
    _hhmm_to_min,
    _min_to_hhmm,
    _sleep_window_active,
    _write_heartbeat_file,
    in_evening_window,
)
from scheduler.jobs_core import _CoreJobsMixin
from scheduler.jobs_proactive import _ProactiveJobsMixin
from scheduler.jobs_routines import _RoutineJobsMixin
from scheduler.jobs_wellness import _WellnessJobsMixin
from services import (  # noqa: F401
    calendar_service,
    coach_knowledge,
    day_agent_service,
    fitness_nutrition,
    inbox_service,
    karma_service,
    pulse_service,
)
from utils.gender import button_label, done_button_label, g  # noqa: F401
from utils.logger import log_debug
from utils.profile import is_karma_enabled, is_module_enabled, is_student_mode  # noqa: F401
from utils.time import (  # noqa: F401
    format_date_display,
    format_time_local,
    local_date_str,
    parse_hhmm,
    should_trigger,
    tzinfo_from_string,
    utc_now,
)


class ReminderScheduler(
    _CoreJobsMixin,
    _RoutineJobsMixin,
    _WellnessJobsMixin,
    _ProactiveJobsMixin,
):
    """APS-based reminder scheduler for routine check-ins."""

    def __init__(self, bot: Bot, db_conn):
        self.bot = bot
        self.conn = db_conn
        self.scheduler = AsyncIOScheduler(
            timezone="UTC",
            job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 300},
        )
        self._db_file_path: Optional[str] = None
        self._day_plan_sent_today: set[tuple[int, str]] = set()

    def start(self) -> None:
        base = datetime.datetime.now(datetime.timezone.utc)
        stagger = lambda sec: base + datetime.timedelta(seconds=sec)  # noqa: E731
        self.scheduler.add_job(
            self._run_job_guarded,
            "interval",
            seconds=60,
            id="bot_heartbeat_tick",
            next_run_time=base,
            args=("bot_heartbeat_tick", self._tick_bot_heartbeat),
            kwargs={"timeout_sec": 15.0},
        )
        self.scheduler.add_job(
            self._run_job_guarded,
            "interval",
            minutes=2,
            id="inbox_recovery_tick",
            next_run_time=stagger(2),
            args=("inbox_recovery_tick", self._tick_inbox_recovery),
            kwargs={"timeout_sec": 20.0},
        )
        self.scheduler.add_job(
            self._run_job_guarded,
            "interval",
            hours=6,
            id="regular_tasks_hygiene_tick",
            next_run_time=stagger(8),
            args=("regular_tasks_hygiene_tick", self._tick_regular_tasks_hygiene),
            kwargs={"timeout_sec": 30.0},
        )
        self.scheduler.add_job(self._run_job_guarded, "interval", seconds=20, id="desk_outbox_tick", next_run_time=stagger(3), args=("desk_outbox_tick", self._tick_desk_outbox), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", seconds=60, id="routine_tick", next_run_time=stagger(6), args=("routine_tick", self._tick), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", seconds=60, id="wellness_tick", next_run_time=stagger(10), args=("wellness_tick", self._tick_wellness), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "cron", hour=9, minute=0, id="bills_ping", args=("bills_ping", self._tick_bills), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "cron", hour=9, minute=0, id="weekly_finance", args=("weekly_finance", self._tick_weekly_finance), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "cron", day=1, hour=0, minute=5, id="points_reset", args=("points_reset", self._reset_points_month), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "cron", hour=9, minute=15, id="care_tick", args=("care_tick", self._tick_care), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", minutes=30, id="weight_prompt", next_run_time=stagger(34), args=("weight_prompt", self._tick_weight_prompt), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "cron", day_of_week="sun", hour=10, minute=0, id="home_plan_weekly", args=("home_plan_weekly", self._weekly_home_plan), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", minutes=5, id="day_plan_morning", next_run_time=stagger(14), args=("day_plan_morning", self._tick_day_plan), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", minutes=15, id="day_plan_evening", next_run_time=stagger(38), args=("day_plan_evening", self._tick_day_plan_evening), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", seconds=60, id="meds_tick", next_run_time=stagger(18), args=("meds_tick", self._tick_meds), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", minutes=5, id="affirmations_tick", next_run_time=stagger(42), args=("affirmations_tick", self._tick_affirmations), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", seconds=60, id="focus_tick", next_run_time=stagger(22), args=("focus_tick", self._tick_focus), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", minutes=5, id="sleep_mode_tick", next_run_time=stagger(46), args=("sleep_mode_tick", self._tick_sleep_mode), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", minutes=5, id="daily_brief_tick", next_run_time=stagger(50), args=("daily_brief_tick", self._tick_daily_brief), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", seconds=60, id="pulse_tick", next_run_time=stagger(26), args=("pulse_tick", self._tick_pulse), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", minutes=15, id="calendar_sync_tick", next_run_time=stagger(54), args=("calendar_sync_tick", self._tick_calendar_sync), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", seconds=60, id="calendar_alerts_tick", next_run_time=stagger(30), args=("calendar_alerts_tick", self._tick_calendar_alerts), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", minutes=2, id="pending_meals_autocommit", next_run_time=stagger(57), args=("pending_meals_autocommit", self._tick_pending_meals), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", minutes=15, id="nutrition_evening_checkin", next_run_time=stagger(40), args=("nutrition_evening_checkin", self._tick_nutrition_evening), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", seconds=60, id="household_snooze_tick", next_run_time=stagger(48), args=("household_snooze_tick", self._tick_household_snoozes), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", minutes=60, id="life_vault_alerts_tick", next_run_time=stagger(65), args=("life_vault_alerts_tick", self._tick_life_vault_alerts), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", seconds=60, id="day_agent_tick", next_run_time=stagger(32), args=("day_agent_tick", self._tick_day_agent), kwargs={"timeout_sec": 45.0})
        self.scheduler.add_job(self._run_job_guarded, "interval", minutes=30, id="weekly_review_tick", next_run_time=stagger(68), args=("weekly_review_tick", self._tick_weekly_review), kwargs={"timeout_sec": 45.0})
        self.scheduler.start()

    async def stop(self, timeout: float = 3.0) -> None:
        """Gracefully stop APScheduler without blocking indefinitely."""
        try:
            if getattr(self.scheduler, "running", False):
                self.scheduler.shutdown(wait=False)
        except Exception as exc:
            log_debug(f"[scheduler] shutdown failed: {exc}")
        await asyncio.sleep(0)
