# HIDL_bot — Статус

- **Ветка:** `main` (`Спринт 24 — Сквозная модульность, компактный /today, ревизия холодильника и аналитика` поверх `e60f630`)
- **Сделано в Спринте 24:**
  - **Планировщик и нулевая вина (`scheduler/reminder.py`, `services/{karma_service,pulse_service}.py`):** 10 фоновых тиков гейтятся по `is_module_enabled` (`family`, `wellness`, `home`, `kitchen`); при `karma_enabled=0` отключаются штрафные списания, долги и напоминания о пропущенных чек-инах.
  - **Сквозная согласованность (`handlers/{pulse,start}.py`, `services/{karma_service,day_agent_service,weekly_review_service,context_builder}.py`):** спокойный экран `🌙 Сон и ритм` при `karma_enabled=0`, фильтрация итогов вечера/недели, `/help` и системного промпта LLM по активным модулям и карме.
  - **Самооткрывающийся inbox (`services/inbox_service.py`, `handlers/settings.py`):** при захвате записи из отключённого взрослого модуля предлагается кнопка `➕ Подключить «Модуль»` (`settings:mod_enable:<key>`).
  - **Компактный `/today` (`db/database.py`, `db/repos/users_repo.py`, `utils/today.py`, `handlers/menu.py`):** настройка `users.today_compact` и быстрый переключатель `🗜 Коротко` / `📋 Подробно` (`today:view:compact` / `today:view:full`).
  - **Недельная ревизия холодильника (`db/repos/pantry_repo.py`, `handlers/kitchen.py`):** `🔄 Ревизия` (`kitchen:fridge_audit:{page}`) для продуктов старше 7 дней с кнопками `✅ Есть`, `🗑 Нет` и `✅ Всё актуально` с изоляцией `household`/`owner` и блокировкой `student`.
  - **Аналитика удержания и воронки (`services/analytics_service.py`, `tools/retention_report.py`, `handlers/stats.py`):** read-only CLI-отчёт и скрытая owner-команда `/admin_stats` (DAU/WAU, D2/D7, активные модули/режимы, объём событий за 7д).
- **Проверки:**
  - Локально: `python -m unittest discover -s tests -p "test_*.py"` -> **323/323 OK** (`199.309s`), `python -m tests.smoke` -> `[SMOKE] OK`.
  - Прод (`rodnya`): после выкатки — `hidl.service` / `hidl-mcp.service`, целевые тесты на Python 3.12, `tests.smoke`, `PRAGMA quick_check` и `python -m tools.retention_report`.
- **Блокеры:** нет.
