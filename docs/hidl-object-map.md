# HiDL — OOUX Object Map, Breadboard & Design Contracts

> Единый источник правды по сущностям, связям, экранам, каналам входа и правилам интеграции фич (процесс **OOUX -> Breadboard -> Код**).
>
> **Интерактивная схема в FigJam:** [HiDL Object and Screen Breadboard](https://www.figma.com/board/FZwitiGcxWfvKUiqwsv8Ch?utm_source=other&utm_content=edit_in_figjam&oai_id=&request_id=16b958c7-c264-49c4-8bab-e962425581f6)

---

## 1. OOUX / ORCA Map (Сущности, таблицы и связи)

В основе HiDL — 15 пользовательских сущностей поверх 57 таблиц SQLite ([db/database.py](../db/database.py)).

| # | Сущность | Таблицы SQLite | Область владения (`scope` / права) | Ключевые связи (`Relationships`) | Модули-владельцы |
|---|---|---|---|---|---|
| 1 | **Пользователь и профиль** | `users`, `wellness_settings`, `user_profile_memory` | Personal (`user_id`, удаляется полностью) | Задаёт режим (`adult` / `student`), КБЖУ-цель, `meal_profile`, таймзону, сон | `handlers/start.py`, `handlers/settings.py`, `middlewares/ensure_user.py` |
| 2 | **План дня (Задачи)** | `day_plans`, `day_plan_items`, `inbox_actions` | Personal (`user_id`) | Переносится (`sync_overdue`), откладывается в **Идеи**, синхронизируется с **Сегодня** | `handlers/day_plan.py`, `services/inbox_service.py`, `utils/today.py` |
| 3 | **Идея / Бэклог / Дневник** | `journal_entries`, `inbox_messages`, `inbox_actions` | Personal (`user_id`) | Извлекается из свободного чата/голоса; `idea` <-> `day_plan_items` | `handlers/inbox.py`, `services/inbox_parser.py`, `services/inbox_service.py` |
| 4 | **Холодильник (Кладовка)** | `pantry_items`, `receipt_photos` | Shared by `household_id` (или `user_id`) | Питает **Рецепт** и **Меню**, списывается из **КБЖУ**, пополняется из **Покупок** / чеков | `handlers/kitchen.py`, `services/kitchen_ai.py`, `services/inbox_service.py` |
| 5 | **Список покупок** | `shopping_list` | `household` / `personal` | Заполняется из рецептов («не хватает»), чата и авто-режима; убранное может уйти в кладовку | `handlers/kitchen.py`, `services/kitchen_ai.py` |
| 6 | **Рецепт** | `user_recipes` + встроенная база (`research_data.py` / сиды) | Personal / Household (`share_recipes`) | Читает `pantry_items`, при «Приготовил» создаёт `meal_logs`, списывает кладовку, закрывает **Пульс** | `handlers/kitchen.py`, `services/kitchen_ai.py`, `handlers/nutrition.py` |
| 7 | **Меню на 3 дня** | `meal_plans` | Personal / Household | Ссылается на `recipe_id` и `meal_slot` (`breakfast`/`lunch`/`dinner`), открывается на верху `🍽 Еда и покупки` | `handlers/kitchen.py`, `services/kitchen_ai.py` |
| 8 | **Дневник КБЖУ и этикетки** | `meal_logs`, `pending_meal_clarifications`, `user_food_products`, `nutrition_lookup_cache` | Strictly Personal (`user_id`) | Создаётся из текста/голоса/фото/рецепта; 1-тап списывает `pantry_items` и закрывает пищевой **Пульс** | `handlers/nutrition.py`, `handlers/inbox.py`, `services/fitness_nutrition.py`, `services/nutrition_web.py` |
| 9 | **Пульс дня и Карма** | `pulse_checkins`, `user_karma_state`, `karma_events` | Personal (`user_id`) | Слоты `wake`/`lunch`/`dinner`/`water`/`bedtime` закрываются кнопками, едой или сном | `handlers/pulse.py`, `services/pulse_service.py`, `services/karma_service.py` |
| 10 | **Напоминания (Разовые / Лекарства)** | `custom_reminders`, `custom_tasks`, `meds`, `med_logs` | Personal (`user_id`) | Показываются в `/today`, управляются из чата и планировщика | `handlers/custom_reminders.py`, `handlers/meds.py`, `scheduler/reminder.py` |
| 11 | **Расписание и Календарь** | `schedule_blocks`, `schedule_events`, `calendar_events`, `user_calendar_connections`, `gcal_oauth_states` | Personal (`user_id`) | Двусторонний sync с Google Calendar, алерты, блок на **Сегодня** | `handlers/schedule.py`, `services/calendar_service.py` |
| 12 | **Тело, Весы и Спорт** | `weights`, `workout_logs`, `focus_sessions` | Strictly Personal (`user_id`) | Влияют на суточную норму КБЖУ (`calculate_daily_targets`), закрывают тренировочные цели | `handlers/movement.py`, `handlers/focus_cafe.py`, `services/fitness_nutrition.py` |
| 13 | **Наш дом и Регулярные дела** | `households`, `household_requests`, `household_dinner_polls`, `regular_tasks`, `cleaning_sessions`, `supplies`, `routines`, `user_routines`, `routine_items`, `routine_steps` | Household (`household_id`, настройки в `households.settings`) | Партнёрские просьбы, голосование за ужин, зоны уборки, бытовая химия, рутины | `handlers/household.py`, `handlers/home_tasks.py`, `handlers/home_supplies.py`, `handlers/routines.py` |
| 14 | **Финансы и Счета** | `budgets`, `budget_categories`, `expenses`, `bills`, `points_log` | Personal / Household (`share_bills`) | Траты из чата или кнопок, напоминания по счетам на **Сегодня** | `handlers/finance.py`, `handlers/stats.py` |
| 15 | **Интеграции (Desk / MCP)** | `desk_links`, `desk_link_tokens`, `desk_events`, `desk_outbox`, `mcp_*` | Personal (`user_id`) | Учёба/дэдлайны в режиме `student`, внешние ИИ-клиенты через OAuth/Bearer | `handlers/desk.py`, `handlers/mcp_connect.py`, `mcp_server/app.py` |
| 16 | **Умный гардероб** | `wardrobe_items` | Strictly Personal (`user_id`, удаляется полностью) | Фото вещей через `telegram_file_id`, календарь + погода -> подбор образа, примерочная, сборы в поездку | `handlers/wardrobe.py`, `services/wardrobe_service.py`, `handlers/inbox.py` |
| 17 | **Память жизни (Схрон / События)** | `life_vault_items` | Personal / Household (`scope`, но `health_doc` строго `personal`) | Фото/записи мест (`Где лежит`), `Аптечка`, `Медкарта`, `Близкие/подарки`, `Гарантии/подписки`, `Досуг пары` + алерты шедулера | `handlers/life_vault.py`, `services/life_vault_service.py`, `scheduler/reminder.py` |

### Инварианты архитектуры
1. **Приватность здоровья и дневника:** `meal_logs`, `weights`, `workout_logs`, `journal_entries`, `user_karma_state` строго личные (`user_id`), никогда не утекают партнёру по дому.
2. **Единая кухня (`adult` vs `student`):** в режиме `student` скрыты бытовые/кухонные/финансовые разделы (`EnsureUserMiddleware._student_blocked`), вместо них выводится `📚 Учёба / Desk`.
3. **Связка `Холодильник <-> Рецепт <-> Меню <-> КБЖУ`:** рецепт и план на день обязаны учитывать реальные остатки `pantry_items`, честно показывать недостающее и после готовки списывать реальные продукты.

---

## 2. Матрица жизненного цикла (`Сущности x CRUD x Каналы x Роли`)

| Сущность | Создать | Открыть | Изменить / Адаптировать | Закрыть / Списать / Отложить | Поделиться (`household`) | Удалить | Каналы входа | Режим `student` | Подтверждённые дыры в UI/логике |
|---|---|---|---|---|---|---|---|---|---|
| **План дня (`day_plan_items`)** | Да (кнопка `+`, текст, голос, словесные даты «до 5 декабря») | Да (`/today`, `dplan:list`) | **Нет Rename в UI** (только важность/дата) | Да (Done, `⏳ На потом` в бэклог) | Нет (личное) | Да (`dplan:del`) | Кнопки, чат, голос, MCP | Разрешено | Поддержка русских месяцев (`до 5 декабря` -> `05.12`) добавлена; остаётся Rename в UI |
| **Идея / Дневник (`journal_entries`)** | Да (текст, голос) | Да (`/diary`, `diary:ideas`) | Через `inbox:item` частично | Да («В план сегодня») | Нет (личное) | Да (`diary:del`, Undo) | Чат, голос, кнопка, MCP | Разрешено | Нет прямого редактирования текста идеи в UI |
| **Холодильник (`pantry_items`)** | Да (кнопка, bulk, чек, голос, 3–4 скрина корзины и авто-вход из чата) | Да (`kitchen:fridge`, `/pantry`, чистый формат без `3e+02 г`) | Да (`Nemoloko овсяный ↔ Овсяное молоко` склеиваются + inline-edit срока `kitchen:fridge_expiry_view`: `+3/+7/+14д`, своя дата, очистка) | Да (`pantry_remove`, 1-тап в КБЖУ, `🗑 Кончилось:` для хвостов) | Да (общий по `household_id`) | Да (`kitchen:fridge_del`) | Кнопки, чат, голос, фото/альбом корзины, MCP | Скрыто | Закрыты `3e+02 г`, дубль овсяного молока, мультискрин-корзина, 1-тап добивка хвостов и inline-edit срока годности |
| **Покупки (`shopping_list`)** | Да (кнопка, чат, «не хватает в рецепте») | Да (`kitchen:shoplist`) | Отметка «куплено» (`toggle`) | Да (`shop_finish` -> перенос в кладовку) | Да (`household` / `personal`) | Да (`shop_del`, чат `shopping_remove`) | Кнопки, чат, голос, MCP | Скрыто | Проверить удаление устаревших ручных команд `/shoplist` (`guides.py`) |
| **Рецепт (`user_recipes`)** | Да (ИИ-шеф save, импорт PDF/текста/фото, инбокс) | Да (`kitchen:recipes`, `cook_view`: `(дома: ...)` + `⏳ Подготовка заранее`) | Адаптация под холодильник (`kitchen:adapt`) + Edit для автора (`kitchen:ur_edit`: название, время, порции, ингредиенты, шаги + sync `meal_plans`) | Да (`Приготовил (N порц.) + 1 в КБЖУ` / `Только списать N`, снос дублей) | Да (`share_recipes`, партнёр без Edit/Delete) | Да (`kitchen:ur_del_ask/do` только для автора + очистка `planned` в `meal_plans`) | Кнопки, PDF/текст/фото/инбокс, активный контекст рецепта в чате, MCP | Скрыто | Закрыты GAP по Edit/Delete `user_recipes` с защитой авторства (`owner_id`) |
| **Меню на 3 дня (`meal_plans`)** | Да (`kitchen:meal_plan` авто-сборка с приоритетом «всё дома + истекает» на День 0) | Да (`Еда и покупки` сверху + `Меню на 3 дня`, `is_stale`, `⚠️ нет N прод.`, `⏳ заранее`) | Да (`✏️ Сменить / убрать блюдо` -> `kitchen:meal_plan:swap` ручная замена 1 слота под холодильник) | Да (`status = cooked`) | Да (`household_id`) | Да (`kitchen:meal_plan:drop` удаление отдельного слота без авто-пересборки) | Кнопки | Скрыто | Закрыты GAP по устаревшим планам, замачиванию заранее, приоритету холодильника на День 0, ручной замене и удалению слота |
| **КБЖУ (`meal_logs`)** | Да (текст, голос, фото, рецепт, MCP, 1-тап кнопка партнёру при `servings >= 2`, 1-тап с этикетки) | Да (`/kbju`, `kbju:today`) | Да (`kbju:refine`, `kitchen:cook_edit_log` UPDATE без дубля) | Да (автокоммит через 10 мин, 1-тап списание кладовки) | Никогда (личная запись, партнёр подтверждает сам 1-м тапом) | Да (`kbju:del`, Undo) | Текст, голос, фото, альбом, кнопки, этикетки, пуш партнёра, MCP | Скрыто | — |
| **Личные этикетки (`user_food_products`)** | Да (авто с фото/текста + ручной ввод `kbju:label_add`) | Да (`🏷 Мои этикетки` из `Мой КБЖУ`: `kbju:labels` -> `kbju:label_view`) | Да (`kbju:label_edit`: название/бренд, КБЖУ на 100 г, порция) | Да (1-тап лог порции `kbju:label_log` + автоподстановка при разборе) | Никогда | Да (`kbju:label_del_ask/do`) | Фото, текст `на 100 г`, экран `Мой КБЖУ -> Мои этикетки` | Скрыто | Закрыт GAP просмотра, ручного создания, редактирования и удаления личных этикеток |
| **Пульс и Карма** | Авто-создание по расписанию | Да (`🌙 Сон и карма`, `/karma`) | Настройка времени/паузы | Да (кнопки, еда, сон, ЧП 24ч, `breakfast` ≠ `wake`) | Нет | Пауза / сброс сном | Кнопки, пуши, чат | Еда-слоты скрыты | — |
| **Напоминания (`custom_reminders`)** | Да (`/add_reminder`, чат, голос) | Да (`/reminders`, `/today`) | Да (`customedit:`) | Да (`done`, `later`) | Нет | Да (`customdel:`) | Кнопки, чат, голос | Разрешено | — |
| **Календарь (`schedule_events`)** | Да (`/schedule`, чат -> GCal) | Да (`🗓 Расписание`, `/today`) | Частично | Событие проходит / перенос | Нет | Да (`cal:del`) | Кнопки, чат, голос, GCal, MCP | Разрешено | — |
| **Весы и Спорт (`weights`, `workout_logs`)** | Да (текст, фото Xiaomi, кнопки) | Да (`⚖ Тело и весы`, `🏋️ Спорт`) | Да (merge 2-го скрина весов) | Да (тренировки в карму + бонус КБЖУ) | Никогда | Базовое удаление/undo для inbox | Кнопки, чат, фото/файл, MCP | Весы/спорт по профилю | — |
| **Наш дом / Регулярки / Химия** | Да (`🏠 Наш дом`, `🧹 Дом`) | Да (`hh:hub`, `more:home`) | Да | Да (просьба принять/отложить/готово; уборка) | Да (`household_id`) | Да | Кнопки, пуши, чат | Скрыто | `zones.py` и `meds.py` оторваны от основного меню |
| **Финансы (`expenses`, `bills`)** | Да (кнопка, чат `потратил ...` с Undo) | Да (`more:money`, `/finance`) | Лимиты категорий, `inbox:edit` | Да (оплата счёта) | Счета `share_bills` | Да (`money:history`, Undo `↩️ Отменить всё`) | Кнопки, чат через `inbox`, голос, MCP | Скрыто | Legacy `money_free_parse` удалён (`Delete-first`), траты из чата имеют Undo |
| **Умный гардероб (`wardrobe_items`)** | Да (`/wardrobe`, фото/альбом/текст из чата) | Да (`wardrobe:hub`, `wardrobe:view` с фото) | Да (название, категория, цвет, теплота) | Да (статус `в стирке` / `чистое`, `надеваю это`, архив) | Никогда (личное) | Да (2-шаговое `wardrobe:del_do`, `owner_id == user.id`) | Кнопки, фото, альбом, голос/текст («что надеть») | По профилю | Новый цикл Life OS Wave 2 |
| **Память жизни (`life_vault_items`)** | Да (`/vault`, фото/текст из чата) | Да (`vault:hub`, поиск с фото, сборы/врач/выходные) | Да (название, заметка, дата) | Да (архив / восстановление, алерт за 14 дней) | Да (`scope = household` по владельцу; `health_doc` строго `personal`) | Да (2-шаговое `vault:del_do`, `owner_id == user.id`) | Кнопки, фото, поиск в чате («где лежит / что подарить») | `health_doc`/`person_gift` доступны | Новый цикл Life OS Wave 3 |

---

## 3. Breadboard (Карта экранов и переходов)

### Точки входа (`ReplyKeyboard` + свободный чат)

| Точка входа | Целевой экран / модуль | Основные контролы внутри | Куда ведёт `Назад` | Владелец |
|---|---|---|---|---|
| `📅 Сегодня` / `/today` | Дашборд дня (`render_today`) | Рутины ✅/⏭, напоминания, фокус, быстрый чекин | `main:menu` | `handlers/menu.py`, `utils/today.py` |
| `🍽 Еда и покупки` / `/kitchen` | Умная кухня (`build_kitchen_home_payload`) | Текущее блюдо дня, `Что приготовить`, `Не хватает 1-2`, `ИИ-шеф`, `Мой КБЖУ`, `Меню на 3 дня`, `Холодильник`, `Покупки`, `Рецепты` | `kitchen:main` -> `main:menu` | `handlers/kitchen.py` |
| `🌙 Сон и карма` / `/pulse` | Пульс и карма | Статус слотов, долг/стрик, режим сна, перенос отбоя | `main:menu` | `handlers/pulse.py`, `handlers/sleep_mode.py` |
| `🗓 Расписание` / `/schedule` | Расписание и GCal | События сегодня/недели, подключение Google Calendar | `main:menu` | `handlers/schedule.py` |
| `📓 Дневник` / `/diary` | Дневник и Идеи | Записи дневника, список Идей, перенос идеи в План дня | `main:menu` | `handlers/inbox.py`, `handlers/day_plan.py` |
| `⚙ Ещё` | `more_menu_keyboard()` | `Наш дом`, `Дом`, `План на день`, `Напоминания`, `Деньги`, `Спорт`, `Кафе фокуса`, `Болею/ЧП`, `Настройки`, `Фидбек`, `Помощь сейчас` | `main:menu` | `keyboards/common.py`, `handlers/menu.py` |
| `Свободный чат` (текст / голос / фото / файл) | Единый Inbox-роутер | Классификация (`task`, `idea`, `diary`, `meal_log`, `pantry_*`, `shopping*`, `reminder`, `calendar_event`, `expense`, `weight_log`, `workout_log`, `query`), альбомы `kbju:confirm:<pid>`, `Исправить`, `Отменить всё` | — | `handlers/inbox.py`, `handlers/natural.py`, `services/inbox_service.py` |
| `Student Menu` (`is_student_mode`) | Учёба / Desk + фокус + сон | `Сегодня`, `Учёба / Desk`, `Напоминания`, `Кафе фокуса`, `Сон и пауза`, `Настройки` | `main:menu` | `keyboards/common.py`, `middlewares/ensure_user.py` |

### Полная карта всего HiDL (все 15 сущностей, разделы и Delete-first)

```mermaid
flowchart LR
    subgraph entries ["1. Точки входа и каналы"]
        replyAdult["Главное меню (Adult)"]
        replyStudent["Меню Ученика (student)"]
        freeChat["Свободный чат (Текст / Голос / Фото / Альбом)"]
        schedJob["Планировщик (scheduler / напоминания)"]
        extDesk["#15 Интеграции (Desk / MCP API)"]
    end

    subgraph profileCore ["2. Ядро профиля и дня (Personal)"]
        profile["#1 Профиль, цели КБЖУ, диета, сон, adult/student"]
        todayDash["Дашборд Сегодня (/today)"]
        dayPlan["#2 План дня (задачи + даты «до 5 декабря»)"]
        diaryBacklog["#3 Дневник и Идеи (бэклог)"]
        reminders["#10 Напоминания и лекарства"]
        calEvents["#11 Расписание и Google Calendar"]
    end

    subgraph kitchenLoop ["3. Кухня и Закупки (Shared + Personal)"]
        kitchenHome["Умная кухня (/kitchen)"]
        cartImport["Мультискрин-корзина (3–4 скрина ВкусВилла)"]
        fridge["#4 Общий холодильник (household, чистый формат)"]
        shopList["#5 Список покупок (household/personal)"]
        mealPlan["#7 Меню на 3 дня (⏳ замачивание + ⚠️ нет N прод.)"]
        recipeCard["#6 Карточка рецепта (адаптация, (дома: ...), ⏳ подготовка)"]
        postCook["Экран «Приготовлено» (хвосты банок + правка порции)"]
    end

    subgraph healthPulse ["4. Тело, КБЖУ и Ритм (Strictly Personal)"]
        pulseKarma["#9 Пульс дня, Сон и Карма"]
        kbjuDiary["#8 Дневник КБЖУ и личные этикетки"]
        bodyScale["#12 Тело, Весы Xiaomi и Спорт"]
        focusCafe["#12 Кафе фокуса (таймер)"]
    end

    subgraph houseFinance ["5. Общий дом и Финансы"]
        ourHome["#13 Наш дом (просьбы, ужин-опрос, пуши партнёру)"]
        homeChores["#13 Уборка, регулярки, химия и рутины"]
        finance["#14 Финансы, бюджет и счета"]
    end

    subgraph deleteLegacy ["6. Delete-First: Дубли на снос"]
        delGuides["СНОСИМ: guides.py / food:* / pantry.py"]
        delSet["СНОСИМ: settings_menu_keyboard / set:*"]
        delFocus["СНОСИМ: фокус в 3 модулях"]
        delPause["СНОСИМ: пауза/ЧП в 3 модулях"]
        delOrphans["СНОСИМ/СВОДИМ: talk / zones / stats / meds"]
        delCookBtns["СНОСИМ: дубли кнопок на карточке рецепта"]
    end

    replyAdult --> todayDash & kitchenHome & pulseKarma & calEvents & diaryBacklog & ourHome & homeChores & finance & bodyScale & focusCafe
    replyStudent --> todayDash & extDesk & focusCafe & pulseKarma & profile
    profile -.->|"Права, диета, цели КБЖУ, сон"| replyAdult & replyStudent & kitchenHome & kbjuDiary & pulseKarma & bodyScale

    freeChat --> dayPlan & diaryBacklog & reminders & calEvents & kbjuDiary & bodyScale & finance & cartImport & shopList
    schedJob --> todayDash & pulseKarma & reminders & calEvents & homeChores & extDesk
    extDesk <-->|"Синк учёбы и MCP-действий"| dayPlan & kbjuDiary & fridge & pulseKarma

    todayDash --> dayPlan & homeChores & reminders & calEvents & focusCafe
    dayPlan <-->|"На потом / В план сегодня"| diaryBacklog

    kitchenHome --> mealPlan & recipeCard & fridge & shopList & kbjuDiary & cartImport
    cartImport -->|"В холодильник + авто-вычёркивание"| fridge & shopList
    cartImport -.->|"Опц. трата"| finance
    cartImport -.->|"Пополнили склад"| ourHome
    fridge --> mealPlan & recipeCard
    mealPlan --> recipeCard
    recipeCard -.->|"Контекст вопросов по готовке"| freeChat
    recipeCard --> postCook
    postCook -->|"Списание N порц. + 🗑 Кончилось"| fridge
    postCook -->|"Личная порция + правка"| kbjuDiary
    postCook -->|"Если N >= 2: 1-тап пуш партнёру"| ourHome
    ourHome -.->|"1 тап согласия"| kbjuDiary
    kbjuDiary -.->|"1-тап списание"| fridge
    kbjuDiary -->|"Закрывает слот еды"| pulseKarma
    bodyScale -->|"Нормы КБЖУ и цели"| kbjuDiary
    bodyScale -->|"Тренировки"| pulseKarma
    homeChores -->|"Карма быта"| pulseKarma
    homeChores -.->|"Хватает химии?"| shopList
    ourHome -->|"Ужин-опрос / Просьбы"| mealPlan & homeChores

    delGuides -.->|"Свести в"| kitchenHome
    delSet -.->|"Свести в"| profile
    delFocus -.->|"Свести в"| focusCafe
    delPause -.->|"Свести в"| pulseKarma
    delOrphans -.->|"В дом / финансы / напоминания"| homeChores
    delCookBtns -.->|"Оставить единый путь на"| recipeCard
```

---

## 4. Delete-First реестр (что унифицировать и удалить при следующих релизах)

1. **`handlers/guides.py` + `handlers/menu.py` (`food:*`):** ~~`handlers/pantry.py`~~ снесён в Спринте 16; в Спринте 17 все живые кнопки `food:recipes`, `food:meal_plan`, `food:shoplist`, `food:pantry`, `food:expiring_recipes` делегированы из `handlers/menu.py` в `handlers/kitchen.py` (без перехода на заглушки `guides.py`). Ручные команды в `guides.py` пока сохранены для совместимости.
2. ~~**`keyboards/common.py:settings_menu_keyboard()`**~~: удалена в Спринте 16; в `handlers/menu.py` `set:*` сохранён как прокси в `settings.py` / `wellness.py`.
3. **Фокус-таймер:** единый вход `handlers/focus_cafe.py`; в Спринте 17 `move:focus` в `handlers/menu.py` делегирован напрямую в `focus_cafe.cafe_start`. Остаются legacy `/focus` в `handlers/wellness.py` для обратной совместимости.
4. **Пауза и щадящий режим в 3 местах:** `handlers/pause.py`, `handlers/wellness.py` (`/gentle`, `/resume`), `handlers/settings.py`. Свести в единый модуль.
5. **Оторванные / заглушечные модули:** ~~`handlers/talk.py`~~ (перенесён в `handlers/start.py`) и ~~`handlers/zones.py`~~ (перенесён в `handlers/home_tasks.py`) снесены в Спринте 16; остаются `handlers/meds.py` и `handlers/stats.py`.
6. **Дубли действий на карточке рецепта (`handlers/kitchen.py`):** убрать с карточки `🔥 Приготовил (+3 кармы)` (`kitchen:cook_fast` / `kitchen:cook_fast_ad`), нижний ряд голых `🍽 ½ / 1 / 2 порц.` (`kbju:log_recipe`) и legacy `✅ Проверить продукты` (`kitchen:cook_check` / `kitchen:cook_done`). Оставить 1 главный путь (`🍳 Приготовил (N порц.) + мне 1 порц. в КБЖУ`) и 1 явную альтернативу (`❄️ Только списать N порц.`), а правку своей съеденной порции перенести на экран после готовки через обновление `meal_logs` без дублей.

---

## 5. Мини-контракт следующей фичи: «Умная адаптация рецепта под холодильник + свежесть меню»

> **Статус:** **Реализовано (2026-11-27)** — `services/kitchen_ai.py` (`adapt_recipe_to_pantry`, приоритет Дня 0 в `generate_meal_plan`, `is_stale` / `missing_count` в `get_meal_plan_view`, `recipe_override` в `commit_cooked_recipe`), `handlers/kitchen.py` (`kitchen:adapt`, `kitchen:adapt_apply`, `kitchen:cook_and_log_ad`, `kitchen:cook_fast_ad`), тесты в `tests/test_recipe_pantry_adapt.py`.

### Цель и инварианты
1. **Честность наличия:** при показе любого рецепта (`cook_view`, `ai_view`, превью меню) всегда явно отображаются два блока: `✅ Есть дома (X/Y)` и `⚠️ Не хватает (N): ...`. Бот никогда не делает вид, что недостающий продукт есть дома.
2. **Инвариант `План <-> Рецепт`:** генератор «Меню на 3 дня» не должен брать в приоритет рецепты с 3+ отсутствующими продуктами (напр. миндаль или овсяные сливки), когда в базе/холодильнике есть полноценные совпадения. Старые слоты прошлых генераций (> 2 дней назад или когда база холодильника сильно изменилась) помечаются как устаревшие с 1-тап кнопкой пересборки.
3. **Единое место в UI:** вся адаптация живёт внутри карточки рецепта (`handlers/kitchen.py`) — без создания новых веток меню.

### Поток пользователя (`Умная замена ингредиентов`)
1. Если в рецепте есть база (`coverage >= 60%` и не хватает `1..3` второстепенных/заменяемых ингредиентов), в карточке появляется кнопка **`✨ Заменить по холодильнику`**.
2. При нажатии ИИ (с офлайн-fallback по словарю эквивалентов) анализирует реальный `pantry_items` пользователя (с приоритетом на скоропортящиеся `expires_at`):
   - предлагает для каждого отсутствующего ингредиента конкретное действие: **пропустить** (посыпка/гарнир вроде миндаля или вяленых томатов) или **заменить** на продукт из холодильника (петрушка -> укроп/шпинат; овсяные сливки -> кокосовое или овсяное молоко);
   - пересчитывает адаптированные шаги, список продуктов и обновлённое КБЖУ.
3. Показывает превью замен и 3 кнопки:
   - **`✅ Норм, готовлю так`** — сохраняет адаптированный вариант в сессии приготовления и перерисовывает карточку рецепта с обновлённым составом (по «Приготовил» списываются реальные заменители из кладовки и пишется честное КБЖУ в `meal_logs`);
   - **`🛒 Лучше докупить недостающее`** — добавляет исходные отсутствующие продукты в `shopping_list`;
   - **`⬅️ Вернуть оригинал`**.

### Матрица состояний (5 обязательных состояний)

| Состояние | Ожидаемое поведение UI и данных |
|---|---|
| **1. Ideal (0 не хватает)** | Карточка показывает `✅ Всё есть дома`, кнопка адаптации не показывается (не шумит) |
| **2. Partial (`1..3` не хватает, база есть)** | Показаны `⚠️ Не хватает: ...` и кнопка `✨ Заменить по холодильнику`; после нажатия — конкретные замены/пропуски и пересчёт КБЖУ |
| **3. Loading (вызов ИИ)** | Временный индикатор `callback.answer("Подбираю замены по холодильнику…")` + обновление сообщения без дублей |
| **4. Empty / Offline (пустой холодильник, нечего заменять или ошибка LLM)** | Офлайн-таблица типовых замен (зелень<->зелень, молоко<->сливки, крупы/бобовые, орехи-посыпки -> пропуск); если заменить нечем или критично мало продуктов (`coverage < 60%`) — честное сообщение и кнопка `🛒 Докупить недостающее` |
| **5. Edge cases (`student`, старое меню, повторное нажатие, откат)** | В режиме `student` раздел скрыт; при отсутствии заменённого продукта к моменту «Приготовил» списание идёт безопасно без отрицательных остатков; «Вернуть оригинал» восстанавливает исходные ингредиенты |

### Rabbit Holes & Non-Goals
- **Rabbit Holes:** не перезаписывать глобальный `user_recipes` при разовой замене (чтобы не сломать оригинальный рецепт пользователя); аккуратно учитывать граммовки при замене «сливки 150 мл -> кокосовое молоко 150 мл» для пересчёта КБЖУ и списания.
- **Non-Goals:** не редактируем произвольные поля рецепта руками в этом же PR (это отдельная задача полного CRUD для `user_recipes` по матрице из раздела 2).

---

## 6. Мини-контракт: «Опыт готовки v2 + Мультискрин-корзина + Даты задач и Пульс»

> **Статус:** **Реализовано (2026-11-27)** — `utils/pantry.py`, `db/repositories.py`, `data/knowledge/recipes_core.json`, `services/kitchen_ai.py`, `handlers/kitchen.py`, `handlers/inbox.py`, `services/inbox_parser.py`, `services/inbox_service.py`; тесты в `tests/test_cooking_v2_and_cart.py`.

### 8 инвариантов
1. **Разделение «готовлю N порц.» и «съел в КБЖУ» + правка без дубля:** на карточке рецепта переключатель порций явно подписан `Спишется с холодильника: на N порц.`. Главная кнопка `🍳 Приготовил (N порц.) + мне 1 порц. в КБЖУ` списывает продукты за `N` порций и создаёт ровно 1 запись `meal_logs` (на 1 порцию); кнопка `❄️ Только списать N порц.` только списывает продукты и закрывает слот меню без записи КБЖУ. На экране «Приготовлено» кнопки `✏️ Я съел ½ порц.` / `✏️ 2 порц.` выполняют `UPDATE` уже созданной записи `meal_logs` (никогда второй `INSERT`).
2. **Совместная еда с партнёром (consent-first):** при `servings >= 2` уведомление партнёру (`notify_household_partners`) уходит с кнопками `🍽 Я тоже поел(а) — 1 порц.` · `🍽 ½ порц.` · `Не ела` и снапшотом КБЖУ/названия блюда (включая адаптированный состав). Партнёр подтверждает сам в 1 тап → создаётся его личный `meal_log` и закрывается его пищевой слот Пульса.
3. **Добивка «хвостов» банок/упаковок:** на экране «Приготовлено» для списанных позиций с ненулевым остатком (`remaining > 0`), где осталось `<= 35%` исходного объёма или `<= 150 г/мл`, показываются компактные 1-тап кнопки `🗑 Кончилось: <Продукт> (100 г)` (до 3 шт., без длинных суффиксов для мобильного экрана), удаляющие остаток из `pantry_items` в 1 клик.
4. **Ясность ингредиентов и замачивание заранее:** в `data/knowledge/recipes_core.json` у быстрых блюд с бобовыми/кукурузой явно указано `(консервированная)`; запрещено матчить `сухую` фасоль/нут/горох из холодильника в консервированные или быстрые (`<= 25 мин`) рецепты; в карточке при расхождении названия показывается подсказка `(дома: ...)`; для рецептов с подготовкой (`замочить`, `на ночь`, `мариновать`, `разморозить`) в карточке и в «Меню на 3 дня» показывается бейдж `⏳ Подготовка заранее`.
5. **Вопросы по рецепту в чате:** при открытии карточки (`view_recipe` / `adapt_apply_cb`) активный рецепт сохраняется в диалоговом контексте; кулинарные вопросы в общем чате (*«какая фасоль?», «надо замачивать?», «сколько варить?»*) роутятся в `query_type="advice"` с контекстом активного рецепта и холодильника, а не в `query_type="food"`.
6. **Мультискрин-корзина (3–4 скрина ВкусВилла/Перекрёстка):** `CartImportState` принимает серию скриншотов альбомом (`media_group_id` буфер ~1.5 с) и докидывание фото в `waiting_input` / `confirm`, объединяет позиции в единое превью с дедупликацией (итоговая сумма чека `total_amount` не суммируется повторно); в общем чате в этот же мультискрин-импорт сразу уходят фото/альбомы с подписью (`корзина`, `вкусвилл`, `перекрёсток`, `самокат`, `чек`, `закупка`) **или без подписи**, если это альбом `3+` фото либо Vision определил экран корзины/списка покупок вместо тарелки/этикетки (1–2 фото тарелки/этикетки КБЖУ продолжают работать как раньше).
7. **Чистый холодильник и Пульс:** убрать научную нотацию (`3e+02 г` -> `300 г`) в `utils/pantry.py`; канонически объединять `Напиток овсяный Nemoloko` и `Овсяное молоко` (строго исключая `йогурт`, `десерт`, `сливки`, и убрать ложное `nemoloko -> йогурт` в бустере); добавить `"breakfast"` в допустимые слоты `pulse_log`, не плодить `pulse_log` при наличии `meal_log` на ту же еду, и запретить слову «завтрак» срабатывать как `wake` (подъём).
8. **Словесные даты задач и напоминаний (`до 5 декабря`):** поддержать русские названия месяцев (`5 декабря`, `до 5 декабря`, `15 января`...) и `через N дней` в `resolve_temporal_expression` (`services/inbox_parser.py`) и `_TASK_DATE_HINT_RE` (`services/inbox_service.py`), чтобы задача сохранялась на `2026-12-05` и явно отображала дату в ответе (`✅ Задача (на 05.12): ...`), не проваливаясь молча на сегодня.

### Breadboard (единый замкнутый контур + Delete-first)

```mermaid
flowchart LR
    subgraph entry ["Точки входа (Закупка и План)"]
        entryCart["Еда и покупки -> Импорт корзины"]
        entryChatCart["Свободный чат: 3+ скрина ВкусВилла или подпись корзина/чек"]
        mealPlan["Меню на 3 дня (⚠️ нет N прод. + ⏳ Подготовка заранее)"]
    end

    subgraph cartLoop ["Мультискрин-корзина"]
        cartBuf["Буфер серии 1.5с + докидывание фото"]
        cartMerge["Единое превью без дублей (Nemoloko <-> Овсяное молоко)"]
    end

    subgraph houseHub ["Общий дом (Household)"]
        sharedFridge["Общий холодильник (формат без 3e+02 г)"]
        shopList["Список покупок (авто-вычёркивание)"]
        financeLog["Финансы (опц. 1-тап Трата)"]
        partnerFridgePush["Пуш партнёру: холодильник пополнен"]
    end

    subgraph cookCore ["Карточка рецепта + Delete-first"]
        deleteOld["СНОСИМ дубли: 🔥 Приготовил (+3), нижний ряд 🍽 ½/1/2 порц., ✅ Проверить продукты"]
        recipeCard["Карточка: ⏳ Подготовка заранее | (дома: ...) без сухой фасоли | ✨ Заменить | N порц. на склад | 🍳 Приготовил (N) + 1 в КБЖУ | ❄️ Только списать N"]
    end

    subgraph chatCtx ["Контекст в свободном чате"]
        chatQ["Вопрос: «какая фасоль / замачивать?»"]
        adviceAns["advice с контекстом открытого рецепта и холодильника"]
    end

    subgraph postLoop ["После готовки (Личное и Партнёр)"]
        postCook["Экран «Приготовлено»"]
        myKbju["Личный КБЖУ + Пульс (breakfast ≠ wake, правка ✏️ ½/2 через UPDATE)"]
        partnerPush["Если N >= 2: пуш партнёру (🍽 1 порц. | ½ порц. | Не ела)"]
        partnerKbju["Личный КБЖУ + Пульс партнёра"]
    end

    entryCart & entryChatCart --> cartBuf --> cartMerge
    cartMerge -->|"🧊 Всё в холодильник"| sharedFridge
    cartMerge -->|"Вычеркнуть"| shopList
    cartMerge -.->|"Если есть сумма"| financeLog
    cartMerge -.-> partnerFridgePush

    sharedFridge -->|"Наличие + сроки"| mealPlan
    sharedFridge -->|"Подсказка и фильтр бобовых"| recipeCard
    mealPlan -->|"Открыть блюдо дня"| recipeCard
    deleteOld -.->|"Убираем дубли с"| recipeCard

    recipeCard -.->|"Запоминает активный рецепт"| chatQ
    sharedFridge -.-> chatQ
    chatQ -->|"вместо «Что приготовить»"| adviceAns

    recipeCard -->|"🍳 или ❄️"| postCook
    postCook -->|"Списание N порц."| sharedFridge
    postCook -->|"🗑 Кончилось: Продукт (100 г)"| sharedFridge
    postCook -->|"1 порц. или правка"| myKbju
    postCook -->|"Совместная еда"| partnerPush -->|"1 тап согласия"| partnerKbju
```

### Матрица состояний (5 обязательных состояний)

| Состояние | Ожидаемое поведение UI и данных |
|---|---|
| **1. Ideal** | 2 порции на карточке -> 1 тап `🍳 Приготовил (2 порц.) + мне 1 порц. в КБЖУ` -> списано на двоих, у тебя ровно 1 порция в `meal_logs`, партнёр получает пуш с кнопками, остаток фасоли `100 г` убирается в 1 тап кнопкой `🗑 Кончилось: Фасоль (100 г)`. |
| **2. Loading / Album** | При 3–4 скринах корзины альбом собирается через буфер ~1.5 с, показывает «Разобрала 3 скрина ВкусВилла...», дедуплицирует позиции и позволяет докинуть ещё фото до нажатия `🧊 Всё в холодильник`. |
| **3. Empty / Offline** | Если фото корзины без Vision/LLM — честная подсказка вставить список строками; если рецепт не требует замачивания и нет хвостов — лишние бейджи и `🗑`-кнопки не рисуются. |
| **4. Error / Idempotency** | 1 размытый скрин из 4 не роняет весь альбом (остальные добавляются + честно пишется про 1 нераспознанный); повторный тап партнёра по пушу не создаёт дубль `meal_log`; правка `✏️ ½ порц.` обновляет существующий `meal_log`. |
| **5. Edge cases** | `student`-режим скрывает КБЖУ/корзину; `Йогурт овсяный Nemoloko` НЕ сливается с `Овсяным молоком`; `сухая фасоль` не матчится в 12-минутном тако; текст `завтрак: ...` в 11:30 не переписывает `wake` («встал в 11:30»); задача `до 5 декабря` (если месяц уже прошёл — берёт следующий год) попадает на `2026-12-05`. |

### Rabbit Holes & Non-Goals
- **Rabbit Holes:** при слиянии `total_amount` из нескольких скринов одной корзины (где итого виден на каждом скрине) нельзя суммировать одинаковый итог 3 раза — сохраняем максимальный/последний валидный `total_amount`; при `UPDATE` порции в `meal_logs` пересчитывать КБЖУ от базовой 1 порции, а не накапливать округление.
- **Non-Goals:** в этом релизе не строим отдельный экран редактирования/удаления личных этикеток `user_food_products` и ручной CRUD `user_recipes` — это следующий цикл.

---

## 7. Полировка по итогам 4-дневного аудита (Инбокс, Холодильник, Пульс, Кухня, Шедулер)

Затронутые сущности OOUX: **Входящее**, **Рецепт** (`user_recipes`), **Холодильник** (`pantry_items`), **План питания** (`meal_plans`), **КБЖУ** (`meal_logs`), **Пульс и Карма** (`pulse_checkins`, `karma_events`), **Календарь** (`calendar_events`), **Пользователь** (`users`).

### Инварианты и Delete-first

1. **Delete-first (`scheduler/reminder.py`):** в `_legacy_pings_active` убираем авто-включение старых рутин при `pulse_enabled=0`; legacy-кроны запускаются строго при явном `legacy_pings_enabled=1`.
2. **Delete-first (`services/inbox_service.py`):** убираем сырой `repo.create_pantry_item(..., category="продукты")` в `pantry_add` в пользу `repo.upsert_pantry_item_with_meta(...)` + автоопределение категории через `kitchen_ai.guess_pantry_category(...)`, нормализация единиц и приоритет веса/объёма над штуками/банками.
3. **Delete-first (`services/kitchen_ai.py`):** убираем наивный fallback `cur_amt - 0.25` для весовых и объёмных позиций холодильника (`g`/`kg`/`ml`/`l`), заменяя его табличной конвертацией бытовых мер рецепта (ч.л., ст.л., шт., зубч., банка) в граммы/мл.
4. **Инбокс → Сущности:** `я заболел` предлагает 1-тап заморозку штрафов (`pulse:sick:confirm`); `Запиши рецепт: ...` сохраняется напрямую в `user_recipes` (минуя `journal_entries` и без лишнего вызова inbox LLM при явном захвате рецепта); голосовые с пометкой неуверенности показывают подсказку проверить формулировку.
5. **Пульс и Карма:** дата события кармы привязывается к `checkin.local_date` (без сдвига `bedtime` на следующий день и без ночных пушей после полуночи); мягкий лимит игноров за день (`>= 2` → дальнейшие слоты уходят в `skipped` без `-10`); recovery-бонус при `score < 35`; уважение занятости календаря для `wake`; 1-тап логирование блюда из плана в КБЖУ после `Поел`.

### Схема переходов (Breadboard)

```mermaid
flowchart LR
    sickMsg["Входящее: «я заболел»"] -->|"1 тап"| sickBtn["🤒 Заморозить штрафы 24ч (pulse:sick:confirm)"]
    recMsg["Входящее: «Запиши рецепт: ...»"] -->|"офлайн-парсер"| userRecipes["Рецепты (user_recipes)"]
    userRecipes -->|"📖 Открыть рецепт"| cookCard["Карточка рецепта"]
    voicePantry["Голос: продукты в холодильник"] -->|"вес > штук + авто-категория + merge"| fridge["Холодильник (pantry_items)"]
    fridge -->|"⏰ Скоро истекает -> 🧹 Убрать"| fridge
    pulseEat["Пульс: Поел (lunch/dinner)"] -->|"есть план дня"| logPlan["🍽 По плану -> 1 тап в meal_logs"]
    kbjuDrink["Входящее: «400 мл капучино»"] -->|"1 тап списания молока"| fridge
```

### Матрица состояний (5 обязательных состояний)

| Состояние | Ожидаемое поведение UI и данных |
|---|---|
| **1. Ideal** | `я заболел` сразу показывает кнопку заморозки на 24ч; `Запиши рецепт: ...` без сетевого ожидания кладётся в `user_recipes` с кнопкой открытия; голос «4 штуки хурмы 1 кг 150 г» и «морковка 600 г» склеиваются с существующей морковью в правильных единицах и категориях; «Поел» в Пульсе даёт 1-тап кнопку записи блюда из плана в КБЖУ. |
| **2. Loading / Latency** | При отправке текста или голоса в Инбокс сразу включается индикатор `typing`; переиспользуемая HTTP-сессия `aiohttp` снижает накладные расходы LLM; `_tick_desk_outbox` на пустой таблице выходит до открытия `BEGIN IMMEDIATE`. |
| **3. Empty / Offline** | Явный текст рецепта с ингредиентами и шагами полностью разбирается офлайн-парсером без LLM; просроченные позиции в `pantry:expiring` помечены отдельно и убираются 1-тап кнопкой `🧹 Убрать просроченное`; при отсутствии плана на слот «Поел» остаётся стандартная кнопка `➕ Записать другое в КБЖУ`. |
| **4. Error / Idempotency** | `undo` склеенного `pantry_add` возвращает прежний остаток, а не удаляет весь продукт; `undo` для `recipe_add` удаляет запись из `user_recipes`; повторный тап `pulse:log_plan` не создаёт дубль `meal_logs`; при сомнительном STT голоса в Инбоксе появляется подсказка `✏️ Исправить`. |
| **5. Edge cases** | `student` не видит кнопку заморозки кармы/КБЖУ и 1-тап план еды; фраза «не заболел» не триггерит заморозку; чёрный «кофе» без молока не предлагает списать овсяное молоко; несладкая овсянка с шампиньонами не получает сладкий белковый бустер; ночной игнор `bedtime` после 00:00 пишется вчерашней датой тихо; при `pulse_enabled=0` и `legacy_pings_enabled=0` старые рутины молчат. |

---

## 8. Мини-контракт: Полный CRUD для `user_recipes` и экран личных этикеток `user_food_products`

Затронутые сущности OOUX: **Рецепт** (`user_recipes`), **План питания** (`meal_plans`), **Личные этикетки** (`user_food_products`), **КБЖУ** (`meal_logs`), **Холодильник** (`pantry_items`), **Пульс** (`pulse_checkins`).

### Инварианты
1. **Права автора (`owner_id === user["id"]`):**
   - Для `user_recipes` общий дом (`share_recipes`) даёт партнёру просмотр, адаптацию и готовку (`cook_view`, `adapt`, `cook_and_log`), но **Edit (`kitchen:ur_edit`) и Delete (`kitchen:ur_del_ask/do`)** доступны строго автору (`owner_id == user["id"]`), и на уровне UI, и на уровне `db/repositories.py` (`WHERE user_id = ?`).
   - Для `user_food_products` сохраняется строгая личная приватность (`WHERE user_id = ?`): чужую этикетку нельзя открыть, записать, изменить или удалить.
2. **Единое место в UI (без параллельных меню):** управление личными этикетками живёт внутри `🔥 Мой КБЖУ` (`kbju:labels:0`), а редактирование и удаление рецепта — прямо на карточке рецепта (`cook_view`), без создания лишних разделов главного меню.
3. **Согласованность `user_recipes <-> meal_plans`:** при изменении названия/времени рецепта обновляются будущие слоты `meal_plans` (`status = 'planned'`), при удалении рецепта удаляются незакрытые слоты `status = 'planned'` (история `status = 'cooked'` сохраняется); при правке ингредиентов или порций сбрасывается кешированный `nutrition_json`, чтобы КБЖУ пересчитался заново.
4. **Режим `student`:** `kbju:*`, `/kbju`, `/eat`, `/addrecipe` и все операции с этикетками и личными рецептами скрыты и заблокированы в `EnsureUserMiddleware` и хендлерах.

### Схема переходов (Breadboard)

```mermaid
flowchart LR
    kbju["Мой КБЖУ (/kbju)"] -->|"🏷 Мои этикетки (N)"| labelsList["Список этикеток (kbju:labels:page)"]
    labelsList -->|"➕ Добавить"| labelAdd["FSM: фото или строка КБЖУ на 100 г"]
    labelAdd --> labelCard
    labelsList -->|"Тап по продукту"| labelCard["Карточка этикетки (kbju:label_view)"]
    labelCard -->|"🍽 Записать порцию"| mealLog["meal_logs + списание кладовки + Пульс"]
    labelCard -->|"✏️ Изменить"| labelEdit["Меню поля -> FSM update_user_food_product"]
    labelCard -->|"🗑 Удалить -> Подтвердить"| labelsList

    recipeCard["Карточка рецепта (cook_view, если owner_id == user.id)"] -->|"✏️ Править"| recEdit["Меню поля: название/время/порции/состав/шаги"]
    recEdit -->|"FSM обновление + sync meal_plans"| recipeCard
    recipeCard -->|"🗑 Удалить -> ✅ Да"| recList["⭐ Мои рецепты (planned в meal_plans очищены)"]
```

### Матрица состояний (5 обязательных состояний)

| Состояние | Ожидаемое поведение UI и данных |
|---|---|
| **1. Ideal** | Автор видит `✏️ Править` и `🗑 Удалить` на карточке своего рецепта, меняет любое поле через FSM и сразу получает обновлённую карточку; в `/kbju` жмёт `🏷 Мои этикетки`, открывает сохранённый батончик/тофу и в 1 тап записывает порцию в `meal_logs`. |
| **2. Loading / Validation** | При неверном числе минут/порций/КБЖУ или пустом списке ингредиентов/шагов FSM остаётся в состоянии ввода, подсказывает точный формат и даёт кнопку `❌ Отмена`. При загрузке фото в `kbju:label_add` извлекает `per_100g` и сразу открывает карточку. |
| **3. Empty / Offline** | Если личных этикеток ещё 0 — экран `🏷 Мои этикетки` объясняет автосохранение и сразу предлагает `➕ Добавить этикетку` текстом или фото; текстовый ввод этикетки (`на 100 г 320 ккал б33 ж12 у8`) и редактирование рецепта полностью работают офлайн без LLM. |
| **4. Error / Idempotency** | Переименование этикетки в уже существующий `name_key` возвращает понятное сообщение вместо `IntegrityError`; повторный тап по `kitchen:ur_del_do` или `kbju:label_del_do` идемпотентен и не падает; попытка чужого редактирования через поддельный callback отклоняется. |
| **5. Edge cases** | Партнёр в `household` (`share_recipes=True`) видит общий рецепт и может его готовить/адаптировать, но не видит кнопки правки/удаления; встроенные рецепты (`is_user_recipe=False`) не имеют кнопок правки/удаления; в `student`-режиме вход в `kbju:*` и `kitchen:ur_*` заблокирован. |

---

## 9. Мини-контракт: HiDL v2 Life OS (QA-полировка, Гардероб, Память жизни и Анти-паралич)

Затронутые сущности OOUX: **Умный гардероб** (`wardrobe_items`), **Память жизни** (`life_vault_items`), **План дня** (`day_plan_items` — висяки `>= 5` дн.), **Финансы** (`expenses`), **Рецепты ↔ Холодильник**, **Пульс/Карма**.

### Инварианты и Delete-first
1. **Delete-first (`handlers/finance.py`):** удалён legacy-перехватчик `money_free_parse`; траты из свободного чата всегда идут через `inbox_service` и получают `✏️ Исправить` + `↩️ Отменить всё`.
2. **Честный матчинг кухни (`services/kitchen_ai.py`):** `луковица` мапится на `onion`, а готовые блюда/полуфабрикаты (`блинчики`, `котлеты`, `пельмени`...) никогда не засчитываются вместо сырого ингредиента (`растительный фарш`).
3. **Умный гардероб (`wardrobe_items`):** личный шкаф (`WHERE user_id = ?`); все мутации (`edit`, `status`, `wear`, `delete`) проверяют `owner_id == user["id"]`. Вещи в статусе `laundry`/`archived` не попадают в подбор образа; при 2+ реальных `telegram_file_id` образ присылается фото-альбомом.
4. **Память жизни (`life_vault_items`):** 6 типов (`place`, `medkit`, `health_doc`, `person_gift`, `warranty_sub`, `couple_wish`). `health_doc` **принудительно `personal`** — партнёр никогда не видит чужие анализы; шаринг в `household` (`vault:scope`) и редактирование/архивация/удаление разрешены строго автору (`owner_id == user_id`).
5. **Анти-паралич и автопилот:** фото бардака/поломки бьётся на 3–5 микро-шагов с кнопкой 5-мин старта Фокуса; в `/today` добавляется 1 строка нагрузки календаря (при `>= 3` событий или вечерней встрече `>= 19:00`) и кнопка разбора «висяков» старше 5 дней (`dplan:unstick:{id}`).

### Схема переходов (Breadboard)

```mermaid
flowchart LR
    moreMenu["⚙ Ещё"] --> wardrobeHub["👗 Гардероб (/wardrobe)"]
    moreMenu --> vaultHub["🧠 Память дома (/vault)"]
    chatPhoto["Фото / Текст в инбокс"] -->|"подпись про одежду / образ"| wardrobeHub
    chatPhoto -->|"подпись где лежит / аптечка / анализ / гарантия / подарок"| vaultHub
    chatPhoto -->|"подпись бардак / починить"| antiPar["📸 Анти-паралич -> 3-мин шаги + ⏱ 5 мин"]
    wardrobeHub -->|"✨ Образ дня"| outfitAlbum["Альбом фото вещей + 👕 Надеваю"]
    wardrobeHub -->|"🛍 Примерочная / 🧳 Чемодан"| wardrobeCard["Карточка вещи (Чистое / В стирке / Править / Удалить)"]
    vaultHub -->|"🔍 Поиск / Категории"| vaultCard["Карточка памяти + (фото + scope Личное/Дом + Править/Архив/Удалить)"]
    vaultHub -->|"💑 Досуг пары / 🩺 К врачу"| smartDigest["Сводка по календарям пары или анализам"]
    today["/today"] -->|"задача >= 5 дн."| unstick["🧩 Разобрать висяк -> 3 шага / В идеи / Выкинуть"]
```

### Матрица состояний (5 обязательных состояний)

| Состояние | Ожидаемое поведение UI и данных |
|---|---|
| **1. Ideal** | Сфоткал вещь / полку / бардак -> Vision автоматически раскладывает в Гардероб / Память / 3-минутные шаги; утром вопрос про план и завтрак даёт и дела дня, и 2 завтрака из холодильника; трата `450 ₽` откатывается в 1 тап; при просевшей карме (`<= 10`) есть `🌱 Начать с чистого листа`. |
| **2. Loading / Offline** | Без Vision LLM все флоу работают по подписи/тексту через детерминированный офлайн-парсер (категория вещи, тип записи схрона, 3 универсальных шага разбора бардака/поломки). |
| **3. Empty** | Пустой Гардероб / Память / Отсутствие вещей под образ дают ясную подсказку и кнопку `➕ Добавить` прямо на экране. |
| **4. Error / Idempotency** | Алерты `life_vault_items` дедуплицируются через `meta_json.alert_sent_date`; повторный клик удаления безопасен; `health_doc` невозможно переключить в `household`. |
| **5. Edge cases** | Партнёр видит `place`/`medkit`/`couple_wish` с `scope='household'`, но не имеет прав их редактировать/удалять и не видит `wardrobe_items` и `health_doc`; в `student` кухонные/финансовые подпункты скрыты, а гардероб, учёт документов/подарков и разбор висяков работают. |

---

## 10. Мини-контракт: Спринт 17 — Закрытие OOUX-очереди (`meal_plans` + `pantry_items`) и рефакторинг БД

> **Статус:** **Реализовано (Спринт 17)** — `db/repos/recipes_repo.py`, `db/repos/pantry_repo.py`, `db/repos/day_plan_repo.py`, `db/repos/weights_repo.py`, `db/repos/wellness_repo.py`, `db/repos/inbox_repo.py`, `db/repos/household_repo.py`, `db/repos/mcp_auth_repo.py`, `services/kitchen_ai.py`, `handlers/kitchen.py`, `handlers/menu.py`; тесты в `tests/test_sprint17_queue_ooux_and_refactor.py`.

### Потоки и права
1. **`meal_plans` (замена / удаление 1 слота):** в «Меню на 3 дня» кнопка `✏️ Сменить / убрать блюдо` (`kitchen:meal_plan:edit:{days}`) открывает список `planned`-слотов с `🔄 Замена` (`kitchen:meal_plan:swap:{id}:{days}` -> `kitchen_ai.swap_meal_plan_slot`) и `🗑` (`kitchen:meal_plan:drop:{id}:{days}` -> `repo.delete_meal_plan_slot`, перерисовка с `auto_generate=False`). Проверка `household_id` + `share_meal_plan`, блок в `student`.
2. **`pantry_items` (inline-edit срока годности):** в «Холодильник» кнопка `📅 Править срок` (`kitchen:fridge_expiry_view`) открывает список продуктов -> карточку (`+3/+7/+14 дн.`, `✏️ Своя дата` через `FridgeExpiryState.waiting_date` для `ДД.ММ.ГГГГ`/`ДД.ММ`/`ГГГГ-ММ-ДД`/`нет`, `🗑 Убрать срок` через `update_pantry_item(..., clear_expires=True)`).
3. **Delete-first роутинг (`handlers/menu.py`):** `food:recipes/meal_plan/shoplist/pantry/expiring_recipes` -> `handlers/kitchen.py`; `move:focus` -> `focus_cafe.cafe_start`.
4. **Модуляризация `db/repos/*`:** выделены 7 новых доменных модулей (`day_plan_repo`, `pantry_repo`, `weights_repo`, `wellness_repo`, `inbox_repo`, `household_repo`, `mcp_auth_repo`) + общие хелперы `_ru_stem`/`_haystack_matches_query` в `common.py`; `db/repositories.py` сокращён с `6 084` до `< 4 000` строк со 100% паритетом реэкспортов.

### Матрица состояний (5 обязательных состояний)

| Состояние | Ожидаемое поведение UI и данных |
|---|---|
| **1. Ideal** | В меню на 3 дня пользователь меняет или убирает 1 слот без пересборки всего плана; в холодильнике за 2 тапа ставит/сдвигает/очищает срок годности продукта. |
| **2. Loading / Validation** | При ручном вводе некорректной даты (`FridgeExpiryState.waiting_date`) состояние сохраняется, бот подсказывает формат (`15.12.2026` или `нет`). |
| **3. Empty / Offline** | Вся логика замены/удаления слота и правки срока работает детерминированно офлайн; при пустом холодильнике/отсутствии `planned`-слотов показывается честный экран с кнопкой пересборки/возврата. |
| **4. Error / Idempotency** | Повторное удаление слота возвращает «Слот уже убран»; если альтернативных рецептов нет — alert с пояснением; чужой `slot_id`/`item_id` другого дома отклоняется. |
| **5. Edge cases** | Партнёр в `household` при `share_meal_plan=True` может менять/убирать общие слоты и сроки общего холодильника; при `student` все кухонные действия заблокированы alert'ом. |
