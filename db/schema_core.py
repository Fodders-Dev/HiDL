"""Core SQLite table definitions for HiDL."""

_CORE_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id INTEGER UNIQUE NOT NULL,
    name TEXT NOT NULL,
    timezone TEXT NOT NULL,
    wake_up_time TEXT NOT NULL,
    sleep_time TEXT NOT NULL,
    strictness TEXT DEFAULT 'neutral',
    goals TEXT DEFAULT '',
    pause_until TEXT,
    quiet_mode INTEGER DEFAULT 0,
    sleep_mode_enabled INTEGER DEFAULT 0,
    sleep_target_sleep TEXT,
    sleep_target_wake TEXT,
    sleep_shift_step INTEGER DEFAULT 30,
    sleep_shift_every INTEGER DEFAULT 2,
    sleep_last_shift_date TEXT,
    sleep_last_evening_date TEXT,
    sleep_last_morning_date TEXT,
    daily_brief_last_date TEXT,
    focus_strikes INTEGER DEFAULT 0,
    focus_cooldown_until TEXT,
    weekend_wake_up_time TEXT DEFAULT '',
    weekend_sleep_time TEXT DEFAULT '',
    pulse_enabled INTEGER DEFAULT 1,
    legacy_pings_enabled INTEGER DEFAULT 0,
    sick_until_utc TEXT,
    sick_uses_month TEXT DEFAULT '',
    sick_uses_count INTEGER DEFAULT 0,
    sleep_confirmed_date TEXT,
    sleep_confirmed_at TEXT,
    night_catch_last_at TEXT,
    early_wake_alert_date TEXT DEFAULT '',
    day_off_date TEXT NOT NULL DEFAULT '',
    wake_override_date TEXT NOT NULL DEFAULT '',
    wake_override_time TEXT NOT NULL DEFAULT '',
    sleep_override_date TEXT NOT NULL DEFAULT '',
    sleep_override_time TEXT NOT NULL DEFAULT '',
    weight_skip_until TEXT NOT NULL DEFAULT '',
    profile_mode TEXT NOT NULL DEFAULT 'adult',
    gender TEXT DEFAULT 'neutral',
    household_id INTEGER,
    points_total INTEGER DEFAULT 0,
    points_month INTEGER DEFAULT 0,
    last_points_reset TEXT DEFAULT '',
    height_cm REAL DEFAULT 0,
    weight_goal TEXT DEFAULT '',
    weight_target REAL DEFAULT 0,
    adhd_mode INTEGER DEFAULT 0,
    last_weight_prompt TEXT DEFAULT '',
    last_care_dentist TEXT DEFAULT '',
    last_care_vision TEXT DEFAULT '',
    last_care_firstaid TEXT DEFAULT '',
    last_care_brush TEXT DEFAULT '',
    age_years INTEGER DEFAULT 0,
    sex TEXT DEFAULT '',
    activity_level TEXT DEFAULT 'light',
    equipment_json TEXT NOT NULL DEFAULT '[]',
    custom_kcal_target INTEGER DEFAULT 0,
    coach_mode TEXT NOT NULL DEFAULT 'balanced',
    nutrition_checkin_enabled INTEGER NOT NULL DEFAULT 1,
    nutrition_checkin_last_date TEXT NOT NULL DEFAULT '',
    enabled_modules_json TEXT NOT NULL DEFAULT '',
    karma_enabled INTEGER NOT NULL DEFAULT 1,
    last_fresh_start_date TEXT NOT NULL DEFAULT '',
    today_compact INTEGER NOT NULL DEFAULT 0,
    disabled_pulse_slots_json TEXT NOT NULL DEFAULT '[]',
    weekly_digest_enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS households (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT,
    invite_code TEXT UNIQUE,
    settings_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS routines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    routine_key TEXT UNIQUE NOT NULL,
    title TEXT NOT NULL,
    default_time TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS routine_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    routine_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    sort_order INTEGER DEFAULT 0,
    FOREIGN KEY (routine_id) REFERENCES routines(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS routine_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    routine_type TEXT NOT NULL,
    title TEXT NOT NULL,
    order_index INTEGER DEFAULT 0,
    points INTEGER DEFAULT 1,
    is_active INTEGER DEFAULT 1,
    trigger_after_step_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS user_routines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    routine_id INTEGER NOT NULL,
    reminder_time TEXT NOT NULL,
    last_sent_date TEXT,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (routine_id) REFERENCES routines(id) ON DELETE CASCADE,
    UNIQUE(user_id, routine_id)
);

CREATE TABLE IF NOT EXISTS user_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    routine_id INTEGER NOT NULL,
    routine_date TEXT NOT NULL,
    status TEXT NOT NULL,
    note TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (routine_id) REFERENCES routines(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS knowledge_articles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    steps TEXT NOT NULL,
    created_at TEXT NOT NULL,
    tags TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS custom_reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    reminder_time TEXT NOT NULL,
    frequency_days INTEGER DEFAULT 1,
    target_weekday INTEGER,
    last_sent_date TEXT,
    is_active INTEGER DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS custom_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reminder_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    reminder_date TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (reminder_id) REFERENCES custom_reminders(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS wellness_settings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    water_enabled INTEGER DEFAULT 0,
    meal_enabled INTEGER DEFAULT 0,
    focus_mode INTEGER DEFAULT 0,
    water_last_key TEXT DEFAULT '',
    meal_last_key TEXT DEFAULT '',
    focus_work INTEGER DEFAULT 20,
    focus_rest INTEGER DEFAULT 10,
    water_times TEXT DEFAULT '11:00,16:00',
    meal_times TEXT DEFAULT '13:00,19:00',
    tone TEXT DEFAULT 'neutral',
    meal_profile TEXT DEFAULT 'omnivore',
    expiring_window_days INTEGER DEFAULT 3,
    affirm_mode TEXT DEFAULT 'off',
    affirm_enabled INTEGER DEFAULT 0,
    affirm_categories TEXT DEFAULT '["motivation","calm"]',
    affirm_frequency TEXT DEFAULT 'daily',
    affirm_hours TEXT DEFAULT '[9]',
    meal_notify_enabled INTEGER DEFAULT 1,
    affirm_last_key TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    UNIQUE(user_id)
);

CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    household_id INTEGER,
    scope TEXT NOT NULL DEFAULT 'personal',
    amount REAL NOT NULL,
    category TEXT NOT NULL,
    note TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS budgets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    monthly_limit REAL DEFAULT 0,
    payday_day INTEGER DEFAULT 1,
    food_budget REAL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    UNIQUE(user_id)
);

CREATE TABLE IF NOT EXISTS budget_categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    category TEXT NOT NULL,
    limit_amount REAL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    UNIQUE(user_id, category)
);

CREATE TABLE IF NOT EXISTS weights (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    weight REAL NOT NULL,
    body_fat_pct REAL,
    muscle_mass_kg REAL,
    water_pct REAL,
    visceral_fat REAL,
    bmi REAL,
    source TEXT NOT NULL DEFAULT 'manual',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS bills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    household_id INTEGER,
    scope TEXT NOT NULL DEFAULT 'personal',
    title TEXT NOT NULL,
    amount REAL DEFAULT 0,
    day_of_month INTEGER DEFAULT 1,
    last_paid_month TEXT DEFAULT '',
    paid_by_user_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    UNIQUE(user_id, title)
);

CREATE TABLE IF NOT EXISTS regular_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    household_id INTEGER,
    title TEXT NOT NULL,
    frequency_days INTEGER NOT NULL,
    zone TEXT DEFAULT '',
    points INTEGER DEFAULT 3,
    is_active INTEGER DEFAULT 1,
    last_done_date TEXT,
    next_due_date TEXT,
    last_done_by_user_id INTEGER,
    last_done_by_name TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS day_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    plan_date TEXT NOT NULL,
    morning_sent TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    UNIQUE(user_id, plan_date)
);

CREATE TABLE IF NOT EXISTS day_plan_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    is_important INTEGER DEFAULT 0,
    done INTEGER DEFAULT 0,
    synced_to_today INTEGER DEFAULT 0,
    external_key TEXT DEFAULT '',
    external_url TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (plan_id) REFERENCES day_plans(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS meds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    dose_text TEXT DEFAULT '',
    schedule_type TEXT NOT NULL,
    times TEXT NOT NULL,
    days_of_week TEXT,
    notes TEXT DEFAULT '',
    active INTEGER DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS med_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    med_id INTEGER NOT NULL,
    taken_at TEXT,
    plan_date TEXT NOT NULL,
    planned_time TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (med_id) REFERENCES meds(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS pantry_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    household_id INTEGER,
    name TEXT NOT NULL,
    amount REAL DEFAULT 0,
    unit TEXT NOT NULL DEFAULT 'шт',
    expires_at TEXT,
    category TEXT NOT NULL DEFAULT 'прочее',
    low_threshold REAL,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS shopping_list (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    household_id INTEGER,
    scope TEXT DEFAULT 'household',
    item_name TEXT NOT NULL,
    quantity REAL DEFAULT 1,
    unit TEXT DEFAULT 'шт',
    category TEXT DEFAULT 'misc',
    is_bought INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS supplies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    household_id INTEGER,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'full',
    updated_by_user_id INTEGER,
    updated_by_name TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS receipt_photos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    file_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS points_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    points INTEGER NOT NULL,
    local_date TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS schedule_blocks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    weekdays TEXT NOT NULL DEFAULT '0,1,2,3,4',
    location TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS schedule_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    event_date TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    title TEXT NOT NULL,
    category TEXT DEFAULT 'misc',
    source TEXT DEFAULT 'manual',
    external_key TEXT DEFAULT '',
    pre_alert_sent INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS cleaning_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    mode TEXT NOT NULL,
    zones_json TEXT NOT NULL,
    steps_json TEXT NOT NULL,
    current_step_index INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS focus_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    task_title TEXT NOT NULL,
    duration_min INTEGER NOT NULL,
    start_ts TEXT NOT NULL,
    checkin_ts TEXT NOT NULL,
    checkin_sent INTEGER DEFAULT 0,
    checkin_response TEXT DEFAULT '',
    end_ts TEXT NOT NULL,
    end_sent INTEGER DEFAULT 0,
    result TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS inbox_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    telegram_message_id INTEGER,
    source TEXT NOT NULL,
    telegram_file_id TEXT,
    telegram_file_unique_id TEXT,
    duration_sec INTEGER,
    raw_text TEXT,
    stt_provider TEXT DEFAULT '',
    stt_error TEXT DEFAULT '',
    llm_provider TEXT DEFAULT '',
    llm_model TEXT DEFAULT '',
    llm_raw_json TEXT DEFAULT '',
    llm_error TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'received',
    local_date TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    UNIQUE(user_id, chat_id, telegram_message_id)
);

CREATE TABLE IF NOT EXISTS journal_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    inbox_message_id INTEGER,
    entry_type TEXT NOT NULL,
    entry_date TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'text',
    user_text TEXT NOT NULL,
    title TEXT NOT NULL,
    model_note TEXT DEFAULT '',
    tags_json TEXT DEFAULT '[]',
    is_deleted INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (inbox_message_id) REFERENCES inbox_messages(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS inbox_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    inbox_message_id INTEGER NOT NULL,
    item_kind TEXT NOT NULL,
    target_table TEXT NOT NULL,
    target_id INTEGER,
    title TEXT NOT NULL,
    source_quote TEXT NOT NULL,
    payload_json TEXT DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (inbox_message_id) REFERENCES inbox_messages(id) ON DELETE CASCADE
);
"""
