# HiDL Status

- **Релиз / Спринт:** Sprint 30 (`Реальный tool-calling EA-агент: руки и многошаговый цикл`), выкачен на `rodnya` (`c928486`).
- **Прод (`rodnya`, `2026-12-29`):** до Sprint 30 `active / active`, 0 трейсбеков, активность за 20 ч после Sprint 29 = `0` (`u1` до `2027-01-03`, `u7` до `2027-01-19`, тюнинг цел).

## Что сделано в Sprint 30
1. **Tool-calling клиент (`llm_client.py`):**
   - `ToolCall`, `ToolCompletionResult`, `LLMClient.complete_with_tools(...)` (OpenAI + DeepSeek/Qwen failover, ретраи, восстановление JSON, квота по `telegram_id`).
2. **Календарь: поиск и перенос (`db/repos/calendar_repo.py`, `db/repositories.py`, `services/calendar_service.py`):**
   - 6 owner-scoped repo-хелперов (100% паритет реэкспорта, сброс `pre_alert_sent=0`).
   - `search_events` (русский стемминг) и `reschedule_unified_event` (сохранение длительности, SQLite + GCal `PATCH`).
3. **Многошаговый EA-агент (`services/ea_agent_service.py`, `services/inbox_service.py`):**
   - `MAX_STEPS=5`, `TOTAL_TIMEOUT_SEC=25.0`, `should_use_ea_agent` (простые логи на быстром пути).
   - Read-инструменты (owner-scoped; `search_pantry_and_recipes` скрыт и заблокирован для `student`), безопасные записи (честный `draft_message` с `sent=False`) и подтверждаемые действия `ea_reschedule_event` / `ea_delete_event` / `ea_replan_week` через `confirm_inbox_action`/`reject_inbox_action`.

## Проверки
- Локально (`c928486`): полный сьют `394` теста (`387/388` старых OK; 1 не связанный баг конца месяца в `planning_repo.py:500` → `test_sprint24`); `test_sprint30_ea_agent_tools` + `test_refactor_m1_db_repos` → **Ran 14 tests in 5.745s -> OK**; `tests.smoke` → **`[SMOKE] OK`**.
- На `rodnya` (`c928486`, Python 3.12): бэкап `/var/lib/hidl/backups/hidl_pre_sprint30.db` (`BACKUP_QUICK_CHECK: ok`); `RESTART_MS: 15430` (`Deactivated successfully.`, без `SIGKILL`); 5 целевых сьютов → **Ran 35 tests in 49.323s -> OK**; `tests.smoke` → **`[SMOKE] OK`**; `PROD_DB_QUICK_CHECK: ok`; профили `u1`/`u7` сохранены (`soft`, `omnivore`, `karma_enabled=0`, `affirm_enabled=0`, `anchors`, `u7.lunch`); `SERVICES_FINAL: active / active` (`Run polling for bot @HiDL_bot`, 0 tracebacks).
