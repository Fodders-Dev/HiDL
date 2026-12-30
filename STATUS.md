# HiDL Status

- **Релиз / Спринт:** Sprint 33 (`Полная декомпозиция 11 оставшихся монолитов`), выкачен на `rodnya` (`7f05b70`).
- **Инварианты:** 0 `utcnow(`, 100% паритет `db/repositories.py` (`406/406`), 0 циклических импортов, 0 `aiogram` в `pulse_service`/`pulse_copy`/`mcp_server` при импорте, 0 изменений поведения и схемы БД.

## Что сделано в Sprint 33
Разложены все 11 оставшихся монолитов (`31 102 → 1 940` строк фасадов, **55 новых модулей**, 100% реэкспорт публичных и `_`-приватных символов через `_hub()`):
1. **M1 (DB + Scheduler + MCP):** `db/database.py` (`1 762 → 146`), `scheduler/reminder.py` (`2 151 → 139`, 42 метода), `mcp_server/tools.py` (`2 552 → 95`, `aiogram`-free).
2. **M2 (Pulse + Calendar + Day Agent):** `pulse_service.py` (`1 851 → 92`), `calendar_service.py` (`2 029 → 82`), `day_agent_service.py` (`2 352 → 86`).
3. **M3 (Kitchen AI + Fitness/KBJU):** `kitchen_ai.py` (`3 206 → 208`), `fitness_nutrition.py` (`3 071 → 199`).
4. **M4 (Kitchen Handlers):** `handlers/kitchen.py` (`4 114 → 373`, 80 биндингов `router` в исходном порядке).
5. **M5 (Inbox Parser + Service):** `inbox_parser.py` (`3 344 → 264`), `inbox_service.py` (`4 670 → 256`).

Подробности по каждому модулю: [sprints/sprint33_monolith_decomposition.md](./sprints/sprint33_monolith_decomposition.md).

## Проверки
- **Локально (`7f05b70`, Gate 1 & Gate 2):** полный сьют → **Ran 410 tests in 226.658s -> OK**; `tests.smoke` → **`[SMOKE] OK`**; `UTCNOW: []`; `REPO_PARITY: 406/406`; 0 циклических импортов; 0 `.db*` артефактов; Gate 2 (3 Reviewers + 2 Challengers) → 0 замечаний.
- **На `rodnya` (`7f05b70`, Python 3.12):** бэкап `/var/lib/hidl/backups/hidl_pre_sprint33.db` (`BACKUP_QUICK_CHECK: ok`); чистый рестарт `os._exit(0)` (`HiDL shutdown complete in 1.075s.`, `Deactivated successfully`, 0 `stop-sigterm`/0 `SIGKILL`, `RESTART_MS: 18700`); 6 целевых сьютов → **Ran 40 tests in 464.718s -> OK**; `tests.smoke` → **`[SMOKE] OK`**; `PROD_DB_QUICK_CHECK: ok`; профили `u1`/`u7` сохранены (`soft`, `omnivore`, `karma_enabled=0`, `affirm_mode='off'`, `affirm_enabled=0`, `anchors`, `u7.lunch` выкл. и пауза до `2027-01-19`); `SERVICES_FINAL: active / active` (`Run polling for bot @HiDL_bot`, 0 tracebacks / 0 `TelegramConflictError`).
