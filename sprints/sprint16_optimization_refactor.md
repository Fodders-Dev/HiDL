# Спринт 16 — Ночная оптимизация и рефакторинг

> **Статус:** Завершён (2026-12-03).

## Цели и выполненные треки

1. **SQLite PRAGMAs, индексы и ранние выходы планировщика (`db/database.py`, `scheduler/reminder.py`):**
   - В `connect()` включены `PRAGMA temp_store=MEMORY;`, `PRAGMA cache_size=-16000;` и `PRAGMA mmap_size=67108864;` (для файловых БД).
   - В `init_db()` добавлены 24 индекса `CREATE INDEX IF NOT EXISTS` на горячих таблицах (`pantry_items`, `shopping_list`, `inbox_messages`, `inbox_actions`, `journal_entries`, `expenses`, `custom_reminders`, `user_tasks`, `regular_tasks`, `meds`, `med_logs`, `focus_sessions`, `points_log`, `day_plans`, `day_plan_items`, `pulse_checkins`, `meal_logs`).
   - В `ReminderScheduler._tick_meds` и `_tick_household_snoozes` добавлены быстрые `SELECT 1 ... LIMIT 1` pre-flight выходы, исключающие холостое сканирование пользователей каждые 60 с.

2. **Корректный `SIGTERM`-выход и меню команд (`main.py`):**
   - В `_register_bot_commands` добавлены `/wardrobe` и `/vault`.
   - В `main()` `finally:` выстроен детерминированный порядок закрытия (`scheduler.shutdown(wait=False)` → отмена задач → `bot.session.close()` → `close_shared_sessions()` → `db_conn.close()` → при живом потоке `db_conn.stop()`), плюс логирование ошибок и зависших non-daemon потоков.

3. **Delete-First снос legacy-дублей:**
   - Команда `/talk` перенесена в `handlers/start.py`, `ZONES`/`/zones` — в `handlers/home_tasks.py`, callback `food:pantry` в `handlers/menu.py` сведён к `kitchen._build_fridge_payload`.
   - Удалены файлы `handlers/talk.py`, `handlers/zones.py`, `handlers/pantry.py` и неиспользуемая `settings_menu_keyboard()` в `keyboards/common.py`.
   - В `tests/smoke.py` добавлены `handlers.wardrobe` и `handlers.life_vault` вместо `handlers.talk`.

4. **Модуляризация репозитория (`db/repos/*` + фасад `db/repositories.py`):**
   - Из монолита `8 452` строк выделены `db/repos/common.py`, `recipes_repo.py`, `calendar_repo.py`, `nutrition_repo.py`, `wardrobe_repo.py`, `life_vault_repo.py` (`db/repositories.py` сокращён до `~6 080` строк и реэкспортирует все 387 символов без потери совместимости).

5. **Ликвидация `datetime.utcnow()` в продовом коде (`utils/time.py` + 41 файл):**
   - Добавлен `utc_now()` в `utils/time.py`; в `db/*`, `services/*`, `handlers/*`, `scheduler/*` и `utils/*` не осталось ни одного вызова `.utcnow()`.

## Проверка

- `tests/test_sprint16_optimization_and_refactor.py`: проверка PRAGMA, 24 индексов, 100% реэкспортов `db/repos/*`, Delete-first и отсутствия `.utcnow()` в продовом коде.
- Полный прогон `python -m unittest discover -s tests -p "test_*.py"` + `python -m tests.smoke`.
