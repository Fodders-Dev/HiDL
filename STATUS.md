# HIDL_bot — Статус

- **Ветка:** `main` (Спринт 17: закрытие OOUX-очереди + модуляризация `db/repos/*`)
- **Сделано в Спринте 17:**
  - `meal_plans`: ручная замена 1 слота (`swap_meal_plan_slot`) и удаление без авто-пересборки (`delete_meal_plan_slot`), кнопка `✏️ Сменить / убрать блюдо` в `handlers/kitchen.py` с защитой `household_id` и `student`-режима.
  - `pantry_items`: inline-редактор срока годности (`📅 Править срок` -> `+3/+7/+14 дн.`, своя дата `FridgeExpiryState.waiting_date`, `clear_expires`).
  - Delete-first роутинг (`handlers/menu.py`): `food:*` переведён в `handlers/kitchen.py`, `move:focus` — в `focus_cafe.cafe_start`.
  - Модуляризация БД: выделены `day_plan_repo`, `pantry_repo`, `weights_repo`, `wellness_repo`, `inbox_repo`, `household_repo`, `mcp_auth_repo`; `db/repositories.py` сокращён с `6 084` до `3 879` строк со 100% паритетом символов.
  - Локальные проверки: `256` тестов `OK` + `[SMOKE] OK`.
- **Состояние прода (`rodnya`):** выполняется выкатка Спринта 17 и живое QA в Telegram Web (`@HiDL_bot`).
- **Блокеры:** нет.
