# HIDL_bot — Статус

- **Ветка:** `main` (после `052931e`)
- **Спринт:** 15 (`sprints/sprint15_life_os.md`) — HiDL v2 Life OS
- **Сделано (Волны 0–4):**
  - **OOUX + Delete-first (`docs/hidl-object-map.md`, `docs/architecture.md`):** добавлены сущности `#16 wardrobe_items` и `#17 life_vault_items`, снесён legacy-парсер трат `money_free_parse` (`handlers/finance.py`), весь свободный ввод финансов идёт через `inbox_service` с кнопками `✏️ Исправить` / `↩️ Отменить всё`.
  - **Wave 1 (QA-фиксы и брифы):** алиас `лук`/`луковица` и анти-ложное совпадение полуфабрикатов (`kitchen_ai.py`), сигналы мигрени/усталости/выгорания (`inbox_parser.py`), запрет сладкий чай + тофу в `evaluate_meal_check`, амнистия кармы «с чистого листа» (`karma_service.reset_karma_fresh_start`, `pulse:fresh_start`), переименование `🏠 Наш дом (пара)` / `🧹 Уборка и быт`, утренний комбо-бриф, пробелы в магазине на 2 дня и вечерние 3 приоритета на завтра (`inbox_service.py`).
  - **Wave 2 (`wardrobe_items`, `/wardrobe`, `handlers/wardrobe.py`, `services/wardrobe_service.py`):** Vision-распознавание вещей, хранение `telegram_file_id`, подбор образа под погоду и календарь с реальными фото (`send_media_group`), стирка/возврат/удаление, примерочная и список в поездку (`user_id == owner_id`).
  - **Wave 3 (`life_vault_items`, `/vault`, `handlers/life_vault.py`, `services/life_vault_service.py`):** полки Где лежит / Аптечка / Анализы / Подарки / Гарантии-подписки / Досуг пары; строгий `scope='personal'` для `health_doc`; поиск из чата с фото; планер `_tick_life_vault_alerts` за 14/3/0 дней (`scheduler/reminder.py`).
  - **Wave 4 (`services/antiparalysis_service.py`, `utils/today.py`, `handlers/day_plan.py`, `handlers/inbox.py`):** разбор фото «бардак/ремонт» на 3–5 микро-шагов + кнопка `🛒 В покупки`, детектор «висяков» >= 5 дней + разбиение на 3 шага и кнопка `🧩 Разобрать висяк`, оценка нагрузки календаря в `/today`.
- **Проверка:** `python -m unittest discover -s tests -p "test_*.py"` (`246` OK) + `python -m tests.smoke` (`[SMOKE] OK`).
- **Следующие шаги:**
  1. Живой прогон в Telegram: фото вещи → «что надеть?», «где лежит…», разбор «висяка» на `/today`.
  2. Снос оставшихся legacy-хендлеров (`guides.py`, `stats.py`) по списку `docs/hidl-object-map.md`.
- **Блокеры:** нет.
