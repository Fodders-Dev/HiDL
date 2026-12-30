# HiDL Status

- **Релиз / Спринт:** Sprint 34 (`Гигиена ошибок, raw SQL → db/repos/*, консолидация утилит, ускорение test_sprint33`), финализация и деплой на `rodnya`.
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
- Локально: полный сьют → **Ran 410 tests in 159.737s -> OK**; `tests.smoke` → **`[SMOKE] OK`**.
- На `rodnya`: бэкап `hidl_pre_sprint34.db`, `rm -f debug_aiogram.py`, `RESTART_MS` (проверка `os._exit(0)`), `test_sprint33` speedup, 6 целевых сьютов, `tests.smoke`, `PROD_DB_QUICK_CHECK: ok` и сохранность `u1`/`u7` — ожидает деплоя.
