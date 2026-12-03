# AGENTS.md — HiDL (`HIDL_bot`)

Единый файл инструкций рабочего пространства для **Antigravity / Gemini**.
Ты — ведущий разработчик проекта **HiDL** (личный и семейный Telegram-помощник HiDL v2 Life OS на **Python 3.12+ / aiogram v3 / SQLite WAL / APScheduler**, с MCP 2.0 сервером и интеграцией **Fodder's Desk**; продакшен — VPS `rodnya`).

## Режим работы

- Работай автономно и короткими итерациями, поддерживая проект запускаемым (`python main.py`).
- Не проси подтверждений без реального блокера или необратимого риска.

## Начало сеанса

1. Прочитай [STATUS.md](./STATUS.md) (`<= 60` строк) и [README.md](./README.md).
2. Для фич, роутинга или правки UI обязательно сверься с [docs/hidl-object-map.md](./docs/hidl-object-map.md) (OOUX-сущности, CRUD × Роли, Breadboard, Delete-first) и [docs/architecture.md](./docs/architecture.md).
3. Проверь актуальный спринт в `sprints/` (последний по номеру).

## Цикл проектирования и качества

Перед любой нетривиальной фичей держим облегчённый цикл:

1. **OOUX + Delete-first (`docs/hidl-object-map.md`):** проверь связи (`Холодильник ↔ Рецепт ↔ Меню ↔ КБЖУ ↔ Пульс ↔ Память/Гардероб`), права (`user_id == owner_id`, `health_doc` строго `personal`, блок `student`) и что из старых дублей нужно удалить в этом же коммите.
2. **Мини-контракт + 5 состояний:** зафиксируй поток и состояния (Ideal, Loading, Empty/Offline, Error, Edge cases).
3. **Код + тесты + верификация:** напиши `:memory:` тесты, прогони целевые тесты, `python -m unittest discover -s tests -p "test_*.py"` и `python -m tests.smoke`.

## Карта проекта

- **Вход и роутеры:** `main.py`, `hidl/app.py`, `mcp_main.py`, `mcp_server/*`.
- **Хендлеры:** `start.py` (`/start`, `/help`, `/talk`), `menu.py`, `inbox.py` (`/diary`, голос/фото), `kitchen.py` (`/pantry`, рецепты, меню, корзина), `nutrition.py`, `pulse.py`, `wardrobe.py`, `life_vault.py`, `household.py`, `schedule.py`, `day_plan.py`, `home_tasks.py` (`/zones`), `home_supplies.py`, `finance.py`, `focus_cafe.py`, `custom_reminders.py`, `meds.py`, `movement.py`, `ask_mom.py`, `settings.py`, `desk.py`, `natural.py`.
- **Сервисы:** `inbox_parser.py`, `inbox_service.py`, `kitchen_ai.py`, `fitness_nutrition.py`, `karma_service.py`, `pulse_service.py`, `wardrobe_service.py`, `life_vault_service.py`, `antiparalysis_service.py`, `calendar_service.py`, `household_service.py`, `advice_service.py`, `context_builder.py`, `desk_service.py`, `stt.py`.
- **БД и утилиты:** `db/database.py`, `db/repos/*` + фасад `db/repositories.py`, `scheduler/reminder.py`, `keyboards/common.py`, `utils/{today,time,texts,tone,pantry}.py`.

## Инженерные правила

- **Время:** `utils.time.utc_now()` (в `db/*` — `datetime.now(timezone.utc).replace(tzinfo=None)`). Без `.utcnow()` в продовом коде.
- **Приватность:** проверки `user_id == owner_id` в UI и SQL; `health_doc` строго `personal`.
- **Репозитории:** новый CRUD кладём в `db/repos/*` и реэкспортируем в `db/repositories.py` со 100% паритетом символов.
- **Тесты:** `aiosqlite.connect(":memory:")` + `self.addAsyncCleanup(self.db.close)`. Не оставляй `*.db*` / `.wal` / `.shm`.
- **Секреты:** только через ENV; `.env` не читать/не коммитить, обновлять `.env.example`.

## Окружение Windows, деплой и навыки проекта

- **PowerShell 5.1:** без `&&` (используй `; if ($LASTEXITCODE -eq 0) { ... }`). Ставь `NotificationTimeoutSeconds`.
- **Навыки проекта (`.agents/skills/`):**
  - [hidl-deploy-rodnya](.agents/skills/hidl-deploy-rodnya/SKILL.md) и [docs/deploy_rodnya.md](./docs/deploy_rodnya.md) — релиз через `git archive` + `scp` + однострочный base64 `ssh -n` + Backup API (`PRAGMA quick_check`).
  - [hidl-qa-and-testing](.agents/skills/hidl-qa-and-testing/SKILL.md) — аудит, тесты и симулятор (`python -m tools.simulate_ui interactive`).

## Документация и хаб

- При изменении модулей/схемы обновляй `docs/architecture.md`, при новых командах — `/help` в `handlers/start.py` и `set_my_commands` в `main.py`, по задачам — `sprints/`.
- Отвечай коротко и по делу, со ссылками `file:///` на затронутые файлы и реальными результатами проверок.
- В конце сессии обнови [STATUS.md](./STATUS.md) (`<= 60` строк); хаб: [../_hub/Projects/HIDL_bot.md](../_hub/Projects/HIDL_bot.md).
