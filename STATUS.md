# HIDL_bot — Статус

- **Ветка:** `main` (Спринт 18 `057a99c` — Личный Агент / Продюсер дня `Day Agent`)
- **Сделано в Спринте 18:**
  - Схема и репозиторий: таблицы `agent_profiles` и `agent_day_blocks` в `db/database.py`, модуль `db/repos/day_agent_repo.py` со 100% реэкспортом в `db/repositories.py`.
  - Движок (`services/day_agent_service.py`): автосборка непересекающегося графика `HH:MM–HH:MM` (дела, еда, спорт, быт, хобби и отдых), плейбуки вкатывания и 100% выполнения (LLM + офлайн-fallback), культурный консьерж и синхронизация с `day_plan_items`/`regular_tasks`.
  - Точки входа и планировщик: `/agent` (`handlers/day_agent.py`), `⚙ Ещё`, `🗓 Расписание`, `/today`, свободные запросы чата (`agent`/`culture`) и крон `_tick_day_agent` (авто-пинки по умолчанию выключены).
- **Проверки и прод (`rodnya`):** `261` локальный тест `OK` + `[SMOKE] OK`; на `rodnya` активны `hidl.service` и `hidl-mcp.service`, `10` прод-тестов `OK`, `[SMOKE] OK`, `PROD_DB_QUICK_CHECK: ok`; живое QA на `@HiDL_bot` в Telegram Web (`/agent`, плейбук, культура, настройки, CRUD блока, вопросы в чат) пройдено (`6/6 PASS`).
- **Блокеры:** нет.
