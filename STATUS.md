# HiDL Status

- **Релиз / Спринт:** Sprint 32 (`Структурный рефакторинг монолитов и фикс stop-sigterm`), выкачен на `rodnya` (`5fe066b`).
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
- Локально (`5fe066b`): полный сьют → **Ran 400 tests in 160.590s -> OK**; `tests.smoke` → **`[SMOKE] OK`**.
- На `rodnya` (`5fe066b`, Python 3.12): бэкап `/var/lib/hidl/backups/hidl_pre_sprint32.db` (`BACKUP_QUICK_CHECK: ok`); `RESTART_MS: 40124` (уходил процесс Sprint 31 `pid 236401`; новый безусловный `os._exit(0)` в `pid 237901` сработает со следующего рестарта); 5 целевых сьютов → **Ran 40 tests in 92.438s -> OK**; `tests.smoke` → **`[SMOKE] OK`**; `PROD_DB_QUICK_CHECK: ok`; профили `u1`/`u7` сохранены (`soft`, `omnivore`, `karma_enabled=0`, `affirm_enabled=0`, `anchors`, `u7.lunch`); `SERVICES_FINAL: active / active` (`Run polling for bot @HiDL_bot`, 0 tracebacks).
