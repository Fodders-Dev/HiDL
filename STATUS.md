# HIDL_bot — Статус

- **Ветка:** `main` (`Спринт 23 — Спокойная и модульная HiDL` поверх `185fd4a`)
- **Сделано в Спринте 23:**
  - **Модульность (`utils/profile.py`, `db/repos/users_repo.py`, `handlers/{start,settings,menu,pulse,day_plan}.py`, `keyboards/common.py`):** 5 доменов (`day`, `kitchen`, `home`, `wellness`, `family`) в `users.enabled_modules_json` и флаг `users.karma_enabled`. Старые аккаунты сохраняют все модули; быстрый/спокойный `/start` ставит `["day", "kitchen"]`, `karma=0` и `schedule_style="anchors"`, плюс добавлен выбор модулей `regmod:*` и управление в `⚙ Настройки → 🧩 Модули` / `🎮 Карма и тон` с адаптацией меню.
  - **`/today` без вины и шума (`utils/today.py`, `handlers/day_plan.py`):** фильтрация блоков и кнопок по модулям и свежести (`get_domain_freshness`), тихий пропуск заброшенных `КБЖУ 0/` и `>7д` просрочки, баннер `🌱 С чистого листа` после `>= 3` дней паузы (`dplan:fresh_start`) и мягкая амнистия задач `>14` дн. в Идеи (`dplan:stale_amnesty_*`).
  - **Агент дня `⚓ Якоря дня` + `🌊 День поехал` (`services/day_agent_service.py`, `handlers/day_agent.py`):** `agent_profiles.schedule_style` (`anchors` | `timeline`), переключение в настройках агента (`agent:prefs_style`) и кнопка `🌊 День поехал` (`agent:replan_now`, пересборка остатка дня от `now`).
- **Проверки:**
  - Локально: `python -m unittest discover -s tests -p "test_*.py"` -> **317/317 OK** (`216.324s`), `python -m tests.smoke` -> `[SMOKE] OK`.
  - Прод (`rodnya`): после выкатки — `hidl.service` / `hidl-mcp.service`, целевые тесты на Python 3.12, `tests.smoke` и `PRAGMA quick_check`.
- **Блокеры:** нет.
