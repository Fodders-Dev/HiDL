# Спринт 18 — Личный Агент / Продюсер дня (`Day Agent`)

**Дата:** 2026-12-04  
**Статус:** Закрыт. Реализация (`057a99c`), `261` локальный автотест, деплой на `rodnya` и живое QA в Telegram Web (`6/6 PASS`) пройдены.

## Что реализовано

1. **OOUX + Схема + Репозиторий (`db/database.py`, `db/repos/day_agent_repo.py`):**
   - Таблицы `agent_profiles` (город, увлечения, культурные интересы, темп дня `calm|balanced|intense`, длительность фокус/отдых-слотов, опциональные `proactive_enabled`) и `agent_day_blocks` (`HH:MM–HH:MM`, вид блока, статус, ссылка `source_type/source_id`, кэш `playbook_json`, `notified_at`).
   - Строго личный доступ (`user_id == owner_id`), полный CRUD и 100% реэкспорт в `db/repositories.py`.
2. **Движок планирования и продюсирования (`services/day_agent_service.py`):**
   - `build_day_schedule`: строит непересекающееся расписание `HH:MM–HH:MM` поверх окна `wake..sleep`, фиксированных событий календаря/`schedule_blocks`, `meal_plans`, `day_plan_items`, тренировок, быта и обязательных блоков **увлечений и отдыха**; при пересборке днём сохраняет `done`/`in_progress` блоки; адаптирован под режим `student`.
   - `get_or_build_playbook`: конкретные плейбуки вкатывания и доведения до 100% для еды, спорта (под `equipment_json`), задач, быта, хобби, отдыха, встреч и культуры с контекстными кнопками (`Открыть рецепт`, `Старт тренировки`, `Кафе фокуса`, `Культура`) + LLM-обогащением при наличии ключа.
   - `suggest_cultural_events`: 3 культурных/досуговых сценария под `city`, интересы, свободные окна календаря и `life_vault_items(kind='couple_wish')` без вымышленных URL и фейковых цен.
   - `complete_agent_block` и `shift_agent_block`: идемпотентное закрытие с начислением баллов и синхронизацией с `day_plan_items` / `regular_tasks`.
3. **Интерфейс, точки входа и планировщик:**
   - `handlers/day_agent.py`: `/agent` (`/producer`), `agent:hub`, `agent:now`, карточка плейбука, `➕ Добавить блок`, перенос `+15 мин`, редактирование названия/времени, 2-шаговое удаление, `🎭 Культура и досуг` (пин в график + сохранение в `Досуг пары`), настройки города/интересов/темпа/авто-пинков.
   - Точки входа: `main.py` (`/agent`), `handlers/start.py` (`/help`), `keyboards/common.py` (`⚙ Ещё`), `handlers/schedule.py`, `utils/today.py`, `services/inbox_parser.py` & `services/inbox_service.py` (`query_type="agent" | "culture"`).
   - `scheduler/reminder.py:_tick_day_agent`: 60с крон с быстрым выходом `LIMIT 1`, утренним обзором дня и старт-пушами блоков с соблюдением сна/паузы/тишины/созвонов.
4. **Автотесты:** `tests/test_sprint18_day_agent.py`.
