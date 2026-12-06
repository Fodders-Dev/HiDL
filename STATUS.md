# HIDL_bot — Статус

- **Ветка:** `main` (`a76fbe7` — приоритетный рефакторинг и оптимизация M1–M4)
- **M1 (`db/database.py`, `db/repos/*`, `db/repositories.py`):**
  - Единый источник DDL в `init_db()` (индексы строго после `ensure_columns()`), идемпотентный `_ensure_table_columns()`, 4 новых индекса, быстрый `seed_routines` / `seed_knowledge`.
  - Завершена модуляризация `db/repos/*` (`common`, `users_repo`, `routines_repo`, `planning_repo`, `karma_pulse_repo`); `db/repositories.py` — тонкий фасад с 100% паритетом символов.
  - Батчинг: `ensure_user_tasks_for_date`, `sync_overdue_day_plan_items`, `upsert_pulse_checkin`, `complete_shopping_trip`, условный commit в `list_regular_tasks`, плюс batch-ридеры (`list_active_custom_reminders_with_users`, `list_wellness_users`, `list_wellness_map`, `list_pulse_checkins_range`, `list_users_by_ids`, `points_summary`, `list_category_expense_sums_map`).
- **M2 (`scheduler/reminder.py`, `services/pulse_service.py`, `services/context_builder.py`, `utils/today.py`, `services/day_agent_service.py`):**
  - Тики планировщика переведены на batch-выборки (`list_active_custom_reminders_with_users`, `list_wellness_users`, `list_users_by_ids`, `list_category_expense_sums_map`), pre-flight в `_tick_day_plan`, `utc_now()` в `_tick_life_vault_alerts`, публичный `hhmm_to_minutes` в `_tick_day_agent`.
  - `pulse_service`: `process_pulse_tick` (batch `list_wellness_map` + `list_pulse_checkins_range`, 0 записей при повторном тике) и `build_pulse_message` декомпозированы, импорт остаётся без `aiogram`.
  - `utils/today.py`, `context_builder.py`, `day_agent_service.py`: декомпозиция `render_today`, `format_context_for_llm`, `build_day_schedule`; переиспользование `wellness` / `karma_state` / `pantry_rows` / `journal_rows` и `points_summary`; исправлен баг `sqlite3.Row.get()` в `utils/today.py:294`.
- **M3 (`services/kitchen_ai.py`, `services/fitness_nutrition.py`, `handlers/kitchen.py`):**
  - Кэш каталога `recipes_core.json` + O(1) `get_recipe`, Delete-first делегаты в `handlers/kitchen.py`, предвычисленный индекс `generate_meal_plan`, кэш стемов КБЖУ, модульные `re.compile` и `wellness=` в `get_daily_nutrition_advice`.
- **M4 (`services/inbox_service.py`, `services/inbox_parser.py`):**
  - Декомпозиция `_persist_parsed_items`, `_build_query_response`, `_analyze_and_persist`, `_delete_action_target`, `parse_inbox_fallback`, `_apply_guardrails`; модульная компиляция всех инлайновых `re.*`.
- **Проверки и прод (`rodnya`):** `python -m unittest discover -s tests -p "test_*.py"` -> `293/293 OK` (`183.8s`), `[SMOKE] OK`; замеры B1–B4: `init_db` fresh `-81.6%` мс (`-35.3%` SQL), батч БД `-67.8%` SQL (`-85.2%` записей), тики планировщика `-96%..-98%` SQL, `render_today` `-36.0%` SQL (`-32.1%` мс), рецепты `-92.8%` мс, `generate_meal_plan` `-59.1%` мс, парсер `-16.3%` мс (`100%` паритет). На `rodnya` активны `hidl.service` и `hidl-mcp.service`, `BACKUP_QUICK_CHECK: ok`, `36` прод-тестов `OK`, `[SMOKE] OK`, `PROD_DB_QUICK_CHECK: ok`; живое QA `/today`, `/agent`, `/pantry` на `@HiDL_bot` (`3/3 PASS`, чистый `journalctl`).
- **Блокеры:** нет.
