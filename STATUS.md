# HIDL_bot — Статус

- **Ветка:** `main` (Спринт 17 + хотфикс `/vault`)
- **Сделано в Спринте 17:**
  - `meal_plans`: ручная замена 1 слота (`swap_meal_plan_slot`) и удаление без авто-пересборки (`delete_meal_plan_slot`), кнопка `✏️ Сменить / убрать блюдо` в `handlers/kitchen.py` с защитой `household_id` и `student`-режима.
  - `pantry_items`: inline-редактор срока годности (`📅 Править срок` -> `+3/+7/+14 дн.`, своя дата `FridgeExpiryState.waiting_date`, `clear_expires`).
  - Delete-first роутинг (`handlers/menu.py`): `food:*` переведён в `handlers/kitchen.py`, `move:focus` — в `focus_cafe.cafe_start`.
  - Модуляризация БД: выделены `day_plan_repo`, `pantry_repo`, `weights_repo`, `wellness_repo`, `inbox_repo`, `household_repo`, `mcp_auth_repo`; `db/repositories.py` сокращён с `6 084` до `3 879` строк со 100% паритетом символов.
  - Хотфикс `/vault` (пойман на живом QA): исправлена сигнатура `resolve_temporal_expression` и чтение `.resolved_date` в `services/life_vault_service.py` (`_extract_event_date` + передача `tz_str` из `handlers/life_vault.py`).
- **Состояние прода (`rodnya`):** выполняется повторный прогон тестов и выкатка хотфикса `/vault` для финальной живой проверки.
- **Блокеры:** нет.
