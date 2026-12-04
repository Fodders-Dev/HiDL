# Спринт 17 — Закрытие OOUX-очереди, Delete-first роутинг и модуляризация `db/repos/*`

**Дата:** 2026-12-04  
**Статус:** Закрыт. Реализация, `257` автотестов, деплой на `rodnya` (`5e94cde`) и живое QA в Telegram Web (`/wardrobe`, `/vault`, `/today`, `/kitchen`) пройдены.

## Что сделано

### Волна A — Закрытие OOUX CRUD-дыр (`meal_plans` и `pantry_items`)
- **`meal_plans` (Меню на 3 дня):**
  - `db/repos/recipes_repo.py`: `delete_meal_plan_slot(conn, user_id, plan_id)` (проверка `household_id` + `share_meal_plan`), реэкспорт в `db/repositories.py`.
  - `services/kitchen_ai.py`: `swap_meal_plan_slot(db, user, plan_id)` — подбор альтернативного блюда из доступных рецептов под профиль пользователя с сохранением `plan_date` и `meal_slot`.
  - `handlers/kitchen.py`: кнопка `✏️ Сменить / убрать блюдо` (`kitchen:meal_plan:edit:{days}`), экран списка слотов с `🔄 Замена` (`swap`) и `🗑` (`drop` без авто-пересборки `auto_generate=False`) и защитой `is_student_mode`.
- **`pantry_items` (Холодильник):**
  - `db/repos/pantry_repo.py` + `db/repositories.py`: `update_pantry_item(..., clear_expires=False)` для явного сброса `expires_at = NULL`.
  - `handlers/kitchen.py`: кнопка `📅 Править срок` (`kitchen:fridge_expiry_view`), карточка продукта с быстрыми сдвигами `+3/+7/+14 дн.`, очисткой срока (`clear`) и FSM-вводом `FridgeExpiryState.waiting_date` (`ДД.ММ.ГГГГ`, `ДД.ММ`, `ГГГГ-ММ-ДД`, `нет`).

### Волна B — Delete-first маршрутизация (`handlers/menu.py`)
- `food_callbacks`: `recipes`, `meal_plan`, `shoplist`, `expiring_recipes`, `pantry` переведены напрямую в живые экраны `handlers/kitchen.py`.
- `move_callbacks`: `move:focus` делегирован напрямую в `focus_cafe.cafe_start`.

### Волна C — Модуляризация `db/repositories.py`
- Выделены 7 новых доменных модулей в `db/repos/`: `day_plan_repo.py`, `pantry_repo.py`, `weights_repo.py`, `wellness_repo.py`, `inbox_repo.py`, `household_repo.py`, `mcp_auth_repo.py`.
- Общие поисковые хелперы `_RU_ENDINGS`, `_ru_stem`, `_haystack_matches_query` перенесены в `db/repos/common.py`.
- `db/repositories.py` сокращён с `6 084` до `3 879` строк со 100% паритетом всех 388 экспортируемых символов и нулём неопределённых имён по AST.

### Волна D — Автотесты и документация
- Добавлен `tests/test_sprint17_queue_ooux_and_refactor.py` (`:memory:` SQLite, `addAsyncCleanup`, проверка прав, FSM, Delete-first роутинга и паритета `db/repos/*`).
- Обновлены `docs/hidl-object-map.md`, `docs/architecture.md`, `STATUS.md`.

### Волна E — Живое QA в Telegram Web и хотфикс `/vault`
- Проверены живьём `/wardrobe`, `/today`, `/kitchen` (`Меню на 3 дня -> ✏️ Сменить / убрать блюдо`, `Холодильник -> 📅 Править срок`) и `/vault`.
- При живом тесте `/vault` выявлен `TypeError` в `services/life_vault_service.py` (`_extract_event_date` вызывал `resolve_temporal_expression(txt, now, "UTC")` с неверной арностью и читал `due_date` вместо `resolved_date`): исправлено в `services/life_vault_service.py` и `handlers/life_vault.py`, покрыто регрессионным тестом.

