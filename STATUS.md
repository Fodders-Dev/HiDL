# HIDL_bot — Статус

- **Ветка:** `main` (Спринт 17 `933c488` + хотфикс `/vault` `5e94cde`)
- **Сделано в Спринте 17:**
  - `meal_plans`: ручная замена 1 слота (`swap_meal_plan_slot`) и удаление без авто-пересборки (`delete_meal_plan_slot`), кнопка `✏️ Сменить / убрать блюдо` в `handlers/kitchen.py` с защитой `household_id` и `student`-режима.
  - `pantry_items`: inline-редактор срока годности (`📅 Править срок` -> `+3/+7/+14 дн.`, своя дата `FridgeExpiryState.waiting_date`, `clear_expires`).
  - Delete-first роутинг (`handlers/menu.py`): `food:*` переведён в `handlers/kitchen.py`, `move:focus` — в `focus_cafe.cafe_start`.
  - Модуляризация БД: выделены `day_plan_repo`, `pantry_repo`, `weights_repo`, `wellness_repo`, `inbox_repo`, `household_repo`, `mcp_auth_repo`; `db/repositories.py` сокращён с `6 084` до `3 879` строк со 100% паритетом символов (`388`).
  - Хотфикс `/vault`: исправлена сигнатура `resolve_temporal_expression` и чтение `.resolved_date` в `services/life_vault_service.py` + передача `tz_str` из `handlers/life_vault.py`.
- **Проверки и прод (`rodnya`):** `257` локальных тестов `OK` + `[SMOKE] OK`; на `rodnya` активны `hidl.service` и `hidl-mcp.service`, `11` прод-тестов `OK`, `[SMOKE] OK`, `PRAGMA quick_check: ok`; живое QA в Telegram Web (`@HiDL_bot`) по `/wardrobe`, `/vault`, `/today`, `/kitchen` пройдено (`PASS`).
- **Блокеры:** нет.
