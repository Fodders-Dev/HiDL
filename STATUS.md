# HIDL_bot — Статус

- **Ветка:** `main` (`0c43198` — фикс `Tuple` для Python 3.12 поверх Спринта 22 `455f95e`)
- **Сделано в Спринте 22 («Полировка живого дня и публичность»):**
  - **Карма и `/today` (`services/karma_service.py`, `utils/today.py`):** режим `alarm` отображается как `Режим спасения`; `давно не обновлялось` -> `пора обновить`; убрано дублирование названий регулярных дел в верхней сводке; добавлен `_clip_label` по границе слова и кнопка `[🧹 Хвосты (N)]` (`<= 2` кнопки/ряд).
  - **Пакетный разбор хвостов (`handlers/day_plan.py`, `handlers/day_agent.py`):** экран `dplan:stale_triage:{page}` (по 3 задачи) с действиями `✅ Выполнено`, `💡 В идеи`, `🗑 Выкинуть`, `💡 Все в Идеи` (`stale_all_idea_ask/do`), изоляцией `get_day_plan_item(db, uid, item_id)` и синхронизацией `sync_removed_day_plan_item`; `_save_plan` сбрасывает `planned`-блоки; в `/agent` единый счётчик `find_stale_tasks` + кнопка `[🧹 Разобрать хвосты (N)]`.
  - **Буферы расписания (`services/day_agent_service.py`):** 20-мин буфер дороги до очных событий (`_IN_PERSON_EVENT_RE`) и 15-мин буфер восстановления после тренировки перед фиксированными событиями (с фолбэком).
- **Предыдущие вехи:** `/impeccable onboard` (`ceafa6a`), `distill + clarify` (`6da3a85`), Спринты 18–21, `M1–M4`.
- **Проверки и прод (`rodnya`):**
  - Локально (`0c43198`): `python -m unittest discover -s tests -p "test_*.py"` -> **313/313 OK** (`200.401s`), `python -m tests.smoke` -> `[SMOKE] OK`.
  - На `rodnya`: `BACKUP_QUICK_CHECK: ok`, `PROD_DB_QUICK_CHECK: ok`, `RESTART_MS=5041`, `hidl.service` и `hidl-mcp.service` -> `active / active`, `20/20` прод-тестов `OK` (`9.473s`), `[SMOKE] OK`.
  - Live QA (`@HiDL_bot`, без мутаций): `/today` (`130ms`) и `/agent` (`88ms`) без ошибок в `journalctl`.
- **Блокеры:** нет.
