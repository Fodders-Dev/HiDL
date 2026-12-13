# HiDL Status

- **Релиз / Спринт:** Sprint 26 (`cdc7282` on `main`), глубокий аудит прода и повышение интеллекта HiDL, выкачен на `rodnya`.
- **Продакшен (`rodnya`, `130.12.46.239`):**
  - `hidl.service` и `hidl-mcp.service` → `active / active`, `Run polling for bot @HiDL_bot`, `Recovered 2 stuck inbox_messages on startup`, 0 `DeprecationWarning` / traceback'ов.
  - Бэкап `/var/lib/hidl/backups/hidl_pre_sprint26.db` (`BACKUP_QUICK_CHECK: ok`), продовая БД `PROD_DB_QUICK_CHECK: ok`, `SPRINT26_COLS_PRESENT: True`.
  - Инвариант `wellness_settings.meal_profile='vegan'` (`user_id=1`) сохранён; `agent_profiles.city` для `user_id=7` (`Asia/Novosibirsk`) автоматически выровнен на `'Новосибирск'`.

## Что сделано в Sprint 26 (M1–M5)
1. **M1 (БД и APScheduler):**
   - 100% паритет `db/repositories.py`, `city_is_custom` + `sync_agent_city_for_timezone`, атомарный lock+claim `rollover_unfinished_day_plan_items`, проверка `user_id` в `mark_day_plan_item_done`.
   - `postpone_regular_task` от `max(current_due, today)` + `_tick_regular_tasks_hygiene`, восстановление зависших `inbox_messages`, `dialog_history_json` в `user_profile_memory`, `misfire_grace_time=300` + `_run_job_guarded` + async heartbeat.
2. **M2 (NL, STT и диалог):**
   - Мульти-клаузы `#150`/`#143` (`HH:MM.` сплит, `meal_times` merge, `activity_level`, без записи в `diary` и без изменения `meal_profile`), NL срок годности (`pantry_expiry`, `#138`), STT `prompt_hint` + фонетический словарь (`мута` → `нут` с защитой коротких слов).
   - Персистентный диалог (`да`/`нет`/`выбираю`/`я так всегда ем!`), `'failed'`-защита инбокса, `student`-изоляция `context_builder`, Delete-first `handlers/natural.py`.
3. **M3 (Агент дня и проактивность):**
   - Перенос ночного `sleep_time` (`00:30`+) во всех операциях и сдвигах, пост-буфер встреч `15м`, учёт `meal_times`, спокойный `anchors`, группировка и амнистия `>14д` хвостов.
   - Проактивный `advice_service` (просрочка, `'expired'` меню, 3+ пропуска) и 1-тап `pulse:slot_off` в `/week`.
4. **M4 (Кухня, холодильник и КБЖУ):**
   - Исключение просрочки из `have`, `+10` бонуса, адаптации, списания и экспорта; авто-архивация прошлых `meal_plans` (`'expired'`).
   - Строгая изоляция `vegan` от мясных/молочных блюд партнёра, словарный и привычный разбор в `fitness_nutrition`.
5. **M5 (Пульс, Карма, UX и MCP):**
   - `SLOT_MAX_AGE` (`#10892`), окна `105м/120м` (`#10884`/`#116`), баланс кармы (`-5`/`-2`/`+4..+6`) + динамический `grace_refund`, 1-тап `pulse:slot_off:<slot>` и `is_student` в `cb_pulse_hygiene`.
   - `more:menu(user)`, `food:plate` → `nutrition.render_kbju_card`, `utils/today` амнистия `ancient_stale`, `mcp_server` `user_id` ownership и чистый shutdown без `DeprecationWarning`.

## Проверки
- Локально (Gate 1): `python -m unittest discover -s tests -p "test_*.py"` → **Ran 368 tests in 302.289s -> OK**; `python -m tests.smoke` → **`[SMOKE] OK`**; `tools.simulate_ui` (`onboarding`, `morning_routine`, `natural_language`) → OK; `utcnow_ok`, `parity_ok`.
- На `rodnya` (Python 3.12): `test_m1..m5` + `test_challenger_shard1..3_regressions` → **Ran 40 tests in 24.117s -> OK**; `python -m tests.smoke` → **`[SMOKE] OK`**.
