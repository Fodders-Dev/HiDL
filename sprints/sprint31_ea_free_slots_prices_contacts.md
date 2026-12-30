# Sprint 31 — Свободные окна календаря, сравнение цен, память людей/фактов и настройки из чата

## Контекст (Путь А, этап 2)
Развитие tool-calling EA-агента из Sprint 30 без новых таблиц БД и без выдуманных действий:
- Агент мог искать и переносить встречи, но не умел проверять **свободные окна** до предложения переноса.
- Не было **сравнения цен** на недостающие продукты из плана меню или свободного запроса.
- Контакты и долговременные факты о людях не хранились отдельно от счётчиков и не обогащали `draft_message`.
- Настройки (`tone`, `meal_profile`, `disabled_pulse_slots`, `pause_days`, `goal`) нельзя было предложить поменять через 1-тап подтверждение прямо в диалоге EA.
- Дополнительно закрыт баг конца месяца в `db/repos/planning_repo.py:500` (`min(28, ...)` зажимал 29–31 числа → 28).

## Что сделано

### 1. Свободные окна и фикс конца месяца (`db/repos/planning_repo.py`, `services/calendar_service.py`)
- `bills_due_soon`: `calendar.monthrange(today.year, today.month)[1]` вместо `min(28, ...)` — корректно обрабатывает 29–31 декабря и високосный/обычный февраль (`test_sprint24` снова зелёный).
- `search_events(...)` теперь также отдаёт `is_all_day` и `is_busy`.
- Добавлена `calendar_service.find_free_slots(db, user, date_str, duration_min=60, after_hhmm="", before_hhmm="", limit=6)`: owner-scoped поверх `calendar_events` + `schedule_events`, уважает таймзону, `wake_up_time`..`sleep_time` (включая `00:00`/`00:30`), пропускает all-day/незанятые события и сливает пересекающиеся интервалы.

### 2. Долговременная память людей и фактов (`services/context_builder.py`)
- `save_user_contact_or_fact(db, user_id, kind, key, value)` и `list_user_contacts_and_facts(portrait_text)`: хранят секцию `Люди и факты:` внутри существующего `user_profile_memory.portrait_text` (0 новых таблиц БД, дедупликация по ключу, лимит 20 записей, строгая изоляция `user_id == owner_id`).
- Секция сохраняется и при LLM-свёртке портрета, и в офлайн-фолбэке, и прокидывается в `format_context_for_llm`.

### 3. 4 новых EA-инструмента (`services/ea_agent_service.py`, `services/inbox_service.py`)
Итого **17 инструментов для взрослых / 15 для `student`** (границы `MAX_STEPS = 5`, `TOTAL_TIMEOUT_SEC = 25.0` сохранены):
- **`find_free_slots`** (чтение): системный промпт требует проверять окна до предложения переноса или записи встречи.
- **`compare_shopping_prices`** (чтение; **скрыт и заблокирован для `student`**): берёт нехватку из `kitchen_ai` (если `use_meal_plan=True` или запрос пуст), город пользователя (`agent_profiles.city`, фолбэк `Москва`), ищет варианты через `llm_client.search_web_json` (честно возвращает `ordered: False`).
- **`remember_contact_or_fact`** (безопасная запись): сохраняет контакт/факт и автоматически обогащает `draft_message` при совпадении получателя.
- **`propose_update_preference`** (`ea_update_pref`, через `awaiting_confirm`): валидирует `tone` (`soft`/`neutral`/`pushy`), `meal_profile` (`omnivore`/`normal`/`vegetarian`/`vegan`, **блок для `student`**), `disabled_pulse_slots` (пищевые слоты **блок для `student`**), `pause_days` (`0..14`), `goal` (`<= 200` символов). Подключён в `KIND_LABELS` / `EA_CONFIRM_KINDS` (`confirm_inbox_action` / `reject_inbox_action`).
- Расширен `should_use_ea_agent(text)` на свободные окна, сравнение цен, запоминание контактов/фактов и смену настроек (простые логи остаются на быстром пути).

## Верификация
- Добавлены `tests/test_sprint31_ea_free_slots_prices_contacts.py` (6 тестов); полный сьют **400/400** (все 394 прежних теста + `test_sprint24` + 6 новых) и `tests.smoke` → `[SMOKE] OK`.
- Прод-верификация на `rodnya` — см. [STATUS.md](../STATUS.md).
