# Как вносить изменения в HiDL

1. **Перед началом:**
   - Прочитай [AGENTS.md](./AGENTS.md), [STATUS.md](./STATUS.md) и актуальный спринт в `sprints/`.
   - Для изменений UX/сущностей сверься с [docs/hidl-object-map.md](./docs/hidl-object-map.md) (OOUX + CRUD × Роли + Delete-first) и [docs/architecture.md](./docs/architecture.md).
   - Не коммить `.env`, токены и локальные `*.db*` файлы.

2. **Локальный запуск:**
   - `python -m venv .venv` и активация `.venv`
   - `pip install -r requirements.txt`
   - `Copy-Item .env.example .env` и заполни `BOT_TOKEN`
   - `python main.py` (или `python -m tools.simulate_ui interactive` для UX-симулятора)

3. **Проверки перед пушем:**
   - `python -m unittest discover -s tests -p "test_*.py"`
   - `python -m tests.smoke`
   - В новых тестах используй `aiosqlite.connect(":memory:")` и `self.addAsyncCleanup(self.db.close)`.

4. **Стиль и инварианты кода:**
   - Маленькие целевые функции, бережный русский тон в женском роде от лица HiDL, даты `DD.MM.YYYY`, время `HH:MM`.
   - Текущее UTC-время получай через `utils.time.utc_now()` (в `db/*` — `datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)`), не используй `datetime.utcnow()`.
   - Строки SQLite приводи через `utils.rows.row_to_dict` / `rows_to_dicts`; новые доменные репозитории добавляй в `db/repos/*` с реэкспортом в `db/repositories.py`.

5. **Документация:**
   - При изменении модулей/схемы обнови `docs/architecture.md`; при добавлении команд — `/help` в `handlers/start.py` и `set_my_commands` в `main.py`; в конце сессии — `STATUS.md`.
