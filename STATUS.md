# HIDL_bot — Статус

- **Ветка:** `main` (`ceafa6a` — `/impeccable onboard` поверх `3d7f88f`)
- **UI `onboard` (`handlers/start.py`, `handlers/{inbox,wardrobe,life_vault,kitchen}.py`):**
  - `/start`: 1-тап кнопка `⚡ Быстрый старт (Москва, 08:00–23:30)` (`regfast:start`), прогресс `Шаг 1/5..5/5` с опцией пропуска `⚡ Завершить по умолчанию`, обновлённая Aha-карточка (`🎬 Собрать мой день`, `🏠 Наш дом (пара)` + 3 живых примера).
  - Пустые состояния с ценностью и примером в `/diary` (`raw`, `diary`, `idea`, `done`), `/wardrobe`, `/vault` (вкл. `🔒` заметку для `health_doc`) и `/pantry` (мультискрин корзины).
- **UI `distill + clarify` (`6da3a85`):** вычищенный `/today`, `/agent`, плейбуки, `/pantry` и компактные 2-колоночные меню.
- **Предыдущие вехи (`Спринты 18–21`, `M1–M4`):** Умный продюсер дня v2, `/week`, пакетный разбор просрочки, MCP 2.0 (`app_keys.py`, 6 инструментов), чистый `SIGTERM`.
- **Проверки и прод (`rodnya`):**
  - Локально (`ceafa6a`): `tests/test_onboard_impeccable.py` (`3/3 OK`), `python -m unittest discover -s tests -p "test_*.py"` -> **307/307 OK** (`191.280s`), `python -m tests.smoke` -> `[SMOKE] OK`.
  - На `rodnya`: `BACKUP_QUICK_CHECK: ok`, `PROD_DB_QUICK_CHECK: ok`, `NEW_SIGTERM_RESTART_MS=1278`, `hidl.service` и `hidl-mcp.service` -> `active / active`, `15/15` прод-тестов `OK` (`4.436s`), `[SMOKE] OK`.
- **Блокеры:** нет.
