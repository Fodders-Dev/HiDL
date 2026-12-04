# HIDL_bot — Статус

- **Ветка:** `main` (Спринт 18 — Личный Агент / Продюсер дня `Day Agent`)
- **Сделано в Спринте 18:**
  - Схема и репозиторий: таблицы `agent_profiles` и `agent_day_blocks` в `db/database.py`, модуль `db/repos/day_agent_repo.py` со 100% реэкспортом в `db/repositories.py`.
  - Движок (`services/day_agent_service.py`): автосборка непересекающегося графика `HH:MM–HH:MM` (дела, еда, спорт, быт, хобби и отдых), плейбуки вкатывания и 100% выполнения с LLM-обогащением и офлайн-fallback, культурный консьерж и синхронизация закрытия с `day_plan_items`/`regular_tasks`.
  - Точки входа и планировщик: `/agent` (`handlers/day_agent.py`), `⚙ Ещё`, `🗓 Расписание`, `/today`, запросы в чат (`agent`/`culture`) в `inbox_parser`/`inbox_service` и крон `_tick_day_agent`.
- **Проверки и прод (`rodnya`):** `4` целевых теста Спринта 18 прошли; выполняется полный прогон тестов перед деплоем и живым QA в Telegram Web.
- **Блокеры:** нет.
