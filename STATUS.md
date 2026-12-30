# HiDL Status

- **Релиз / Спринт:** Sprint 31 (`Свободные окна, цены, люди/факты и настройки из чата`), выкачен на `rodnya` (`a62f758`).
- **Прод (`rodnya`, `2026-12-30`):** ночная проверка после Sprint 30 — `active / active`, uptime `2w 2d 20h`, RAM `915/5924 MB`, 0 трейсбеков, активность `0` (`u1` до `2027-01-03`, `u7` до `2027-01-19`; заглушки `u4`/`u5` на авто-паузе до `2027-01-27`).

## Что сделано в Sprint 31
1. **Свободные окна и фикс конца месяца (`db/repos/planning_repo.py`, `services/calendar_service.py`):**
   - `bills_due_soon`: `calendar.monthrange` вместо `min(28, ...)` (закрыт баг 29–31 дек. и фев., `test_sprint24` зелёный).
   - `is_all_day`/`is_busy` в `search_events` + owner-scoped `find_free_slots` (таймзона, сон/подъём, слияние занятых интервалов).
2. **Память людей и фактов (`services/context_builder.py`):**
   - `save_user_contact_or_fact` / `list_user_contacts_and_facts`: секция `Люди и факты:` (макс. 20, `owner_id`) в `user_profile_memory.portrait_text` (0 новых таблиц; сохраняется при LLM-свёртке и фолбэке).
3. **4 новых EA-инструмента (`services/ea_agent_service.py`, `services/inbox_service.py`):**
   - Итого **17 adult / 15 `student`**: `find_free_slots`, `compare_shopping_prices` (`ordered: False`, блок для `student`), `remember_contact_or_fact` (обогащает `draft_message`), `propose_update_preference` (`ea_update_pref`, через `awaiting_confirm`: `tone`, `meal_profile`, `disabled_pulse_slots`, `pause_days`, `goal`).

## Проверки
- Локально (`a62f758`): полный сьют **400** тестов (`399/400` до правки имени ключа в `test_sprint31`; после правки `test_sprint31_ea_free_slots_prices_contacts` → **Ran 6 tests in 1.112s -> OK**); `tests.smoke` → **`[SMOKE] OK`**.
- На `rodnya` (`a62f758`, Python 3.12): бэкап `/var/lib/hidl/backups/hidl_pre_sprint31.db` (`BACKUP_QUICK_CHECK: ok`); `RESTART_MS: 30633` (уходящий процесс Sprint 30 `pid 225179` снова поймал `stop-sigterm` timeout / `SIGKILL` без лога о lingering-потоках — отдельная техзадача); 5 целевых сьютов → **Ran 33 tests in 64.548s -> OK**; `tests.smoke` → **`[SMOKE] OK`**; `PROD_DB_QUICK_CHECK: ok`; профили `u1`/`u7` сохранены (`soft`, `omnivore`, `karma_enabled=0`, `affirm_enabled=0`, `anchors`, `u7.lunch`); `SERVICES_FINAL: active / active` (`Run polling for bot @HiDL_bot`, 0 tracebacks).
