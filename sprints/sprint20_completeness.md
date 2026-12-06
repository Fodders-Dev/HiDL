# Спринт 20 — Закрытие недостатков (Трек A–D)

## Цель
Закрыть оставшиеся операционные, UX/CRUD, MCP 2.0 и продуктовые пробелы перед следующей фазой развития HiDL.

## Выполненные треки

### Трек A — Операционная гигиена и чистый `SIGTERM`
- `main.py`: `_shutdown_default_executor(loop)` + отсечка зависших сторонних non-daemon потоков на выходе, регистрация команд `/evening` и `/week`.
- `mcp_server/app_keys.py`, `mcp_server/app.py`, `mcp_server/oauth.py`: миграция строковых ключей `aiohttp` на типизированные `web.AppKey` (`NotAppKeyWarning: 0`).
- Удалены 10 забытых `test_crud_r8_*.db-shm/-wal` в корне; `.utcnow()` в `tools/batch_test.py`, `tools/simulate_ui.py` и 16 legacy-тестах заменены на UTC-aware время (`utcnow_warn: 0`).

### Трек B — UX/CRUD, `Delete-first` и паритет готовки
- `handlers/kitchen.py`, `utils/today.py`: пакетный разбор просрочки холодильника (`🧹 Разобрать просрочку` — списать 1 позицию, продлить `+3/+7 дн.`, очистить всё с подтверждением) из `/pantry` и `/today`.
- `handlers/day_plan.py`: `✏️ Переименовать` (`dplan:renmenu` / `dplan:ren`) с сохранением через `update_day_plan_item_title`.
- `handlers/inbox.py`: inline-редактирование текста записи дневника (`diary:edit` -> `update_journal_entry`).
- `keyboards/common.py`, `handlers/meds.py`, `handlers/home_tasks.py`: в `⚙ Ещё` добавлены `💊 Витамины` (`med:list`) и `📊 Итоги недели` (`stats:week`), в `🧹 Дом` добавлена `🧽 Зона недели` (`home:zones` поверх общей `_format_weekly_zone_text`).
- `handlers/guides.py` -> `handlers/kitchen.py`: удалён ручной `/shoplist` из `guides.py`, команда `/shoplist` переведена на `kitchen.send_shoplist`.
- `handlers/kitchen.py` (`kitchen:cook_done`): добавлены согласованное уведомление партнёров (`_notify_partners_after_cook`) и подсказки по добивке хвостов (`_build_tail_cleanup_rows`).

### Трек C — MCP 2.0 паритет Life OS
- `mcp_server/tools.py`: добавлены `hidl_get_day_agent`, `hidl_manage_day_agent`, `hidl_suggest_culture`, `hidl_get_wardrobe`, `hidl_get_life_vault`, `hidl_add_life_vault_item` с проверкой `owner_id == user_id` и принудительным `scope='personal'` для `health_doc`.

### Трек D — Живой цикл дня и недели
- `db/database.py`, `db/repos/day_agent_repo.py`: колонки `last_evening_review_date` и `last_weekly_review_week` в `agent_profiles` + миграция `_ensure_table_columns`.
- `services/day_agent_service.py`, `services/inbox_parser.py`, `services/inbox_service.py`: чат-корректировка расписания (сдвиг, замена на отдых, быстрый блок) и live web-афиша в `suggest_cultural_events` с офлайн-фолбэком.
- `handlers/day_agent.py`, `scheduler/reminder.py`: команда `/evening` (`🌙 Итог дня` / `🗓 На завтра`), перенос невыполненных дел, предсонный пуш в `_tick_day_agent`.
- `services/weekly_review_service.py`, `handlers/stats.py`, `handlers/start.py`, `scheduler/reminder.py`: `/week` + `stats:week` + воскресный тик `_tick_weekly_review` (в `student` скрыты траты и КБЖУ).

## Проверки
- `tests/test_sprint20_completeness.py` (`5/5 OK`), `python -m unittest discover -s tests -p "test_*.py"` -> `298/298 OK`, `python -m tests.smoke` -> `[SMOKE] OK`.
