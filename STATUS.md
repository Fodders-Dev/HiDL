# HIDL_bot — Статус

- **Ветка:** `main`
- **Предыдущий коммит:** `7bde39d` (2026-12-01) + цикл OOUX CRUD рецептов и личных этикеток (2026-12-02)
- **Недавно сделано (02.12):**
  - **Полный Edit & Delete `user_recipes` (`handlers/kitchen.py`, `db/repositories.py`):** на карточке рецепта автору (`owner_id == user.id`) показаны `✏️ Править` (название, время, порции, ингредиенты, шаги + сброс кеша КБЖУ и sync `meal_plans`) и `🗑 Удалить` (2-шаговое подтверждение + очистка `planned`-слотов меню при сохранении `cooked`-истории); партнёр в доме остаётся read/cook/adapt-only.
  - **Экран личных этикеток `user_food_products` (`handlers/nutrition.py`, `services/fitness_nutrition.py`, `db/repositories.py`):** кнопка `🏷 Мои этикетки (N)` в `🔥 Мой КБЖУ`, список с пагинацией, ручное добавление строкой/фото, карточка с 1-тап логированием порции в `meal_logs`, редактирование названия/бренда/КБЖУ/порции с проверкой дубля `name_key`, 2-шаговое удаление и строгий `user_id` + `student`-блок (`tests/test_recipes_and_labels_crud.py`).
- **Проверка:** `python -m unittest discover -s tests -p "test_*.py"` (232 OK) + `python -m tests.smoke` (`[SMOKE] OK`)
- **Следующие шаги:**
  1. Живая проверка в Telegram: `✏️ Править` / `🗑 Удалить` на своём рецепте и `🏷 Мои этикетки` внутри `🔥 Мой КБЖУ`.
  2. Следующие GAP из `docs/hidl-object-map.md`: ручная замена/сброс отдельного слота `meal_plans`, inline-редактор срока годности `pantry_items`, снос legacy-дублей (`guides.py`, `stats.py`).
- **Блокеры:** нет.
