# HIDL_bot — Статус

- **Ветка:** `main` (Спринт 19 — фикс P0/P1/P2 багов аудита 25 сценариев)
- **Сделано в Спринте 19:**
  - `handlers/natural.py`, `services/inbox_service.py`: удалён legacy-перехват трат `looks_like_expense` (`Delete-first`), добавлен контроль лимита категории (`budget_categories`) и короткое подтверждение/отмена `meal_check` в чате (`ок, съел` / `не буду`), переименована кнопка `✅ Съел(а)`.
  - `utils/sender.py`, `handlers/inbox.py`: HTML-безопасная обрезка `clamp_telegram_text` (`<= 3900`), защита ответов инбокса и `safe_edit`.
  - `services/day_agent_service.py`, `handlers/day_agent.py`: ночной статус Агента дня без отката на прошедшие слоты, раздельные метки `идёт, осталось ~` / `старт через ~`, пересборка дня и учёт всех не-`rest` блоков + пожеланий в культурном консьерже.
  - Точечные фиксы: `handlers/kitchen.py` (`DD.MM` -> следующий год), `services/life_vault_service.py` («Гарантия» в заголовке), `services/fitness_nutrition.py` (ночной кофеин), `services/inbox_parser.py` (комбо/выгорание), `handlers/nutrition.py` (обновление дубля этикетки), `services/context_builder.py` (`проп.`).
- **Проверки:** `python -m unittest discover -s tests -p "test_*.py"` -> `270/270 OK`; `[SMOKE] OK`; `run_25_scenarios.py` -> `23 PASS, 2 PARTIAL, 0 FAIL`.
- **Блокеры:** нет (готовится выкат на `rodnya` и живое QA).
