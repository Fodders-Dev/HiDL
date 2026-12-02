# HIDL_bot — Статус

- **Ветка:** `main` (после `3e3b536`)
- **Спринт:** 16 (`sprints/sprint16_optimization_refactor.md`) — Ночная оптимизация и рефакторинг
- **Сделано:**
  - **SQLite PRAGMAs и индексы (`db/database.py`):** добавлены `temp_store=MEMORY`, `cache_size=-16000`, `mmap_size=67108864` (для файловой БД) и 24 индекса `CREATE INDEX IF NOT EXISTS` на горячих таблицах.
  - **Планировщик и graceful shutdown (`scheduler/reminder.py`, `main.py`):** быстрые `SELECT 1 ... LIMIT 1` выходы в `_tick_meds` и `_tick_household_snoozes`, добавлены `/wardrobe` и `/vault` в `set_my_commands`, корректная остановка `aiosqlite` и сессий при `SIGTERM`.
  - **Delete-First (`handlers/talk.py`, `handlers/zones.py`, `handlers/pantry.py` снесены):** `/talk` перенесён в `handlers/start.py`, `ZONES`/`/zones` в `handlers/home_tasks.py`, `food:pantry` в `handlers/kitchen.py`, удалена `settings_menu_keyboard()` в `keyboards/common.py`.
  - **Модуляризация (`db/repos/*`):** выделены `common.py`, `recipes_repo.py`, `calendar_repo.py`, `nutrition_repo.py`, `wardrobe_repo.py`, `life_vault_repo.py` со 100% реэкспортом 387 символов в `db/repositories.py`.
  - **Чистота кода (`utils/time.py` + 41 файл):** добавлен `utc_now()`, удалены все продовые вызовы `.utcnow()`.
- **Проверка:** `python -m unittest discover -s tests -p "test_*.py"` (`251` OK) + `python -m tests.smoke` (`[SMOKE] OK`).
- **Следующие шаги:**
  1. Дальнейшая декомпозиция `db/repositories.py` и `services/kitchen_ai.py` при развитии разделов.
  2. Сведение оставшихся legacy-дублей (`handlers/guides.py`, `handlers/stats.py`) по `docs/hidl-object-map.md`.
- **Блокеры:** нет.
