# HiDL Status

- **Релиз / Спринт:** Sprint 32 (`Структурный рефакторинг монолитов и фикс stop-sigterm`), финализация и деплой на `rodnya`.
- **Инварианты:** 0 `utcnow(`, 100% паритет `db/repositories.py`, 0 циклических импортов, 0 `aiogram` в `pulse_service`/`pulse_copy` при импорте, 0 изменений поведения и схемы БД.

## Что сделано в Sprint 32
1. **Декомпозиция 5 монолитов (фасады со 100% реэкспортом):**
   - `services/inbox_service.py` (`5 620 → 4 670`, `-950`) → `inbox_formatting.py` (612), `inbox_pantry_helpers.py` (184), `inbox_rollback.py` (269).
   - `services/kitchen_ai.py` (`4 553 → 3 206`, `-1 347`) → `kitchen_matching.py` (1 443, 81/81 символов).
   - `services/pulse_service.py` (`2 255 → 1 851`, `-404`) → `pulse_copy.py` (436).
   - `scheduler/reminder.py` (`2 211 → 2 151`, `-60`) → `scheduler/helpers.py` (84).
   - `services/ea_agent_service.py` (`1 534 → 1 057`, `-477`) → `ea_agent_schemas.py` (564).
2. **Фикс `stop-sigterm` (`main.py`):**
   - Per-step тайминги shutdown, `shutdown_asyncgens(timeout=2.0)` и безусловный `os._exit(0)` после flush/shutdown логов при `exit_on_lingering=True` (тестовый режим `False` без изменений).

## Проверки
- Локально: полный сьют → **Ran 400 tests in 160.590s -> OK**; `tests.smoke` → **`[SMOKE] OK`**.
- На `rodnya`: бэкап `hidl_pre_sprint32.db`, `RESTART_MS`, целевые тесты Python 3.12, `tests.smoke`, `PROD_DB_QUICK_CHECK: ok` и сохранность `u1`/`u7` — ожидает деплоя.
