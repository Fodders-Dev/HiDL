# HIDL_bot — Статус

- **Ветка:** `main` (`6da3a85` — UI-проход `impeccable distill + clarify` поверх `592d7f4`)
- **UI `distill + clarify` (`utils/today.py`, `handlers/day_agent.py`, `handlers/kitchen.py`, `keyboards/common.py`):**
  - `/today`: скрыты пустые `0/0` строки и холостая строка дома, исправлено `«у 0 вещей скоро срок»`, упрощены формулировки `План на день` и `Таблетки`; вверху клавиатуры `[🎬 Агент дня, 📅 План на день]`, пары `<= 2` кнопок, выровнены эмодзи.
  - `/agent` и плейбуки: убран жаргон («Вкатиться сейчас» -> `▶️ Шаги блока` / `▶️ Начать`, `✅ Сделано`, `✏️ Править график`, `🎭 Досуг и афиша`, `🚀 С чего начать (2 мин)`).
  - `/pantry` и inline-меню: `🧹 Разобрать просрочку (N)` вынесена первой строкой сверху при наличии просрочки; компактные 2-колоночные клавиатуры для `food`, `money`, `home`, `movement` и ясные подписи в `more_menu_keyboard`.
- **Предыдущие вехи (`Спринты 18–21`, `M1–M4`):** Умный продюсер дня v2, `/week`, пакетный разбор просрочки, MCP 2.0 (`app_keys.py`, 6 инструментов), чистый `SIGTERM`.
- **Проверки и прод (`rodnya`):**
  - Локально (`6da3a85`): `python -m unittest discover -s tests -p "test_*.py"` -> **304/304 OK** (`213.924s`), `python -m tests.smoke` -> `[SMOKE] OK`.
  - На `rodnya`: `BACKUP_QUICK_CHECK: ok`, `PROD_DB_QUICK_CHECK: ok`, `NEW_SIGTERM_RESTART_MS=999`, `hidl.service` и `hidl-mcp.service` -> `active / active`, `49/49` прод-тестов `OK`, `[SMOKE] OK`.
  - Живое QA в Telegram Web (`@HiDL_bot`): `/today`, `/agent` и `/pantry` **3/3 PASS** (все подписи без переносов/обрезания CSS, `Разобрать просрочку (8)` сверху).
- **Блокеры:** нет.
