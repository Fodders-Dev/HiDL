# Sprint 30 — Реальный tool-calling EA-агент («руки» и многошаговый цикл)

## Контекст (Путь А)
После честного бенчмарка «личный ассистент на зарплате» (HiDL = `2/10` EA, `8/10` логгер, `33` MCP-инструмента) решено дать боту настоящий многошаговый tool-calling цикл и минимальные «руки» без новых таблиц и без поддельных обещаний:
- `llm_client.py` умел только одношаговые `complete_text`/`complete_json`/`search_web_json`.
- `services/calendar_service.py` не имел поиска по встречам и `PATCH`/переноса (`reschedule`).
- `inbox_service.py` не умел многошагово читать контекст → предлагать перенос/перекройку недели → ждать 1-тап подтверждения → выполнять действие.

## Что сделано

### 1. Tool-calling клиент (`llm_client.py`)
- Добавлены датаклассы `ToolCall` и `ToolCompletionResult`.
- Добавлен `LLMClient.complete_with_tools(...)` (совместимый с OpenAI и DeepSeek/Qwen failover, ретраями, `content=None`, восстановлением битого JSON аргументов, проверкой дневной квоты по `telegram_id` и безопасным логированием). Существующие методы сохранены без изменений.

### 2. Поиск и перенос событий (`db/repos/calendar_repo.py`, `db/repositories.py`, `services/calendar_service.py`)
- В `calendar_repo.py` добавлены owner-scoped хелперы (`WHERE id = ? AND user_id = ?`, со сбросом `pre_alert_sent = 0` при обновлении) с 100% паритетом реэкспорта в `db/repositories.py`: `get_calendar_event`, `get_schedule_event`, `list_calendar_events_for_search`, `list_schedule_events_for_search`, `update_calendar_event_fields`, `update_schedule_event_fields`.
- `calendar_service.search_events(...)` ищет по `calendar_events` и `schedule_events` с русским стеммингом (`_ru_stem`), строго по `owner_id`.
- `calendar_service.reschedule_unified_event(...)` сохраняет длительность встречи, обновляет SQLite и отправляет GCal `PATCH /calendars/{cal_id}/events/{id}` (с аккуратным `gcal_synced`/`gcal_error` без падения и порчи БД).

### 3. Ограниченный многошаговый EA-агент (`services/ea_agent_service.py`, `services/inbox_service.py`)
- **Роутинг (`should_use_ea_agent`):** перенос/удаление/поиск встреч, перекройка недели и дедлайнов, черновики сообщений, веб-поиск/цены, поиск по дневнику и составные запросы идут в EA-цикл; простые логи (`«съел яблоко»`, `«встал!»`, `«купить молоко»`) остаются на быстром пути.
- **Ограничения:** `MAX_STEPS = 5`, `TOTAL_TIMEOUT_SEC = 25.0`, на финальном шаге `tool_choice="none"`, передаётся `user.get("telegram_id")` для квоты.
- **Инструменты (строго `user_id == owner_id`):**
  - *Чтение:* `get_today_snapshot`, `search_calendar_events`, `list_tasks`, `search_journal` (`is_deleted=0`), `search_pantry_and_recipes` (**исключён из схемы и заблокирован в исполнителе для `student`**), `web_search`.
  - *Безопасная запись:* `create_reminder`, `create_task`, `create_calendar_event`, `draft_message` (`sent: False` — бот честно возвращает черновик и не притворяется, что отправил).
  - *Через подтверждение (`status='awaiting_confirm'`):* `propose_reschedule_event` (`ea_reschedule_event`), `propose_delete_event` (`ea_delete_event`), `propose_replan_week` (`ea_replan_week` — перенос `day_plan_items` / `regular_tasks` на 7–14 дней).
- `services/inbox_service.py` вызывает `run_ea_agent(...)` при сконфигурированном LLM (с фолбэком на `analyze_inbox_text`, только если не создано действий) и подключает `ea_reschedule_event`/`ea_delete_event`/`ea_replan_week` к существующим `confirm_inbox_action`/`reject_inbox_action`.

## Верификация
- Добавлены `tests/test_sprint30_ea_agent_tools.py` (6 тестов: `complete_with_tools`, `search_events` + `reschedule_unified_event` + GCal `PATCH`, 3-шаговый E2E перенос + черновик + подтверждение, приватность `search_journal` + блок `student`, `propose_replan_week`, точность `should_use_ea_agent`).
- В полном сьюте (`394` теста) обнаружен не относящийся к Sprint 30 баг конца месяца в `db/repos/planning_repo.py:500` (`test_sprint24_full_modularity_audit_analytics.test_1_scheduler_module_and_karma_gating`: `min(28, ...)` зажимает 29 декабря к 28 числу). Оставлен вне скоупа.
- Целевой прогон и прод-верификация на `rodnya` — см. [STATUS.md](../STATUS.md).
