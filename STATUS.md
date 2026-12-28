# HiDL Status

- **Релиз / Спринт:** Sprint 29 (`24ч память диалога, накопительный портрет, тёплый вход и чистый shutdown`), выкачен на `rodnya` (`c055a3b`).
- **Аудит и тюнинг прода (`rodnya`, `2026-12-28`):** за 36 ч после Sprint 28 — `active / active`, 0 трейсбеков, спам аффирмаций остановлен (`affirm_last_key` замер на `2026-12-27:8`), активность `0` (оба на паузе). С бэкапом `hidl_pre_profile_tune_20261228.db` (`ok`) настроены `u1` (`soft`, `omnivore`, `karma_enabled=0`, `affirm_enabled=0`, `anchors`, пауза до `2027-01-03`) и `u7` (создан `wellness_settings`: `soft`, `omnivore`, `09:00,20:00`, `affirm_enabled=0`; `disabled_pulse_slots_json=["lunch"]`, `karma_enabled=0`, `anchors`, пауза до `2027-01-19`).

## Что сделано в Sprint 29
1. **24ч диалог и накопительная память (`services/{inbox_service,inbox_parser,context_builder,weekly_review_service}.py`):**
   - `_DIALOG_TTL_SEC = 24 * 3600` (шорткаты ограничены `20 мин` по `ts`); убраны квитанции `«Бережно сохранила мысль в 📓 Дневник.»` на `chat`/`support`.
   - `extract_open_thread` + накопительный 3-секционный `portrait_text` (`Что важно:`, `Паттерны:`, `Открытые нити:`) в `user_profile_memory` (0 новых таблиц, owner-only + `student` изоляция); best-effort обновление в `weekly_review_service`.
2. **Тёплый `wake` и единое меню (`services/pulse_service.py`, `keyboards/common.py`, `handlers/menu.py`):**
   - `wake` подтягивает `open_thread` через `repo.get_or_create_profile_memory` (исправлен `AttributeError` на `get_user_profile_memory`), скрывает бейдж кармы при `karma_enabled=0` / `soft` / `alarm`.
   - `more_menu_keyboard` (8 кнопок) и `more_menu_expanded_keyboard` сведены в `keyboards/common.py`; дубли в `handlers/menu.py` удалены.
3. **Чистый shutdown (`main.py`):**
   - `_find_lingering_threads` отслеживает все non-main потоки (включая daemon-потоки пула) и вызывает `os._exit(0)` после flush логов; `BotCommand("agent", "Мой день и расписание")`.

## Проверки
- Локально (`c055a3b`): полный сьют `388` тестов (поймана и исправлена 1 прод-ошибка `get_user_profile_memory` + 2 фикстуры); целевой перепрогон 8 модулей → **Ran 61 tests in 15.535s -> OK**; `tests.smoke` → **`[SMOKE] OK`**.
- На `rodnya` (`c055a3b`, Python 3.12): бэкап `/var/lib/hidl/backups/hidl_pre_sprint29.db` (`BACKUP_QUICK_CHECK: ok`); `RESTART_MS: 14711` (`Deactivated successfully.`, без `SIGKILL`); 5 целевых сьютов → **Ran 42 tests in 39.132s -> OK**; `tests.smoke` → **`[SMOKE] OK`**; `PROD_DB_QUICK_CHECK: ok`; профили `u1`/`u7` сохранены (`soft`, `omnivore`, `karma_enabled=0`, `affirm_enabled=0`, `anchors`, `u7.lunch`); `SERVICES_FINAL: active / active` (`Run polling for bot @HiDL_bot`, 0 tracebacks).
