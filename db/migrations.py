"""Idempotent SQLite schema column migrations and data backfills."""

import datetime
from typing import Dict, Optional, Sequence, Set, Tuple

import aiosqlite


async def _ensure_table_columns(
    conn: aiosqlite.Connection,
    table: str,
    column_defs: Sequence[Tuple[str, str]],
    *,
    ignore_alter_errors: bool = False,
) -> Tuple[Optional[Set[str]], Set[str]]:
    """Add missing columns to an existing table; skip gracefully if the table does not exist."""
    info = await conn.execute_fetchall(f"PRAGMA table_info({table});")
    if not info:
        return None, set()
    cols: Set[str] = {str(row["name"]) for row in info}
    added: Set[str] = set()
    for col_name, col_def in column_defs:
        if col_name in cols:
            continue
        try:
            await conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def};")
            cols.add(col_name)
            added.add(col_name)
        except Exception:
            if ignore_alter_errors:
                continue
            recheck = await conn.execute_fetchall(f"PRAGMA table_info({table});")
            cols = {str(row["name"]) for row in recheck}
            if col_name not in cols:
                raise
    return cols, added


async def _backfill_household_id(
    conn: aiosqlite.Connection,
    table: str,
    *,
    where_clause: str = "household_id IS NULL",
    ignore_errors: bool = False,
) -> bool:
    """Backfill household_id from users only when matching rows actually exist."""
    try:
        rows = await conn.execute_fetchall(
            f"SELECT 1 FROM {table} WHERE {where_clause} LIMIT 1"
        )
        if not rows:
            return False
        await conn.execute(
            f"""
            UPDATE {table}
            SET household_id = (SELECT household_id FROM users WHERE users.id = {table}.user_id)
            WHERE {where_clause}
            """
        )
        return True
    except Exception:
        if ignore_errors:
            return False
        raise


async def ensure_columns(conn: aiosqlite.Connection) -> None:
    """Ensure optional columns exist for backward compatibility (idempotent)."""
    changed = False

    user_defs: Tuple[Tuple[str, str], ...] = (
        ("profile_mode", "TEXT NOT NULL DEFAULT 'adult'"),
        ("pause_until", "TEXT"),
        ("quiet_mode", "INTEGER DEFAULT 0"),
        ("sleep_mode_enabled", "INTEGER DEFAULT 0"),
        ("sleep_target_sleep", "TEXT"),
        ("sleep_target_wake", "TEXT"),
        ("sleep_shift_step", "INTEGER DEFAULT 30"),
        ("sleep_shift_every", "INTEGER DEFAULT 2"),
        ("sleep_last_shift_date", "TEXT"),
        ("sleep_last_evening_date", "TEXT"),
        ("sleep_last_morning_date", "TEXT"),
        ("daily_brief_last_date", "TEXT"),
        ("focus_strikes", "INTEGER DEFAULT 0"),
        ("focus_cooldown_until", "TEXT"),
        ("weekend_wake_up_time", "TEXT DEFAULT ''"),
        ("weekend_sleep_time", "TEXT DEFAULT ''"),
        ("pulse_enabled", "INTEGER DEFAULT 1"),
        ("legacy_pings_enabled", "INTEGER DEFAULT 0"),
        ("sick_until_utc", "TEXT"),
        ("sick_uses_month", "TEXT DEFAULT ''"),
        ("sick_uses_count", "INTEGER DEFAULT 0"),
        ("sleep_confirmed_date", "TEXT"),
        ("sleep_confirmed_at", "TEXT"),
        ("night_catch_last_at", "TEXT"),
        ("early_wake_alert_date", "TEXT DEFAULT ''"),
        ("gender", "TEXT DEFAULT 'neutral'"),
        ("household_id", "INTEGER"),
        ("points_total", "INTEGER DEFAULT 0"),
        ("points_month", "INTEGER DEFAULT 0"),
        ("last_points_reset", "TEXT DEFAULT ''"),
        ("height_cm", "REAL DEFAULT 0"),
        ("weight_goal", "TEXT DEFAULT ''"),
        ("weight_target", "REAL DEFAULT 0"),
        ("adhd_mode", "INTEGER DEFAULT 0"),
        ("last_weight_prompt", "TEXT DEFAULT ''"),
        ("last_care_dentist", "TEXT DEFAULT ''"),
        ("last_care_vision", "TEXT DEFAULT ''"),
        ("last_care_firstaid", "TEXT DEFAULT ''"),
        ("last_care_brush", "TEXT DEFAULT ''"),
        ("age_years", "INTEGER DEFAULT 0"),
        ("sex", "TEXT DEFAULT ''"),
        ("activity_level", "TEXT DEFAULT 'light'"),
        ("equipment_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("custom_kcal_target", "INTEGER DEFAULT 0"),
        ("coach_mode", "TEXT NOT NULL DEFAULT 'balanced'"),
        ("nutrition_checkin_enabled", "INTEGER NOT NULL DEFAULT 1"),
        ("nutrition_checkin_last_date", "TEXT NOT NULL DEFAULT ''"),
        ("day_off_date", "TEXT NOT NULL DEFAULT ''"),
        ("wake_override_date", "TEXT NOT NULL DEFAULT ''"),
        ("wake_override_time", "TEXT NOT NULL DEFAULT ''"),
        ("sleep_override_date", "TEXT NOT NULL DEFAULT ''"),
        ("sleep_override_time", "TEXT NOT NULL DEFAULT ''"),
        ("weight_skip_until", "TEXT NOT NULL DEFAULT ''"),
        ("enabled_modules_json", "TEXT NOT NULL DEFAULT ''"),
        ("karma_enabled", "INTEGER NOT NULL DEFAULT 1"),
        ("last_fresh_start_date", "TEXT NOT NULL DEFAULT ''"),
        ("today_compact", "INTEGER NOT NULL DEFAULT 0"),
        ("disabled_pulse_slots_json", "TEXT NOT NULL DEFAULT '[]'"),
        ("weekly_digest_enabled", "INTEGER NOT NULL DEFAULT 1"),
    )

    table_migrations: Tuple[Tuple[str, Tuple[Tuple[str, str], ...], bool], ...] = (
        ("users", user_defs, False),
        ("knowledge_articles", (("tags", "TEXT DEFAULT ''"),), False),
        ("custom_reminders", (("target_weekday", "INTEGER"), ("is_active", "INTEGER DEFAULT 1")), True),
        (
            "wellness_settings",
            (
                ("water_last_key", "TEXT DEFAULT ''"),
                ("meal_last_key", "TEXT DEFAULT ''"),
                ("focus_work", "INTEGER DEFAULT 20"),
                ("focus_rest", "INTEGER DEFAULT 10"),
                ("tone", "TEXT DEFAULT 'neutral'"),
                ("water_times", "TEXT DEFAULT '11:00,16:00'"),
                ("meal_times", "TEXT DEFAULT '13:00,19:00'"),
                ("meal_profile", "TEXT DEFAULT 'omnivore'"),
                ("expiring_window_days", "INTEGER DEFAULT 3"),
                ("affirm_mode", "TEXT DEFAULT 'off'"),
                ("affirm_enabled", "INTEGER DEFAULT 0"),
                ("affirm_categories", "TEXT DEFAULT '[\"motivation\",\"calm\"]'"),
                ("affirm_frequency", "TEXT DEFAULT 'daily'"),
                ("affirm_hours", "TEXT DEFAULT '[9]'"),
                ("meal_notify_enabled", "INTEGER DEFAULT 1"),
                ("affirm_last_key", "TEXT DEFAULT ''"),
            ),
            False,
        ),
        ("day_plan_items", (("external_key", "TEXT DEFAULT ''"), ("external_url", "TEXT DEFAULT ''")), False),
        ("schedule_events", (("external_key", "TEXT DEFAULT ''"), ("pre_alert_sent", "INTEGER DEFAULT 0")), False),
        ("calendar_events", (("alert_chat_id", "INTEGER"), ("alert_message_id", "INTEGER"), ("alert_end_utc", "TEXT")), False),
        ("pulse_checkins", (("card_chat_id", "INTEGER"), ("card_message_id", "INTEGER")), False),
        ("pantry_items", (("low_threshold", "REAL"), ("is_active", "INTEGER NOT NULL DEFAULT 1"), ("household_id", "INTEGER")), False),
        ("shopping_list", (("household_id", "INTEGER"), ("scope", "TEXT DEFAULT 'household'")), True),
        (
            "regular_tasks",
            (
                ("zone", "TEXT DEFAULT ''"),
                ("points", "INTEGER DEFAULT 3"),
                ("is_active", "INTEGER DEFAULT 1"),
                ("household_id", "INTEGER"),
                ("last_done_by_user_id", "INTEGER"),
                ("last_done_by_name", "TEXT DEFAULT ''"),
            ),
            True,
        ),
        ("budgets", (("payday_day", "INTEGER DEFAULT 1"), ("food_budget", "REAL DEFAULT 0")), True),
        ("mcp_oauth_codes", (("user_id", "INTEGER"),), False),
        ("mcp_oauth_tokens", (("user_id", "INTEGER"),), False),
        ("households", (("settings_json", "TEXT NOT NULL DEFAULT '{}'"),), False),
        ("expenses", (("scope", "TEXT NOT NULL DEFAULT 'personal'"), ("household_id", "INTEGER")), False),
        ("bills", (("scope", "TEXT NOT NULL DEFAULT 'personal'"), ("household_id", "INTEGER"), ("paid_by_user_id", "INTEGER")), False),
        ("meal_plans", (("household_id", "INTEGER"),), False),
        ("user_recipes", (("household_id", "INTEGER"), ("nutrition_json", "TEXT NOT NULL DEFAULT ''")), False),
        (
            "weights",
            (
                ("body_fat_pct", "REAL"),
                ("muscle_mass_kg", "REAL"),
                ("water_pct", "REAL"),
                ("visceral_fat", "REAL"),
                ("bmi", "REAL"),
                ("source", "TEXT NOT NULL DEFAULT 'manual'"),
                ("note", "TEXT NOT NULL DEFAULT ''"),
            ),
            False,
        ),
        (
            "supplies",
            (
                ("household_id", "INTEGER"),
                ("updated_by_user_id", "INTEGER"),
                ("updated_by_name", "TEXT DEFAULT ''"),
            ),
            False,
        ),
        ("day_plans", (("morning_sent", "TEXT"),), False),
        ("household_requests", (("snooze_until_utc", "TEXT DEFAULT ''"),), False),
        (
            "agent_profiles",
            (
                ("city_is_custom", "INTEGER NOT NULL DEFAULT 0"),
                ("last_evening_review_date", "TEXT NOT NULL DEFAULT ''"),
                ("last_weekly_review_week", "TEXT NOT NULL DEFAULT ''"),
                ("schedule_style", "TEXT NOT NULL DEFAULT 'timeline'"),
            ),
            False,
        ),
        (
            "user_profile_memory",
            (
                ("dialog_history_json", "TEXT NOT NULL DEFAULT '[]'"),
            ),
            False,
        ),
    )

    seen_tables: Dict[str, Optional[Set[str]]] = {}
    for tbl, col_defs, ignore_err in table_migrations:
        cols, added = await _ensure_table_columns(
            conn, tbl, col_defs, ignore_alter_errors=ignore_err
        )
        seen_tables[tbl] = cols
        if added:
            changed = True

    if seen_tables.get("pantry_items") is not None:
        if await _backfill_household_id(conn, "pantry_items"):
            changed = True
    if seen_tables.get("shopping_list") is not None:
        if await _backfill_household_id(
            conn,
            "shopping_list",
            where_clause="(household_id IS NULL OR household_id = 0) AND (scope IS NULL OR scope = '' OR scope = 'household')",
            ignore_errors=True,
        ):
            changed = True
    for hh_tbl in ("meal_plans", "user_recipes", "regular_tasks", "supplies"):
        if seen_tables.get(hh_tbl) is not None:
            if await _backfill_household_id(conn, hh_tbl):
                changed = True

    if seen_tables.get("agent_profiles") is not None and seen_tables.get("users") is not None:
        from db.repos.day_agent_repo import default_city_for_timezone

        ap_rows = await conn.execute_fetchall(
            """
            SELECT ap.user_id, u.timezone
            FROM agent_profiles ap
            JOIN users u ON u.id = ap.user_id
            WHERE ap.city = 'Москва'
              AND COALESCE(ap.city_is_custom, 0) = 0
              AND COALESCE(u.timezone, '') != ''
              AND u.timezone != 'Europe/Moscow'
            """
        )
        if ap_rows:
            now_iso = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat()
            for r in ap_rows:
                mapped_city = default_city_for_timezone(str(r["timezone"] or ""))
                if mapped_city != "Москва":
                    await conn.execute(
                        """
                        UPDATE agent_profiles
                        SET city = ?, updated_at = ?
                        WHERE user_id = ? AND city = 'Москва' AND COALESCE(city_is_custom, 0) = 0
                        """,
                        (mapped_city, now_iso, int(r["user_id"])),
                    )
                    changed = True

    if changed:
        await conn.commit()
