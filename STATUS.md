# HiDL Status

- **Релиз / Спринт:** Sprint 34 (`Гигиена ошибок, raw SQL → db/repos/*, консолидация утилит, ускорение test_sprint33`), выкачен на `rodnya` (`9766f33`).
- **Инварианты:** 0 `utcnow(`, 0 bare `except:`, 0 `repo._ru_stem`, 0 `.execute(` в `desk`/`oauth`/`analytics`, 100% паритет `db/repositories.py`, `aiogram`-free импорт (`pulse_*`, `mcp_server.oauth`).

## Что сделано в Sprint 34
1. **Исключения, `settings_select` и мёртвый код (`handlers/{settings,custom_reminders,pulse}.py`, `utils/today.py`, `services/inbox_meal_stt.py`):**
   - Удалены `debug_aiogram.py` и мёртвый UI-переключатель `legacy_pings_enabled` в `pulse.py`.
   - `handlers/settings.py`: 5 bare `except:` → 0, 8 broad → 0, raw `.edit_text()` → 0, `settings_select` разбит на 5 `_handle_settings_*`.
   - `custom_reminders.py` (17 broad → 0), `utils/today.py` (11 → 2 logged), `inbox_meal_stt.py` (5 silent → `log_debug`).
2. **Вынос raw SQL в `db/repos/*`:**
   - `db/repos/desk_repo.py` (32 функции ← 41 `.execute(`), `db/repos/analytics_repo.py` (4 ← 4), `db/repos/mcp_auth_repo.py` (+8 ← 10).
3. **Консолидация утилит, `llm_client.py` и `test_sprint33`:**
   - `utils/time.py` (`naive_utc`, `hhmm_to_min`, `min_to_hhmm`), `utils/texts.py` (`ru_stem`, `safe_json_dict`).
   - `llm_client.py` (`1 105 → 983L`, единый `_post_chat_completion_with_retry`).
   - `tests/test_sprint33_monolith_decomposition.py`: 90 холодных сабпроцессов → 11 (`~10.8s` локально).

## Проверки
- Локально (`9766f33`): полный сьют → **Ran 410 tests in 159.737s -> OK**; `tests.smoke` → **`[SMOKE] OK`**.
- На `rodnya` (`9766f33`, Python 3.12): бэкап `/var/lib/hidl/backups/hidl_pre_sprint34.db` (`BACKUP_QUICK_CHECK: ok`); `DEBUG_AIOGRAM_REMOVED: ok`; **`RESTART_MS: 2483`** (`shutdown complete in 0.392s`, `Deactivated successfully.`, 0 `SIGKILL`!); `test_sprint33_monolith_decomposition` → **Ran 10 tests in 100.472s -> OK** (`SPRINT33_PROD_MS: 157966`, было `464.7s`); 6 целевых сьютов → **Ran 47 tests in 33.764s -> OK**; `tests.smoke` → **`[SMOKE] OK`**; `PROD_DB_QUICK_CHECK: ok`; профили `u1`/`u7` сохранены; `SERVICES_FINAL: active / active` (`Run polling for bot @HiDL_bot`, 0 tracebacks).
