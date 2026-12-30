# HiDL Status

- **Релиз / Спринт:** Sprint 31 (`Свободные окна, цены, люди/факты и настройки из чата`), финализация и деплой на `rodnya`.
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
- Локально: полный сьют **400** тестов (`399/400` до правки имени ключа в `test_sprint31`; после правки `test_sprint31_ea_free_slots_prices_contacts` → **Ran 6 tests in 1.112s -> OK**); `tests.smoke` → **`[SMOKE] OK`**.
- На `rodnya`: бэкап `hidl_pre_sprint31.db`, целевые тесты Python 3.12, `tests.smoke`, `PROD_DB_QUICK_CHECK: ok`, `RESTART_MS` и сохранность `u1`/`u7` — ожидает деплоя.
