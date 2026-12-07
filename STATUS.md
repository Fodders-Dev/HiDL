# HIDL_bot — Статус

- **Ветка:** `main` (подготовлен **Спринт 21** поверх `85bf56c`)
- **Спринт 21 — Умный продюсер дня v2 и защита от утаскивания задач:**
  - `services/day_agent_service.py`: `sync_overdue_day_plan_items` выполняется строго при `target_date <= today_str`; предпросмотр `/evening` (`build_evening_review`) передаёт `preview_extra_tasks` в памяти, не перетаскивая сегодняшние дела в завтра; зарезервирован утренний буфер сборов `MORNING_ROUTINE_MIN = 45` (`routine`) + убран фейковый `focus_prompt` у взрослого профиля.
  - Приоритизация важных и свежих дел (`<= 2 дн.`), дедупликация уборки, реальные окна для поручений/почты (`10:00–20:00`), декомпозиция ремонтов на 15-мин шаг «осмотр и список покупок», 15-мин быстрые задачи, LLM-уточнение `_plan_tasks_with_llm` с пробросом `context_note` в [handlers/day_agent.py](file:///c:/Fodder's/Fodder's%20Island/Fodder's%20Dev/HIDL_bot/handlers/day_agent.py) и плейбуки.
  - Естественная отмена дел в чате («планы сменились, … не берём») в `inbox_parser`, расширенный поиск по основам за `[today, tomorrow, -7d]` в `karma_pulse_repo.find_open_day_plan_item_by_title`, авто-инвалидация/удаление `planned`-блоков Агента дня из `inbox_service`, `day_plan` и `_needs_schedule_auto_sync`.
- **Предыдущие вехи (`Спринты 18–20`, `M1–M4`):** Агент дня, `/evening`, `/week`, пакетный разбор просрочки в `/pantry`, UI Rename/Edit, `Delete-first` `/shoplist`, MCP 2.0 Life OS (`app_keys.py`, 6 инструментов), чистый `SIGTERM` (`203–1002 мс`).
- **Проверки (локально):** `python -m unittest discover -s tests -p "test_*.py"` -> **304/304 OK** (`203.4s`), `python -m tests.smoke` -> `[SMOKE] OK`.
- **Блокеры:** выполняется коммит, пуш на `main`, деплой и восстановление `user_id=1` на `rodnya` + Live QA.
