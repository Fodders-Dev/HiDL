# Sprint 29 — 24ч память диалога, накопительный портрет, тёплое утро и чистый shutdown

## Контекст и диагноз
После Sprint 28 бот перестал отталкивать токсичностью и спамом, но остались 4 барьера для добровольного ежедневного возврата и эксплуатации:
- **20-минутная амнезия:** `_DIALOG_TTL_SEC = 20 * 60` рвал диалог между утром и вечером, а `user_profile_memory.portrait_text` перезаписывался счётчиками без накопления открытых тем и паттернов.
- **Квитанции в живом чате:** ответы на `chat`/`support` обрастали сухим `«Бережно сохранила мысль в 📓 Дневник.»`.
- **Дубли меню и формальный `wake`:** `_calm_more_menu_keyboard` дублировал `keyboards/common.py`, а утренний `wake` не подхватывал открытую нить и всё ещё показывал бейдж кармы при `karma_enabled=0`.
- **20-секундный `SIGKILL` на рестарте:** `main.py` фильтровал `not t.daemon`, пропуская зависшие daemon-потоки `ThreadPoolExecutor`, на которых вис `atexit`.

## Что сделано

### 1. Непрерывный диалог и накопительная память (`services/inbox_service.py`, `services/inbox_parser.py`, `services/context_builder.py`, `services/weekly_review_service.py`)
- `_DIALOG_TTL_SEC` поднят с `20 * 60` до `24 * 3600`, чтобы вечерний ответ продолжал утреннюю мысль; при этом короткие шорткаты еды/рецептов/«да/нет/ещё» остаются строго ограничены `_SHORTCUT_TTL_SEC = 20 * 60` по `ts`.
- Убраны сухие обёртки `«Бережно сохранила мысль в 📓 Дневник.»` / `«Бережно сохранила:»` на живых `chat`/`support` ответах; кнопки крепятся только при наличии контекстного 1-тап действия (`pause:quick:*`, `settings:meal_profile:omnivore`, `pulse:sick:confirm`).
- `extract_open_thread` + `_fold_cumulative_portrait_llm`: `refresh_user_portrait_if_needed` накопительно сворачивает прошлый `portrait_text` и owner-only `journal_entries` в 3 секции (`Что важно:`, `Паттерны (силы и триггеры):`, `Открытые нити:`) в существующей таблице `user_profile_memory` (0 новых таблиц). Офлайн-фолбэк сохраняет прежние `Открытые нити:`; строгая изоляция `user_id == owner_id` и `student`.
- `_INBOX_SYSTEM_PROMPT` аккуратно использует 1 открытую нить для живого вопроса на приветствиях и рефлексии.
- `weekly_review_service` запускает best-effort `refresh_user_portrait_if_needed(..., force=True)` после недельного обзора.

### 2. Тёплый утренний вход, единое `more_menu` и быстрый shutdown (`services/pulse_service.py`, `keyboards/common.py`, `handlers/menu.py`, `main.py`)
- `_gather_slot_context` (`wake`, не для `student`) читает `repo.get_or_create_profile_memory` и передаёт `open_thread`; при `karma_enabled=0`, `tone='soft'` или `alarm` скрыт бейдж кармы, добавлен тёплый живой зачин (*«Как спалось — бодро или тяжко?»*) и мягкое напоминание об открытой нити.
- Единый источник правды в `keyboards/common.py`: компактное `more_menu_keyboard(user)` (8 кнопок) + `more_menu_expanded_keyboard(user)`; удалены дубли `_calm_more_menu_keyboard` / `_expanded_more_menu_keyboard` в `handlers/menu.py`.
- `main.py`: `_find_lingering_threads` видит **все** живые non-main потоки (включая daemon worker-потоки `ThreadPoolExecutor` / `asyncio_`), логирует их и завершает процесс через `os._exit(0)` после flush/shutdown логов; `BotCommand("agent", "Мой день и расписание")`.

## Верификация
- Добавлены `tests/test_sprint29_living_memory.py` (6 тестов), мигрированы 3 старых теста меню на `more_menu_expanded_keyboard` (`test_sprint23_calm_modular.py`, `test_life_os_wave1_qa_fixes.py`, `test_qa_live_fixes.py`).
- При проверке поймана и исправлена реальная ошибка вызова несуществующего `repo.get_user_profile_memory` в `services/pulse_service.py:373` (заменён на `repo.get_or_create_profile_memory`).
- Актуальные прогоны (локально и на `rodnya`, включая проверку сохранённых прод-профилей `u1`/`u7` и `RESTART_MS`) — см. [STATUS.md](../STATUS.md).
