# Sprint 33 — Полная декомпозиция оставшихся 11 монолитов

## Цель
За один проход разложить все 11 оставшихся крупных файлов HiDL в чистые доменные sibling-модули (55 новых модулей) без изменения поведения, со 100% реэкспортом всех публичных и `_`-приватных символов на исходных фасадах, полной совместимостью с `unittest.mock.patch` (через `_hub()`) и соблюдением всех инвариантов проекта.

## До → После (строки кода на диске)

| Фасад (монолит) | До | После | Дельта | Новые модули (+ существующие sibling) |
|---|---:|---:|---:|---|
| `services/inbox_service.py` | 4 670 | 256 | **-4 414** | `inbox_meal_stt.py` (462), `inbox_persist_core.py` (765), `inbox_persist_life.py` (601), `inbox_dialog.py` (209), `inbox_queries_food.py` (617), `inbox_queries.py` (541), `inbox_actions.py` (546), `inbox_pipeline.py` (1 075) + `inbox_formatting.py` (612), `inbox_pantry_helpers.py` (184), `inbox_rollback.py` (269) |
| `handlers/kitchen.py` | 4 114 | 373 | **-3 741** | `kitchen_common.py` (472), `kitchen_shop.py` (308), `kitchen_recipes.py` (943), `kitchen_cooking.py` (652), `kitchen_mealplan.py` (386), `kitchen_fridge.py` (690), `kitchen_import_chef.py` (758) |
| `services/inbox_parser.py` | 3 344 | 264 | **-3 080** | `inbox_temporal.py` (455), `inbox_signals.py` (744), `inbox_cleaners.py` (504), `inbox_guardrails.py` (600), `inbox_offline_llm.py` (1 200) |
| `services/kitchen_ai.py` | 3 206 | 208 | **-2 998** | `kitchen_recipes.py` (773), `kitchen_meal_plan.py` (861), `kitchen_adapt_chef.py` (408), `kitchen_cart.py` (402), `kitchen_recipe_import.py` (811) + `kitchen_matching.py` (1 443) |
| `services/fitness_nutrition.py` | 3 071 | 199 | **-2 872** | `nutrition_catalog.py` (797), `nutrition_labels.py` (563), `nutrition_meal_parser.py` (973), `fitness_scale.py` (433), `fitness_workouts.py` (388) + `coach_knowledge.py` (327), `nutrition_web.py` (565) |
| `mcp_server/tools.py` | 2 552 | 95 | **-2 457** | `tools_common.py` (131), `tools_read.py` (685), `tools_write.py` (336), `tools_life.py` (748), `tools_registry.py` (793) |
| `services/day_agent_service.py` | 2 352 | 86 | **-2 266** | `day_agent_windows.py` (507), `day_agent_planner.py` (929), `day_agent_playbooks.py` (577), `day_agent_actions.py` (439) |
| `scheduler/reminder.py` | 2 151 | 139 | **-2 012** | `jobs_core.py` (434), `jobs_routines.py` (487), `jobs_wellness.py` (646), `jobs_proactive.py` (623) + `helpers.py` (84) |
| `services/calendar_service.py` | 2 029 | 82 | **-1 947** | `calendar_ics.py` (544), `calendar_gcal.py` (473), `calendar_events.py` (764), `calendar_alerts.py` (323) |
| `services/pulse_service.py` | 1 851 | 92 | **-1 759** | `pulse_slots.py` (217), `pulse_cards.py` (336), `pulse_checkins.py` (894), `pulse_engine.py` (490) + `pulse_copy.py` (436) |
| `db/database.py` | 1 762 | 146 | **-1 616** | `schema_core.py` (520), `schema_life_os.py` (498), `migrations.py` (283), `seeds.py` (353) |

**Итого по фасадам:** `31 102 → 1 940` строк (`-29 162`, **-93.8%**), 55 новых модулей, 0 удалённых `.py` файлов.

## Ключевые архитектурные детали
- **M1 (`db/database.py`, `scheduler/reminder.py`, `mcp_server/tools.py`):** схема разделена на `schema_core.py` и `schema_life_os.py` с побайтовым сохранением `_SCHEMA_TABLES_SQL` и `_SCHEMA_INDEXES_SQL`; `ReminderScheduler` собран из 4 миксинов (все 42 метода, ленивый импорт `independent_connection` в `_tick_desk_outbox`); `mcp_server/tools*.py` полностью свободны от `aiogram` при импорте, с сохранением проверок `user_id == owner_id` и изоляции `student`.
- **M2 (`pulse_service.py`, `calendar_service.py`, `day_agent_service.py`):** `pulse_service` + все `pulse_*.py` и `calendar_*.py` остаются `aiogram`-free при импорте; патч-таргеты на фасадах (`compute_daily_slots`, `get_gcal_settings`, `_default_*`, `utc_now`) резолвятся через `_hub()`.
- **M3 (`fitness_nutrition.py`, `kitchen_ai.py`):** сохранена динамическая подмена `RECIPES_FILE`, `default_llm_client`, `LLMClient`, `parse_meal_input`, `parse_smart_scale_input`, `parse_cart_input`, `generate_ai_recipes_from_pantry`, `get_meal_plan_view`.
- **M4 (`handlers/kitchen.py`):** 80 регистраций на `router` сохранены в точном исходном порядке, сохранены алиасы идентичности (`load_recipes`, `get_recipe`, `_recipe_allowed_for_profile`, `get_quick_recipes` из `kitchen_ai`) и TTL-контейнеры.
- **M5 (`inbox_parser.py`, `inbox_service.py`):** ациклический порядок зависимостей (`inbox_meal_stt` ← `inbox_persist_life` ← `inbox_persist_core`; `inbox_pipeline` ← `inbox_actions` через `_hub()`) и сохранение всех патч-таргетов тестов.

## Верификация
- Инварианты: 0 `utcnow(`, 100% паритет `db/repositories.py`, 0 циклических импортов, 0 `aiogram` при импорте `pulse_service`/`pulse_copy`/`mcp_server`, 0 новых `.db*`/`.wal`/`.shm`.
- Итоги финального локального прогона (Gate 1/2) и продакшен-верификации на `rodnya` — см. [STATUS.md](../STATUS.md).
