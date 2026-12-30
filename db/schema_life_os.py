"""Life OS SQLite table definitions and schema indexes for HiDL."""

from db.schema_core import _CORE_TABLES_SQL

_LIFE_OS_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS mcp_oauth_clients (
    client_id TEXT PRIMARY KEY,
    client_secret_hash TEXT DEFAULT '',
    client_name TEXT DEFAULT '',
    redirect_uris_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mcp_oauth_codes (
    code_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    code_challenge TEXT NOT NULL,
    code_challenge_method TEXT NOT NULL,
    resource TEXT DEFAULT '',
    scope TEXT DEFAULT '',
    user_id INTEGER,
    expires_at TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mcp_oauth_tokens (
    token_hash TEXT PRIMARY KEY,
    token_type TEXT NOT NULL,
    client_id TEXT NOT NULL,
    resource TEXT DEFAULT '',
    scope TEXT DEFAULT '',
    user_id INTEGER,
    expires_at TEXT NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mcp_user_connect_codes (
    code_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    expires_at TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS user_karma_state (
    user_id INTEGER PRIMARY KEY,
    score INTEGER NOT NULL DEFAULT 70,
    sleep_debt INTEGER NOT NULL DEFAULT 0,
    food_debt INTEGER NOT NULL DEFAULT 0,
    tasks_debt INTEGER NOT NULL DEFAULT 0,
    hygiene_debt INTEGER NOT NULL DEFAULT 0,
    sleep_streak INTEGER NOT NULL DEFAULT 0,
    food_streak INTEGER NOT NULL DEFAULT 0,
    tasks_streak INTEGER NOT NULL DEFAULT 0,
    hygiene_streak INTEGER NOT NULL DEFAULT 0,
    last_event_summary TEXT DEFAULT '',
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS karma_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    local_date TEXT NOT NULL,
    domain TEXT NOT NULL,
    event_type TEXT NOT NULL,
    delta INTEGER NOT NULL,
    score_after INTEGER NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS pulse_checkins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    local_date TEXT NOT NULL,
    slot_key TEXT NOT NULL,
    domain TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    ping_count INTEGER NOT NULL DEFAULT 0,
    snooze_count INTEGER NOT NULL DEFAULT 0,
    scheduled_at_utc TEXT NOT NULL,
    next_ping_at_utc TEXT NOT NULL,
    last_ping_at_utc TEXT,
    resolved_at_utc TEXT,
    card_chat_id INTEGER,
    card_message_id INTEGER,
    meta_json TEXT DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, local_date, slot_key),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS user_profile_memory (
    user_id INTEGER PRIMARY KEY,
    portrait_text TEXT NOT NULL DEFAULT '',
    patterns_json TEXT NOT NULL DEFAULT '[]',
    dialog_history_json TEXT NOT NULL DEFAULT '[]',
    last_refreshed_at TEXT,
    events_seen_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS meal_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    household_id INTEGER,
    plan_date TEXT NOT NULL,
    meal_slot TEXT NOT NULL,
    title TEXT NOT NULL,
    recipe_id TEXT DEFAULT '',
    time_minutes INTEGER DEFAULT 20,
    ingredients_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'planned',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, plan_date, meal_slot),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS user_recipes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    household_id INTEGER,
    recipe_key TEXT NOT NULL,
    title TEXT NOT NULL,
    desc TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    base_servings INTEGER NOT NULL DEFAULT 2,
    time_minutes INTEGER NOT NULL DEFAULT 20,
    ingredients_json TEXT NOT NULL DEFAULT '[]',
    steps_json TEXT NOT NULL DEFAULT '[]',
    nutrition_json TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'ai_chef',
    source_label TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, recipe_key),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS meal_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    local_date TEXT NOT NULL,
    meal_slot TEXT NOT NULL DEFAULT 'snack',
    title TEXT NOT NULL,
    recipe_id TEXT NOT NULL DEFAULT '',
    servings REAL NOT NULL DEFAULT 1.0,
    kcal REAL NOT NULL DEFAULT 0,
    protein_g REAL NOT NULL DEFAULT 0,
    fat_g REAL NOT NULL DEFAULT 0,
    carbs_g REAL NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS workout_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    local_date TEXT NOT NULL,
    title TEXT NOT NULL,
    focus_area TEXT NOT NULL DEFAULT 'full_body',
    duration_min INTEGER NOT NULL DEFAULT 5,
    equipment_used TEXT NOT NULL DEFAULT '',
    intensity TEXT NOT NULL DEFAULT 'easy',
    kcal_burned INTEGER NOT NULL DEFAULT 0,
    is_lazy_start INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS nutrition_lookup_cache (
    query_key TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    per_100g_json TEXT NOT NULL DEFAULT '{}',
    serving_g REAL NOT NULL DEFAULT 0,
    kcal_serving REAL NOT NULL DEFAULT 0,
    protein_g REAL NOT NULL DEFAULT 0,
    fat_g REAL NOT NULL DEFAULT 0,
    carbs_g REAL NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_food_products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    name_key TEXT NOT NULL,
    title TEXT NOT NULL,
    brand TEXT NOT NULL DEFAULT '',
    per_100g_json TEXT NOT NULL DEFAULT '{}',
    default_serving_g REAL NOT NULL DEFAULT 100,
    source TEXT NOT NULL DEFAULT 'label',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, name_key),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS pending_meal_clarifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL DEFAULT 0,
    local_date TEXT NOT NULL,
    raw_text TEXT NOT NULL,
    title TEXT NOT NULL,
    meal_slot TEXT NOT NULL DEFAULT 'snack',
    estimated_json TEXT NOT NULL DEFAULT '{}',
    question TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    source TEXT NOT NULL DEFAULT 'text',
    inbox_message_id INTEGER,
    created_at TEXT NOT NULL,
    auto_commit_after TEXT NOT NULL,
    resolved_meal_id INTEGER,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS wardrobe_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'top',
    color TEXT NOT NULL DEFAULT '',
    seasons_json TEXT NOT NULL DEFAULT '["all"]',
    styles_json TEXT NOT NULL DEFAULT '["casual"]',
    warmth INTEGER NOT NULL DEFAULT 2,
    telegram_file_id TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'clean',
    wear_count INTEGER NOT NULL DEFAULT 0,
    last_worn_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS life_vault_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    household_id INTEGER,
    kind TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'personal',
    title TEXT NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    details TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    meta_json TEXT NOT NULL DEFAULT '{}',
    telegram_file_id TEXT NOT NULL DEFAULT '',
    event_date TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS agent_profiles (
    user_id INTEGER PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    proactive_enabled INTEGER NOT NULL DEFAULT 0,
    city TEXT NOT NULL DEFAULT 'Москва',
    city_is_custom INTEGER NOT NULL DEFAULT 0,
    hobbies_json TEXT NOT NULL DEFAULT '["чтение","прогулка","музыка"]',
    culture_interests_json TEXT NOT NULL DEFAULT '["выставки","кино","театр","концерты","лекции"]',
    pace TEXT NOT NULL DEFAULT 'balanced',
    schedule_style TEXT NOT NULL DEFAULT 'timeline',
    focus_block_min INTEGER NOT NULL DEFAULT 50,
    rest_block_min INTEGER NOT NULL DEFAULT 20,
    last_morning_brief_date TEXT NOT NULL DEFAULT '',
    last_evening_review_date TEXT NOT NULL DEFAULT '',
    last_weekly_review_week TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS agent_day_blocks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    plan_date TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    duration_min INTEGER NOT NULL DEFAULT 30,
    block_kind TEXT NOT NULL DEFAULT 'task',
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'planned',
    source_type TEXT NOT NULL DEFAULT '',
    source_id TEXT NOT NULL DEFAULT '',
    playbook_json TEXT NOT NULL DEFAULT '{}',
    notified_at TEXT NOT NULL DEFAULT '',
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS user_calendar_connections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT 'Google Calendar',
    ics_url TEXT DEFAULT '',
    calendar_id TEXT DEFAULT 'primary',
    access_token TEXT DEFAULT '',
    refresh_token TEXT DEFAULT '',
    token_expires_at TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_sync_at TEXT,
    last_error TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, provider),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS calendar_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    source TEXT NOT NULL,
    external_uid TEXT NOT NULL,
    event_date TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    is_all_day INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL,
    location TEXT DEFAULT '',
    description TEXT DEFAULT '',
    is_busy INTEGER NOT NULL DEFAULT 1,
    pre_alert_sent INTEGER NOT NULL DEFAULT 0,
    alert_chat_id INTEGER,
    alert_message_id INTEGER,
    alert_end_utc TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, source, external_uid, event_date, start_time),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS gcal_oauth_states (
    state_token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    expires_at TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS desk_link_tokens (
    token TEXT PRIMARY KEY,
    desk_user_id TEXT NOT NULL,
    role TEXT NOT NULL,
    display_name TEXT NOT NULL,
    timezone TEXT NOT NULL,
    expires_at_utc TEXT NOT NULL,
    consumed_at_utc TEXT,
    consumed_by_user_id INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (consumed_by_user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS desk_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL UNIQUE,
    desk_user_id TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    linked_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS desk_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    desk_user_id TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    received_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS desk_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    event_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    priority TEXT NOT NULL,
    batch_key TEXT DEFAULT '',
    text TEXT NOT NULL,
    url TEXT DEFAULT '',
    button_label TEXT DEFAULT '',
    deliver_after_utc TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    sent_at TEXT,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS household_dinner_polls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    household_id INTEGER NOT NULL,
    created_by_user_id INTEGER NOT NULL,
    local_date TEXT NOT NULL,
    options_json TEXT NOT NULL,
    votes_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'open',
    winner_recipe_id TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS household_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    household_id INTEGER NOT NULL,
    from_user_id INTEGER NOT NULL,
    from_name TEXT NOT NULL DEFAULT '',
    to_user_id INTEGER,
    kind TEXT NOT NULL DEFAULT 'request',
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    response_note TEXT DEFAULT '',
    snooze_until_utc TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

_SCHEMA_TABLES_SQL = _CORE_TABLES_SQL + _LIFE_OS_TABLES_SQL

_SCHEMA_INDEXES_SQL = """
CREATE INDEX IF NOT EXISTS idx_mcp_oauth_tokens_client_type ON mcp_oauth_tokens(client_id, token_type);
CREATE INDEX IF NOT EXISTS idx_mcp_oauth_tokens_user_type ON mcp_oauth_tokens(user_id, token_type, revoked);
CREATE INDEX IF NOT EXISTS idx_mcp_oauth_codes_expires ON mcp_oauth_codes(expires_at);
CREATE INDEX IF NOT EXISTS idx_mcp_connect_codes_user ON mcp_user_connect_codes(user_id, used, expires_at);
CREATE INDEX IF NOT EXISTS idx_karma_events_user_date ON karma_events(user_id, local_date, id);
CREATE INDEX IF NOT EXISTS idx_pulse_checkins_due ON pulse_checkins(status, next_ping_at_utc);
CREATE INDEX IF NOT EXISTS idx_pulse_checkins_user_date_slot ON pulse_checkins(user_id, local_date, slot_key);
CREATE INDEX IF NOT EXISTS idx_meal_plans_user_date ON meal_plans(user_id, plan_date);
CREATE INDEX IF NOT EXISTS idx_user_recipes_user_updated ON user_recipes(user_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_meal_logs_user_date ON meal_logs(user_id, local_date);
CREATE INDEX IF NOT EXISTS idx_workout_logs_user_date ON workout_logs(user_id, local_date);
CREATE INDEX IF NOT EXISTS idx_calendar_events_user_date ON calendar_events(user_id, event_date, start_time);
CREATE INDEX IF NOT EXISTS idx_desk_tokens_expiry ON desk_link_tokens(expires_at_utc);
CREATE INDEX IF NOT EXISTS idx_desk_outbox_due ON desk_outbox(status, deliver_after_utc, priority);
CREATE INDEX IF NOT EXISTS idx_desk_outbox_batch ON desk_outbox(batch_key, status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_day_plan_items_external ON day_plan_items(user_id, external_key) WHERE external_key != '';
CREATE UNIQUE INDEX IF NOT EXISTS idx_schedule_events_external ON schedule_events(user_id, external_key) WHERE external_key != '';
CREATE INDEX IF NOT EXISTS idx_user_food_products_user ON user_food_products(user_id, name_key);
CREATE INDEX IF NOT EXISTS idx_pending_meals_user_status ON pending_meal_clarifications(user_id, status);
CREATE INDEX IF NOT EXISTS idx_pending_meals_due ON pending_meal_clarifications(status, auto_commit_after);
CREATE INDEX IF NOT EXISTS idx_wardrobe_user_status ON wardrobe_items(user_id, status, category);
CREATE INDEX IF NOT EXISTS idx_life_vault_user_kind ON life_vault_items(user_id, kind, status);
CREATE INDEX IF NOT EXISTS idx_life_vault_hh_kind ON life_vault_items(household_id, kind, status);
CREATE INDEX IF NOT EXISTS idx_agent_blocks_user_date ON agent_day_blocks(user_id, plan_date, start_time);
CREATE INDEX IF NOT EXISTS idx_agent_blocks_notify ON agent_day_blocks(plan_date, status, notified_at);
CREATE INDEX IF NOT EXISTS idx_hh_polls_hh_date ON household_dinner_polls(household_id, local_date, status);
CREATE INDEX IF NOT EXISTS idx_hh_reqs_hh_status ON household_requests(household_id, status, kind);
CREATE INDEX IF NOT EXISTS idx_household_requests_status_snooze ON household_requests(status, snooze_until_utc);
CREATE INDEX IF NOT EXISTS idx_pantry_user_active ON pantry_items(user_id, is_active);
CREATE INDEX IF NOT EXISTS idx_pantry_household_active ON pantry_items(household_id, is_active);
CREATE INDEX IF NOT EXISTS idx_shopping_household_bought ON shopping_list(household_id, is_bought);
CREATE INDEX IF NOT EXISTS idx_shopping_user_scope_bought ON shopping_list(user_id, scope, is_bought);
CREATE INDEX IF NOT EXISTS idx_inbox_messages_user_id ON inbox_messages(user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_inbox_messages_chat_msg ON inbox_messages(chat_id, telegram_message_id);
CREATE INDEX IF NOT EXISTS idx_inbox_messages_status_updated ON inbox_messages(status, updated_at);
CREATE INDEX IF NOT EXISTS idx_inbox_actions_msg ON inbox_actions(inbox_message_id);
CREATE INDEX IF NOT EXISTS idx_inbox_actions_target ON inbox_actions(user_id, target_table, target_id);
CREATE INDEX IF NOT EXISTS idx_journal_entries_user_type_date ON journal_entries(user_id, entry_type, entry_date DESC);
CREATE INDEX IF NOT EXISTS idx_expenses_user_created ON expenses(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_expenses_household_created ON expenses(household_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_custom_reminders_active_user ON custom_reminders(is_active, user_id);
CREATE INDEX IF NOT EXISTS idx_custom_reminders_active_sent ON custom_reminders(is_active, last_sent_date);
CREATE INDEX IF NOT EXISTS idx_user_tasks_user_date ON user_tasks(user_id, routine_date);
CREATE INDEX IF NOT EXISTS idx_user_routines_user ON user_routines(user_id);
CREATE INDEX IF NOT EXISTS idx_routine_steps_user_type_active ON routine_steps(user_id, routine_type, is_active);
CREATE INDEX IF NOT EXISTS idx_regular_tasks_user_due ON regular_tasks(user_id, next_due_date);
CREATE INDEX IF NOT EXISTS idx_meds_active_user ON meds(active, user_id);
CREATE INDEX IF NOT EXISTS idx_med_logs_user_date ON med_logs(user_id, plan_date);
CREATE INDEX IF NOT EXISTS idx_focus_sessions_end ON focus_sessions(end_sent, end_ts);
CREATE INDEX IF NOT EXISTS idx_focus_sessions_user_created ON focus_sessions(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_points_log_user_date ON points_log(user_id, local_date);
CREATE INDEX IF NOT EXISTS idx_day_plans_user_date ON day_plans(user_id, plan_date);
CREATE INDEX IF NOT EXISTS idx_day_plan_items_plan ON day_plan_items(plan_id);
CREATE INDEX IF NOT EXISTS idx_day_plan_items_user_done ON day_plan_items(user_id, done);
"""
