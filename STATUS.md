# HiDL Status

- **Релиз / Спринт:** Sprint 27 (`Тихий, нетоксичный и контекстный HiDL`), выкачен на `rodnya` (`c047a10`).
- **Аудит прода (`rodnya`, `2026-12-13..2026-12-26`):** техсостояние стабильно (`active / active`, `QUICK_CHECK: ok`, `0` ошибок приложения/MCP), но реальный usage упал (`WAU=1`, `DAU=0`, `15` апдейтов за 14д): бот спамил 6 слотами в день при `score=0`, `dinner` и `winddown` выстрелили одновременно `2026-12-25 23:12 MSK`, Наталья поставила паузу до `2027-01-19`, `30` `meal_plans` висели в `'planned'`, `2026-12-25 06:54` поймал `SIGKILL` на `SIGTERM`.

## Что сделано в Sprint 27
1. **Адаптивная тишина и коллапс слотов (`services/pulse_service.py`):**
   - При наложении слотов (`next_slot <= now + 45 мин`) более ранний слот тихо закрывается как `skipped` (фикс двойного выстрела `dinner` + `winddown`).
   - При `>= 4` игнорах на `>= 2` разных днях и `0` выполненных за 3 дня пульс автоматически включает тихую паузу на 7 дней с одним сообщением и кнопкой `▶️ Вернуть пульс` (`pause:resume`).
   - При `score=0` подавлен спам `«Карма: -5 → 0/100»`.
2. **Мягкие весы и фоновая гигиена меню (`scheduler/reminder.py`):**
   - `_tick_weight_prompt` пропускает пользователей в тишине пульса (`is_user_in_pulse_silence`) и не штрафует за пропуск весов при `score <= 0`.
   - `_tick_regular_tasks_hygiene` архивирует просроченные `meal_plans` (`plan_date < today`) в `'expired'` в фоне без открытия кухни.
3. **Пауза из жизненного контекста (`services/{inbox_parser,inbox_service}.py`, `handlers/pause.py`):**
   - `is_disrupted_routine_signal` ловит перелёты, дорогу, командировку и сбитый режим (с защитой от отрицаний/вопросов) и добавляет 1-тап кнопки `🧘 Пауза на 1 дн.` / `🧘 Пауза на 2 дн.` (`pause:quick:1|2`).
   - `pause_quick_action` и `_safe_answer` защищены от протухших callback.
4. **Чистый shutdown и снижение шума логов (`main.py`):**
   - `_TelegramPollingNoiseFilter` троттлит повторяющиеся транзиентные `Failed to fetch updates` / `Sleep for ...` ошибки (cooldown 600 с на маркер).
   - `start_polling(polling_timeout=10, handle_signals=True, close_bot_session=False)` исключает двойное закрытие сессии при `SIGTERM`.

## Проверки
- Локально: `utcnow_ok`; полный прогон `tests/test_*.py` — `373/374` (1 устаревшая дата `2026-12-13` в `test_m5_pulse_ux_mcp.py` исправлена на относительную); перепрогон `test_m5_pulse_ux_mcp` + `test_sprint27_quiet_hygiene_and_travel` → **Ran 13 tests in 2.625s -> OK**; `python -m tests.smoke` → **`[SMOKE] OK`**.
- На `rodnya` (`c047a10`, Python 3.12): бэкап `/var/lib/hidl/backups/hidl_pre_sprint27.db` (`BACKUP_QUICK_CHECK: ok`); `test_sprint27` + `test_m5` + `test_pulse_card_cleanup` + `test_sprint25` → **Ran 32 tests in 17.357s -> OK**; `tests.smoke` → **`[SMOKE] OK`**; `PROD_DB_QUICK_CHECK: ok`; `meal_plans` авто-архивированы (`[('expired', 30)]`); `USER1_MEAL_PROFILE: ('vegan',)`; `SERVICES_FINAL: active / active` (`Run polling for bot @HiDL_bot`).
