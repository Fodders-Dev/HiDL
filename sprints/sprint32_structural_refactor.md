# Sprint 32 — Структурный рефакторинг монолитов и фикс `stop-sigterm`

## Цель
Безопасная, без изменения поведения, декомпозиция 5 самых крупных файлов HiDL в чистые sibling-модули со 100% обратной совместимостью реэкспортов (включая приватные `_`-хелперы, используемые в тестах) и устранение `stop-sigterm` зависания в `main.py`.

## До → После (строки кода)

| Монолит | До | После | Дельта | Вынесенные модули |
|---|---:|---:|---:|---|
| `services/inbox_service.py` | 5 620 | 4 670 | **-950** | `inbox_formatting.py` (612), `inbox_pantry_helpers.py` (184), `inbox_rollback.py` (269) |
| `services/kitchen_ai.py` | 4 553 | 3 206 | **-1 347** | `kitchen_matching.py` (1 443) |
| `services/pulse_service.py` | 2 255 | 1 851 | **-404** | `pulse_copy.py` (436) |
| `scheduler/reminder.py` | 2 211 | 2 151 | **-60** | `scheduler/helpers.py` (84) |
| `services/ea_agent_service.py` | 1 534 | 1 057 | **-477** | `ea_agent_schemas.py` (564) |
| `main.py` | 239 | 252 | +13 | тайминги шагов shutdown, `shutdown_asyncgens(timeout=2.0)`, безусловный `os._exit(0)` при `exit_on_lingering=True` |

## Ключевые детали
- **`services/inbox_service.py`:** вынесены форматирование/клавиатуры (`inbox_formatting.py`), парсинг кладовки и слотов (`inbox_pantry_helpers.py`) и все 18 `_rollback_*` обработчиков (`inbox_rollback.py`).
- **`services/kitchen_ai.py`:** 81/81 чистых функций/словарей/регексов матчинга и нормализации вынесены в `kitchen_matching.py` (0 DB/IO/`aiogram`).
- **`services/pulse_service.py`:** константы и билдеры текстов слотов вынесены в `pulse_copy.py`; оба модуля остаются полностью свободными от `aiogram` при импорте.
- **`scheduler/reminder.py`:** чистые константы и расчёты окон вынесены в `scheduler/helpers.py`; ID и расписание APScheduler не менялись.
- **`services/ea_agent_service.py`:** схемы инструментов, роутинг `should_use_ea_agent` и чистые валидаторы вынесены в `ea_agent_schemas.py`; дедуплицированы `_record_ea_action` и `_mark_action_executed`.
- **`main.py` (причина `stop-sigterm` → `SIGKILL`):** уходящий процесс Sprint 30 завершал `HiDL shutdown complete.` без lingering-потоков, но зависал после возврата (в `asyncio.run()` / `shutdown_asyncgens()` / `atexit`). Добавлены per-step тайминги shutdown, таймаут `2.0 с` на `shutdown_asyncgens()` и безусловный `os._exit(0)` после flush/shutdown логов в проде (`exit_on_lingering=True`; в тестах `False` остаётся чистым return).

## Верификация
- Инварианты: 0 `utcnow(`, 100% паритет `db/repositories.py`, 0 циклических импортов, 0 `aiogram` при импорте `pulse_service`/`pulse_copy`, 0 новых `.db*`/`.wal`/`.shm`.
- Локально: **Ran 400 tests in 160.590s -> OK**; `tests.smoke` → **`[SMOKE] OK`**.
- На `rodnya` — см. [STATUS.md](../STATUS.md).
