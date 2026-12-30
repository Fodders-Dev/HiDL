# Архитектура HiDL

## Общий пайплайн
1. Telegram Update → `aiogram` `Dispatcher`.
2. Маршрутизация по роутерам `handlers/*` (команды, текст, callback).
3. Бизнес-логика в хендлерах → `db/repositories.py` для работы с БД (SQLite).
4. Формирование ответов/клавиатур → `keyboards/*`, утилиты в `utils/*`.
5. Планировщик (`scheduler/*`) шлёт напоминания и задачи по времени (APScheduler).

## Разделы и точки входа

### /today (дашборд)
- Команда `/today` и кнопка “Сегодня” (`handlers/menu.py` → `utils/today.py`).
- Показывает: очки/стрик, прогресс по задачам, рутины, напоминания, регулярку по дому, ближайшие счета, кнопки переходов.
- Кнопки внутри: напоминания (rem:list/add), план по дому (home:week), финансы (money:report), “Мои очки” (stats:view).

### Дом (🧹 Дом)
- Вход: кнопка “Дом” или callback `home:menu` (`handlers/menu.py`).
- Основные сценарии (`handlers/home_tasks.py`):
  - “План по дому” (список регулярных задач на неделю, отложить +1/+3/+7, отметить done).
  - “Все дела” (настройка частоты, скрытие задач).
  - “Уборка сейчас” (типы: быстрый порядок/нормально/глубже в зону; уровни сил; чек-лист шагов с очками).
  - Регулярка в /today (ближайшие 2–3 задачи).
- Хранилище: таблицы регулярных задач (`regular_tasks`), отметки выполнений, зоны/частота/очки.

### Деньги (💰 Деньги)
- Вход: кнопка “Деньги” (`handlers/menu.py` → `handlers/finance.py`).
- Сценарии:
  - Записать трату (диалог: сумма → категория).
  - Отчёт за неделю.
  - Лимиты по категориям.
  - Счета (ежемесячные платежи, ближайшие выводятся в /today).
- Хранилище: расходы (`expenses`), бюджет/категории, счета (`bills`), payday/budget настройки в `settings/budget`.

### Еда, кухня и КБЖУ
- Вход: кнопка “Еда и покупки”, `/pantry` (`handlers/kitchen.py`, `handlers/nutrition.py`), вопросы в общий чат («что приготовить», «что докупить»).
- Сценарии:
  - Холодильник (`pantry_items`), списки покупок (`shopping_list`, `household`/`personal`), мультискрин-импорт корзины.
  - Рецепты и меню на 3 дня (`user_recipes`, `meal_plans`, `services/kitchen_ai.py`), умная адаптация под холодильник, 1-тап списание порций с согласованным пушем партнёру.
  - Дневник питания КБЖУ (`meal_logs`), личные этикетки (`user_food_products`), примерка еды (`evaluate_meal_check`), умные весы (`body_metrics`).
- Профиль питания хранится в wellness (`omnivore` / `vegetarian` / `vegan`). Callback `food:pantry` переведён в `handlers/kitchen.py`, а `food:plate` — в `handlers/nutrition.py:render_kbju_card` (удалён вызов `guides.plate` в `handlers/menu.py`).

### План дня, витамины и поддержка
- Вечернее/утреннее планирование (`handlers/day_plan.py`):
  - `/plan_tomorrow` — важные и дополнительные дела на завтра;
  - утренний пинг через планировщик; интеграция с `/today`.
- Витамины/таблетки (`handlers/meds.py`):
  - `/meds` — список, добавление, включение/выключение;
  - планировщик `ReminderScheduler._tick_meds` шлёт напоминания и ждёт `Принял(а)/Позже`.
- Аффирмации (`handlers/affirmations.py`, `utils/affirmations.py`):
  - `/affirm` и мягкая поддержка внутри паузы и статистики.

### /ask_mom (Спросить маму)
- Вход: команда `/ask_mom`, кнопка “🤱 Спросить маму” или триггер из меню.
- Точки:
  - Темы (“Не знаю, с чего начать”, “Стирка”, “Кухня”, “Уборка”, “Деньги”, “Квартира/переезд”, “Здоровье”, “Свой вопрос”).
  - Выбор карточки из `data/mom_tips.json` (категории/tags).
  - Кнопки: “Ещё совет”, “Сделать напоминанием”, “Добавить в план”, “Назад”.
- Хранилище: `mom_tips.json`; логика выбора в `utils/mom_tips.py`.

### Спорт/тело
- Вход: кнопка “Спорт” (`handlers/menu.py` → `handlers/movement.py`).
- Сценарии: разминка 5/10/20, домашняя тренировка, прогулки (короткая/длиннее), фокус-таймер 20/10, вес/цели.
- Хранилище: wellness (tone, meal_profile, reminders вода/еда, фокус интервалы).

### Кафе фокуса
- Вход: команда `/cafe` или кнопка “☕ Кафе фокуса”.
- Сценарий: короткая фокус‑сессия с серединным чек‑ином и финальным итогом.
- Хранилище: `focus_sessions`, у пользователя — `focus_strikes`, `focus_cooldown_until`.

### Голосовой и текстовый inbox и дневник (`/diary`)
- Вход: любые голосовые (`F.voice`) и свободные текстовые сообщения без префикса команд (`handlers/natural.py` → `handlers/inbox.py`), а также `/diary` (`/diary <поиск>`).
- Сервисы:
  - `services/stt.py`: скачивание голосового из Telegram и транскрибация через настраиваемые провайдеры (`custom`, `groq`, `openai`, `qwen`) с runtime failover.
  - `llm_client.py`: настраиваемый OpenAI/OpenAI-compatible/DeepSeek/Qwen клиент с ретраями, прокси и failover + извлечение JSON.
  - `services/inbox_parser.py`: гибридный разбор на элементы (`task`, `reminder`, `shopping`, `diary`, `idea`, `done`), вычисление дат/времени строго по таймзоне пользователя (`resolve_temporal_expression`), guardrails (мечты/мысли/чувства не становятся обязательствами) и детерминированный offline fallback.
  - `services/inbox_service.py`: идемпотентное сохранение сырого сообщения до вызова STT/LLM (`inbox_messages`), запись результатов в целевые таблицы, короткая сводка, уточнение неоднозначного времени/даты, исправление (смена типа/текста/удаление) и отмена (`undo`).
- Фильтрация меню: `utils/menu_match.py` гарантирует точное совпадение reply-кнопок меню без перехвата обычного свободного текста.

### Напоминания
- Вход: кнопка “Напоминания”, /add_reminder, текст “напомин”.
- Диалог (`handlers/custom_reminders.py`):
  - Текст → когда (сегодня/завтра/через час/своё) → частота (каждый день/через N/по будням/по дню недели).
  - Список с удалением по клику.
- Планировщик: `scheduler/reminder.py` (_tick, _tick_wellness, _tick_bills).
- Хранилище: `custom_reminders`, логи выполнений, last_sent, target_weekday.

### Очки/статистика
- Вход: кнопка “Мои очки” (callback stats:view) или `/stats`.
- Считает рутины/напоминания/домашние дела, streak, очки за день/неделю/месяц/всего.
- Хранилище: `points` в `users` и логи задач, домовые баллы через `home_stats_window`.

## Важные утилиты
- `utils/time.py`: `utc_now()`, `local_date_str`, `format_time_local`, `format_date_display` (`DD.MM.YYYY`).
- `utils/texts.py`: `register_text`, `gentle` on/off/hint, общие формулировки.
- `utils/tone.py`: `tone_message`, `tone_ack`, `tone_error`, `tone_short_ack`.
- `utils/today.py`: сбор дашборда `/today` (детектор висяков, нагрузка календаря) и inline-клавиатуры.
- `utils/mom_tips.py`: поиск карточек по тегам и категории.

## БД и репозитории
- Файл схемы и PRAGMA: фасад `db/database.py` (WAL, `temp_store=MEMORY`, `cache_size=-16000`, `init_db` поверх `db/schema_core.py`, `db/schema_life_os.py`, `db/migrations.py`, `db/seeds.py`).
- Доменные репозитории: `db/repos/*` (`common.py`, `users_repo.py`, `routines_repo.py`, `planning_repo.py`, `karma_pulse_repo.py`, `day_plan_repo.py`, `day_agent_repo.py`, `pantry_repo.py`, `recipes_repo.py`, `calendar_repo.py`, `weights_repo.py`, `wellness_repo.py`, `nutrition_repo.py`, `inbox_repo.py`, `household_repo.py`, `mcp_auth_repo.py`, `wardrobe_repo.py`, `life_vault_repo.py`) с чистым фасадом реэкспортов `db/repositories.py` (`< 600` строк).
- Ключевые таблицы: `users`, `households`, `regular_tasks`, `routines`/`user_routines`/`user_tasks`, `day_plans`/`day_plan_items`, `agent_profiles`/`agent_day_blocks`, `custom_reminders`, `expenses`/`budgets`/`bills`, `wellness_settings`, `meds`/`med_logs`, `pantry_items`, `shopping_list`, `user_recipes`, `meal_plans`, `meal_logs`, `user_food_products`, `calendar_events`, `focus_sessions`, `inbox_messages`/`inbox_actions`/`journal_entries`, `wardrobe_items`, `life_vault_items`.

## Планировщик
- APScheduler в фасаде `scheduler/reminder.py` (`ReminderScheduler`, миксины `scheduler/jobs_core.py`, `scheduler/jobs_routines.py`, `scheduler/jobs_wellness.py`, `scheduler/jobs_proactive.py` + `scheduler/helpers.py`), джобы:
  - _tick (рутины + напоминания)
  - _tick_wellness (вода/еда/фокус)
  - _tick_bills (счета)
  - _tick_weekly_finance (отчёт)
  - _weekly_home_plan (план по дому пуш)
  - _tick_focus (чек‑ины и итоги фокус‑сессий)
  - _tick_day_agent (утренний график и старт-коуч блоков Агента дня)
  - _reset_points_month, _tick_care, _tick_weight_prompt
- Все джобы запускаются в `main.py` при старте.

### Карточки Пульса дня

Текущая карточка хранится в `pulse_checkins` как пара идентификаторов чата и сообщения. Пульс сохраняет эту пару условным обновлением после успешной отправки повторного пинга и затем удаляет предыдущую карточку. Если чек-ин успели закрыть или перенести во время отправки, Пульс убирает новый пинг. Если Telegram отклоняет удаление, бот пробует снять кнопки.

Подтверждение, пропуск и перенос меняют состояние чек-ина условным обновлением. Повторное нажатие на закрытый чек-ин не начисляет карму. Обработчики показывают итог на карточке и сохраняют кнопки утреннего чеклиста, пока они актуальны.

### Календарные предупреждения

После отправки предупреждения о встрече бот сохраняет идентификаторы чата и сообщения в `calendar_events`. Синхронизация сохраняет эти идентификаторы для события с тем же внешним ID, датой и временем начала.

Тик календаря проверяет сохранённые сообщения по времени окончания встречи, включая события за предыдущий день. Для встреч, которые продолжаются после полуночи, используется полное время окончания из календаря. Уборка выполняется и в тихом режиме, и на паузе. После попытки удаления бот сбрасывает ссылку на сообщение и сохраняет отметку об отправке предупреждения.

## Клавиатуры и меню
- Главная reply-клавиатура: `keyboards/common.py`.
- Inline: строятся внутри хендлеров (`custom_reminders`, `home_tasks`, `today`, `finance`).
- Принцип: минимум кнопок на экран, вместо команд — диалог с кнопками.

## Стиль UX
- Женский тон, мягкий, без шейминга. Минимум команд в явном виде, всё через кнопки/подсказки.
- Короткие сообщения, большие тексты разбивать на шаги.
- Показывать прогресс и очки, но не давить. Щадящий режим уважать.
- Даты для пользователя: DD.MM.YYYY; время: HH:MM локально.

## Где править что
- Дом/уборка/зоны: `handlers/home_tasks.py`, `handlers/household.py`, данные в `regular_tasks`, `household_requests`.
- Рутины/сегодня: `utils/today.py`, `handlers/day_plan.py`, `services/antiparalysis_service.py`.
- Напоминания и Пульс/Карма: `handlers/custom_reminders.py`, `handlers/pulse.py`, `services/pulse_service.py`, `services/karma_service.py`.
- Деньги: `handlers/finance.py`, `services/inbox_service.py` (свободный ввод трат), таблицы `expenses`, `budget`, `bills`.
- Еда/рецепты/КБЖУ: `handlers/kitchen.py`, `handlers/nutrition.py`, `handlers/ask_mom.py`, `services/kitchen_ai.py`, `services/fitness_nutrition.py`.
- Гардероб и Память жизни: `handlers/wardrobe.py`, `services/wardrobe_service.py`, `handlers/life_vault.py`, `services/life_vault_service.py`.
- Тон/время/тексты: `utils/texts.py`, `utils/tone.py`, `utils/time.py`.

## Дымовой тест (см. спринт)
- /start → /today → Дом → Уборка сейчас → План по дому → Напоминания → Деньги → Мои очки.
- Проверить, что ни одна кнопка не валит бота, даты/время в корректном формате, тон женский.

## Профиль «Ученик» и Fodder's Desk

- Режим хранится в `users.profile_mode`. По умолчанию включён «Взрослый». Режим меняется в настройках бота.
- `hidl-mcp` принимает HTTPS-запросы Desk и записывает события и очередь доставки в SQLite HiDL. Desk интегрируется через HTTP API. Сервер запускается отдельно от Telegram-бота.
- Подключение начинается в Desk. Подписанный запрос создаёт одноразовый токен для `/start desk_<token>`. Новый ученик сразу получает учебный профиль, существующий взрослый пользователь выбирает режим.
- Webhook в одной транзакции сохраняет событие, обновляет план дня и расписание и ставит сообщение в `desk_outbox`. `eventId` защищает от повторной обработки. Занятия и ДЗ связываются с записями по стабильному ключу Desk.
- `hidl.service` доставляет уведомления из очереди каждые 20 секунд. Срочное напоминание о занятии доставляется во время сна и паузы. Остальные уведомления откладываются до подъёма, а при активной паузе подавляются. Сдачи учеников группируются для учителя.
- `/desk` показывает статус связи, ближайшие занятия и активные ДЗ. Тот же экран позволяет отключить связь.

Для запуска укажите общую для обоих процессов SQLite HiDL через `DATABASE_URL`. Настройте общий с Desk `DESK_WEBHOOK_SECRET` и имя бота `BOT_USERNAME`. `DESK_PUBLIC_URL` включает кнопку открытия Desk. `DESK_LINK_TOKEN_TTL_SEC` по умолчанию равен 900, `DESK_SUBMIT_BATCH_SEC` — 600.

### HTTP API Desk

| Метод | Путь | Действие |
| --- | --- | --- |
| POST | `/integrations/desk/link-tokens` | Принять `deskUserId`, `role`, `displayName`, `timezone` и вернуть `token`, `deepLink`, `expiresAt` |
| GET | `/integrations/desk/links/{deskUserId}` | Вернуть статус привязки |
| DELETE | `/integrations/desk/links/{deskUserId}` | Отключить привязку |
| POST | `/integrations/desk/webhook` | Принять событие версии 1 и вернуть статус обработки |

Desk передаёт `X-Desk-Timestamp` в секундах Unix и `X-Desk-Signature` в формате `sha256=<hex>`. Подписываются байты timestamp, точка и исходное тело запроса. Для GET и DELETE с пустым телом подписываются только timestamp и точка. Допустимое отклонение часов составляет 300 секунд.

Для webhook Desk передаёт одинаковый ID в `X-Desk-Event-Id` и `eventId` JSON-конверта. Остальные поля конверта — `schemaVersion`, `type`, `occurredAt`, `recipient` с `deskUserId` и `role`, а также `data`. Повтор события возвращает `200` с `duplicate: true`, непривязанный получатель — `404` с `user_not_linked`.

| Тип события | Поля `data` |
| --- | --- |
| `lesson.reminder_15m` | `lessonId`, `title`, `startsAt`, `endsAt`, `url` и необязательный `subject` |
| `homework.assigned` | `homeworkId`, `title`, `url`, необязательные `subject` и `dueAt`. При пропущенном или пустом (`null`) сроке создаётся только уведомление о выдаче. |
| `homework.due_24h` | `homeworkId`, `title`, обязательный `dueAt`, `url` и необязательный `subject` |
| `homework.graded` | `homeworkId`, `title`, `url`, необязательные `subject`, `grade` и `commentPreview` |
| `homework.submitted` | `homeworkId`, `studentName`, `title`, `url` |
| `homework.submissions_digest` | `submissions` со списком объектов `studentName`, `title` либо готовый `text`, а также необязательный `url` |

Передавайте даты событий с часовым поясом в ISO 8601. День занятия или дедлайна рассчитывается в часовом поясе пользователя HiDL. Сдачи группы начинают ждать с первого события, а готовая сводка доступна для доставки сразу.

## HiDL v2 Life OS (Спринт 15)

### Умный гардероб (`wardrobe_items`)
- **Точки входа:** `/wardrobe`, меню «⚙ Ещё → 👗 Гардероб», свободный вопрос «что надеть?», фото/альбом в чат с подписью «гардероб» или «примерочная».
- **Модули:** `handlers/wardrobe.py`, `services/wardrobe_service.py`, CRUD в `db/repositories.py` (строгий `user_id == owner_id`).
- **Сценарии:** Vision-разбор одежды с сохранением `telegram_file_id`, подбор образа с реальными фото под погоду и календарь (`send_media_group`), стирка/архив/возврат, примерочная («подойдёт ли к шкафу?») и сборы чемодана.

### Память дома / жизни (`life_vault_items`)
- **Точки входа:** `/vault`, меню «⚙ Ещё → 🧠 Память дома», свободные запросы «где лежит…», «что в аптечке», «что подарить», «куда сходить вдвоём», «мои анализы», «гарантия на…».
- **Модули:** `handlers/life_vault.py`, `services/life_vault_service.py`, планировщик `ReminderScheduler._tick_life_vault_alerts` (предупреждения за 14/3/0 дней).
- **Приватность:** записи `place`, `medkit` и `couple_wish` видны семье (`scope='household'`), но изменять/удалять может только владелец; `health_doc` жёстко зафиксирован как `personal` на уровне БД/репозитория и в сводке «Подготовка к врачу».

### Анти-паралич и автопилот контекста
- **Модуль:** `services/antiparalysis_service.py`, кнопки `dplan:unstick:*` / `dplan:to_idea:*` в `handlers/day_plan.py`, разбор фото «бардак / починить» и кнопка `antipar:shop:*` в `handlers/inbox.py`.
- **Поведение:** находит «висяки» в `day_plan_items` старше 5 дней в `utils/today.py`, оценивает перегруз календаря (3+ событий / 4+ часов), даёт утренний/вечерний брифинги и подсказки дефицита продуктов для магазина в `services/inbox_service.py`.

## Оптимизация и модуляризация (Спринт 16)

- **Репозитории `db/repos/*` + фасад `db/repositories.py`:** доменные модули `common.py`, `recipes_repo.py`, `calendar_repo.py`, `nutrition_repo.py`, `wardrobe_repo.py`, `life_vault_repo.py` с 100% обратным реэкспортом через `db.repositories`.
- **SQLite PRAGMAs и индексы (`db/database.py`):** `temp_store=MEMORY`, `cache_size=-16000`, `mmap_size=67108864` (для файловой БД) и 24 индекса на горячих таблицах; быстрые `SELECT 1 ... LIMIT 1` выходы в `_tick_meds` и `_tick_household_snoozes`.
## Жизненный цикл и чистота кода (`main.py`, `utils/time.py`)
- **Оптимизация (Спринт 16):** `temp_store=MEMORY`, `cache_size=-16000`, `mmap_size=67108864`, 24 горячих индекса, явный `db_conn.stop()` при `SIGTERM`, быстрые `SELECT 1 ... LIMIT 1` проверки в планировщике, `utc_now()` вместо `datetime.utcnow()`, снос `handlers/talk.py`, `handlers/zones.py`, `handlers/pantry.py` и `settings_menu_keyboard`.
- **Закрытие очереди и дальнейшая модуляризация (Спринт 17):** ручная замена/удаление 1 слота в «Меню на 3 дня» (`delete_meal_plan_slot`, `swap_meal_plan_slot`), inline-редактор срока годности холодильника (`FridgeExpiryState`, `clear_expires`), делегирование `food:*` -> `handlers/kitchen.py` и `move:focus` -> `handlers/focus_cafe.py`, перенос 7 доменов из `db/repositories.py` в `db/repos/*` (файл сокращён с `6 084` до `< 4 000` строк).

## Личный Агент / Продюсер дня (`Day Agent`, Спринт 18)

- **Точки входа:** `/agent` (`/producer`), кнопки «🎬 Агент дня» в `/today`, `⚙ Ещё` и `🗓 Расписание`, а также свободные запросы чата («что мне сейчас делать», «чем сейчас заняться», «составь расписание», «куда сходить вечером / на выходных», «культурные мероприятия»).
- **Модули:** `db/repos/day_agent_repo.py` (`agent_profiles`, `agent_day_blocks`), `services/day_agent_service.py`, `handlers/day_agent.py`, `ReminderScheduler._tick_day_agent`.
- **Возможности:** непересекающийся тайм-блокированный график дня (`HH:MM–HH:MM`) поверх календаря, `meal_plans`, `day_plan_items`, спорта, быта и обязательных окон досуга/отдыха; пошаговые плейбуки («С чего начать за 2 мин», «Как сделать на 100%», «На что обратить внимание», «Критерий готово») с прямыми переходами к рецептам, тренировкам и Кафе фокуса; культурный консьерж с сохранением в расписание или «Досуг пары» (`/vault`) и опциональными авто-пинками.

## Завершение модуляризации БД и батчинг (M1)
- **`db/database.py`:** все `CREATE TABLE IF NOT EXISTS` сведены в `init_db(conn)` (удалены дублирующие DDL-блоки из `ensure_columns()` и `seed_knowledge()`), все `CREATE INDEX IF NOT EXISTS` (включая 4 новых горячих индекса `idx_user_routines_user`, `idx_routine_steps_user_type_active`, `idx_custom_reminders_active_sent`, `idx_household_requests_status_snooze`) выполняются строго после `ensure_columns(conn)`. `ensure_columns()` проверяет `PRAGMA table_info(users)` за 1 проход через `_ensure_table_columns`, `seed_routines()` и `seed_knowledge()` используют pre-check и `executemany`.
- **`db/repos/*` и `db/repositories.py`:** оставшиеся 177 функций вынесены в `users_repo.py`, `routines_repo.py`, `planning_repo.py`, `karma_pulse_repo.py` (общие токен-хелперы `_TASK_FILLER_WORDS` / `_normalize_task_tokens` в `common.py`); `db/repositories.py` — чистый фасад реэкспортов (`< 600` строк) со 100% паритетом символов.
- **SQL-батчинг:** оптимизированы `ensure_user_tasks_for_date`, `list_regular_tasks`, `sync_overdue_day_plan_items`, `upsert_pulse_checkin`, `complete_shopping_trip`; добавлены batch-методы `list_active_custom_reminders_with_users`, `list_wellness_users`, `list_wellness_map`, `list_pulse_checkins_range`, `list_users_by_ids`, `points_summary`, `list_category_expense_sums_map`.

## Операционная гигиена, UX/CRUD, MCP 2.0 и живой цикл (Спринт 20)

- **Жизненный цикл процесса и `aiohttp` (`main.py`, `mcp_server/app_keys.py`):** при остановке по `SIGTERM` в `main.py` явно закрывается `default_executor` с ограничением ожидания зависших потоков (`os._exit(0)`), а команды `/evening` и `/week` зарегистрированы в `set_my_commands`; ключи `aiohttp.web.Application` в `mcp_server/app.py` и `mcp_server/oauth.py` вынесены в типизированные `web.AppKey` (`app_keys.py`, 0 `NotAppKeyWarning`); утилиты `tools/*.py` и тесты очищены от `.utcnow()`.
- **UX/CRUD и `Delete-first`:** пакетный разбор просрочки холодильника (`🧹 Разобрать просрочку` из `/pantry` и `/today`), переименование задач в `day_plan`, прямое inline-редактирование записей `journal_entries`, пункты `💊 Витамины` и `📊 Итоги недели` в `⚙ Ещё`, `🧽 Зона недели` в `🧹 Дом`, перенос `/shoplist` на `handlers/kitchen.py:send_shoplist` (удалён дубль в `handlers/guides.py`), уведомление партнёров и добивка хвостов в `kitchen:cook_done`.
- **MCP 2.0 (`mcp_server/tools.py`):** добавлены инструменты `hidl_get_day_agent`, `hidl_manage_day_agent`, `hidl_suggest_culture`, `hidl_get_wardrobe`, `hidl_get_life_vault`, `hidl_add_life_vault_item` с изоляцией `owner_id == user_id` и принудительным `scope='personal'` для `health_doc`.
- **Живой цикл дня/недели:** чат-управление блоками Агента дня (`inbox_parser`/`inbox_service`), живой веб-поиск культурной афиши в `day_agent_service.suggest_cultural_events` с офлайн-фолбэком, вечерний ритуал `/evening` (итог дня, перенос хвостов, предпросмотр завтра) + проактивный тик перед сном в `_tick_day_agent`, а также 7-дневный обзор `/week` (`services/weekly_review_service.py`, `handlers/stats.py`) с воскресным тиком `_tick_weekly_review` (учёт режима `student`).

## Умный продюсер дня v2 и синхронизация Плана дня (Спринт 21)

- **Read-only черновик завтра (`build_evening_review` -> `build_day_schedule`):** `sync_overdue_day_plan_items` вызывается только при `target_date <= today_str`, поэтому предпросмотр `/evening` не переносит незакрытые задачи на завтра в SQLite.
- **Утренний буфер `routine` (`45` мин) и умное планирование (`services/day_agent_service.py`):** первые 45 мин после подъёма защищены от задач и уборки; для взрослого без дел убран фейковый `Фокус-блок`; свежие и важные дела ставятся выше старых хвостов и дедуплицируются по уборке; выездные поручения/почта ограничиваются `10:00–20:00`, ремонты превращаются в 15-мин шаг «осмотр и список покупок», быстрые дела занимают 15 мин; LLM-разбор `_plan_tasks_with_llm` уточняет формулировки и `context_note` в границах детерминированных ограничений.
- **Синхронизация и отмена в чате (`inbox_parser`, `inbox_service`, `day_plan`, `day_agent_repo`):** фразы вида «планы сменились, … не берём» удаляют задачу по пересечению основ (`find_open_day_plan_item_by_title` на горизонте `[today, tomorrow, -7d]`) и сбрасывают устаревшие `planned`-блоки (`delete_planned_agent_blocks`, `delete_planned_agent_blocks_by_source`, авто-синк `_needs_schedule_auto_sync`).

## Полировка живого дня и пакетный разбор хвостов (Спринт 22)

- **Человечный тон и компактный `/today` (`services/karma_service.py`, `utils/today.py`):** режим `alarm` отображается как `Режим спасения`, регулярка без «давно не обновлялось» -> «пора обновить», убран повтор названий домашних дел в верхней сводке, обрезка кнопок по словам (`_clip_label`) и быстрый переход `[🧹 Хвосты (N)]`.
- **Пакетный триаж старых задач (`handlers/day_plan.py`, `handlers/day_agent.py`):** `dplan:stale_triage:{page}` с действиями `stale_done`, `stale_idea`, `stale_del`, `stale_all_idea_ask/do`, изоляцией `get_day_plan_item(db, uid, item_id)` и синхронизацией через `sync_removed_day_plan_item`; `/agent` синхронизирован через `antiparalysis_service.find_stale_tasks`.
- **Буферы расписания (`services/day_agent_service.py`):** `_IN_PERSON_EVENT_RE` добавляет 20-мин буфер дороги до очных событий, а `_allocate_wellness_and_hobby_blocks` оставляет 15-мин буфер после тренировки перед началом фиксированных встреч/занятий.

## Спокойная и модульная HiDL (Спринт 23)

- **Модули профиля (`utils/profile.py`, `db/repos/users_repo.py`, `keyboards/common.py`):** 5 доменов (`day`, `kitchen`, `home`, `wellness`, `family`) управляются через `users.enabled_modules_json` и `users.karma_enabled`, динамически фильтруя `main_menu_keyboard`, `more_menu_keyboard`, `/start` и настройки (`⚙ Настройки → 🧩 Модули`, `🎮 Карма и тон`).
- **`/today` без чувства вины (`utils/today.py`, `handlers/day_plan.py`):** gating секций и кнопок по модулям и свежести (`get_domain_freshness`, тихий пропуск заброшенных `КБЖУ 0/…` и `>7д` протухшей кладовки), баннер `🌱 С чистого листа` после `>= 3` дней паузы (`get_user_last_activity_date`, `last_fresh_start_date`) и мягкая амнистия задач старше 14 дней в `Идеи` (`dplan:stale_amnesty_ask/do`).
- **Агент дня `⚓ Якоря дня` + `🌊 День поехал` (`services/day_agent_service.py`, `handlers/day_agent.py`):** `agent_profiles.schedule_style` (`anchors` vs `timeline`), переключение в настройках агента и кнопка `🌊 День поехал` (`replan_from_now=True`) для пересборки остатка дня от текущего времени без прошедших слотов.

## Сквозная модульность, компактный `/today`, ревизия и аналитика (Спринт 24)

- **Планировщик и zero-guilt карма (`scheduler/reminder.py`, `services/karma_service.py`):** все доменные тики фильтруются по `is_module_enabled` (`wellness`, `home`, `kitchen`, `family`), а при `karma_enabled=0` не начисляются штрафы и долги (`record_karma_event`).
- **Сквозная согласованность (`handlers/{pulse,start}.py`, `services/{day_agent_service,weekly_review_service,context_builder}.py`):** экраны `/pulse` («Сон и ритм»), `/evening`, `/week`, `/help` и LLM-снимок адаптированы к модулям и выключенной карме.
- **Самораскрывающийся инбокс и компактный `/today` (`services/inbox_service.py`, `handlers/{settings,menu}.py`, `utils/today.py`):** кнопка `➕ Подключить «Модуль»` (`settings:mod_enable:*`) при захвате сущности из скрытого домена и 1-тап переключатель `/today` `🗜 Коротко` ↔ `📋 Подробно` (`users.today_compact`).
- **Ревизия холодильника и аналитика (`db/repos/pantry_repo.py`, `handlers/{kitchen,stats}.py`, `services/analytics_service.py`, `tools/retention_report.py`):** постраничная ревизия кладовки (`✅ Есть` / `🗑 Нет` / `✅ Всё актуально`), владелец-only `/admin_stats` и read-only CLI-отчёт по DAU/WAU и D2/D7 удержанию.

## Единый агент HiDL, умный планировщик, живые итоги недели и прод-фиксы (Спринт 25)

- **Стабильность прода и парсер КБЖУ (`db/repos/karma_pulse_repo.py`, `handlers/wellness.py`, `services/fitness_nutrition.py`, `services/analytics_service.py`):** атомарный `INSERT OR IGNORE` в `day_plans` при параллельных сообщениях; безопасный `callback.answer()` при протухшем `waterconfirm` и учёт `karma_enabled`; корректное распознавание уточнений КБЖУ с «гр.150» / «без молока» / «две чайных ложки»; учёт списаний холодильника (`is_active=0`) в `analytics_service`.
- **Адекватный планировщик дня и единая идентичность `🧭 Мой день` (`services/day_agent_service.py`, `db/repos/day_agent_repo.py`, `handlers/day_agent.py`, `keyboards/common.py`, `utils/today.py`):** жёсткие биологические окна еды, спорта и уборки (без ночного «Завтрака» в `21:40` и тренировки в `22:40`), учёт съеденных и отключённых слотов, дефолтный город по таймзоне (`Asia/Novosibirsk` -> `Новосибирск`), унификация «Агента» в `🧭 Мой день` с `🌊 День поехал` из `/today`.
- **Живые итоги недели (`services/weekly_review_service.py`, `scheduler/reminder.py`, `handlers/stats.py`, `handlers/settings.py`):** удаление дубля `/weekly_report` (алиас `/week`), LLM- и детерминированный синтез с реальными закрытыми задачами, висяками, трениями слотов и общими бытовыми итогами пары, плюс авто-доставка по воскресеньям всем взрослым пользователям (`users.weekly_digest_enabled`).
- **Честный Пульс и NL-инбокс (`services/{pulse_service,inbox_parser,inbox_service}.py`, `handlers/pulse.py`, `utils/profile.py`):** отключаемые слоты пульса (`users.disabled_pulse_slots_json`, фразы «я не обедаю» и экран `⚙️ Слоты дня`), 60-мин окно возврата штрафа (`grace_refunded`) при отметке после `ignored`, мульти-слоты («проснулся и позавтракал») и закрытие регулярных домашних задач (`regular_tasks`) из текста/голоса.

## Глубокий аудит прода и апгрейд интеллекта (Спринт 26)

- **Слой БД и планировщика (`db/database.py`, `db/repositories.py`, `db/repos/*`, `scheduler/reminder.py`, `main.py`):** 100% паритет экспорта `day_agent_repo` в фасаде, автовыравнивание `agent_profiles.city` по таймзоне (`city_is_custom=0`, `sync_agent_city_for_timezone`), `user_id` ownership в `mark_day_plan_item_done`, `postpone_regular_task` от `max(current_due, today)`, восстановление зависших `inbox_messages` (`status='received'`) и персистентный `dialog_history_json`, `misfire_grace_time=300` и изоляция таймаутами/потоками в APScheduler.
- **NL-понимание, STT и память (`services/{stt,context_builder,inbox_parser,inbox_service}.py`, `handlers/{inbox,natural}.py`):** мульти-клаузные обновления профиля/расписания (`activity_level`, merge `meal_times`, `pulse_slot_toggle`) без мусорной записи в дневник, парсер сроков холодильника (`pantry_expiry`), словарь холодильника/рецептов в STT-подсказках и фонетическом сопоставлении еды, персистентные короткие ответы («Да», «Выбираю…», «Я так всегда ем!») и `Delete-first` удаление обхода `pantry_patterns` из `handlers/natural.py`.
- **Агент дня, кухня и проактивность (`services/{day_agent_service,antiparalysis_service,weekly_review_service,advice_service,kitchen_ai,fitness_nutrition}.py`, `db/repos/{pantry,recipes}_repo.py`):** учёт отбоя после полуночи (`+24h`), пост-встречные буферы, сохранение тихого `anchors`-дефолта, строгая фильтрация просрочки в рецептах и плане меню (`list_active_fresh_pantry_items`), автоархивация прошлых `meal_plans` (`expired`) и изоляция `meal_profile` в общем доме (строгая сохранность `'vegan'`).
- **Пульс, карма, UX и MCP (`services/{pulse_service,karma_service}.py`, `handlers/{pulse,menu,settings}.py`, `utils/today.py`, `mcp_server/{app,tools}.py`):** `SLOT_MAX_AGE` (тихое закрытие старых слотов того же дня `#10892`), расширенные окна еды `[30, 35, 40]` и подъёма `[30, 40, 50]` + 180-мин grace-окно для подъёма, сбалансированная карма (`-5`/`+1` долг за игнор, `-2`/`+0` за пропуск, `+4..+6` за выполнение, динамический `grace_refund`), 1-тап `pulse:slot_off:<slot_key>` при `>= 3` пропусках за 7 дн., `is_student` на утреннем чеклисте гигиены, `more:menu(user)`, `food:plate` -> `nutrition.render_kbju_card`, видимость `🌱 Отпустить старые` в `/today`, синхронизация города в `/settings`, проверка `user_id` и clean shutdown `asyncio.Event` в MCP-сервере.

## Тихая, нетоксичная HiDL, коллапс слотов и пауза из речи (Спринт 27)

- **Адаптивная тишина и коллапс слотов (`services/pulse_service.py`):** при наложении слотов (`next_slot <= now + 45 мин`) более ранний слот (например, `dinner` перед `winddown`) тихо закрывается как `skipped` без двойного пинга; при `>= 4` игнорах на `>= 2` разных днях и `0` выполненных за 3 дня пульс автоматически ставит паузу на 7 дней с одним спокойным сообщением и кнопкой `▶️ Вернуть пульс` (`pause:resume`); при `score=0` не дублируется сообщение о `-5 → 0/100`.
- **Мягкие весы и фоновая гигиена меню (`scheduler/reminder.py`):** `_tick_weight_prompt` пропускает пользователя в режиме тишины пульса (`is_user_in_pulse_silence`) и не штрафует за пропуск весов при `score <= 0`; `_tick_regular_tasks_hygiene` дополнительно архивирует просроченные `meal_plans` (`plan_date < today`) в `'expired'` в фоне без необходимости открывать экран кухни.
- **Пауза из жизненного контекста (`services/{inbox_parser,inbox_service}.py`, `handlers/pause.py`):** `is_disrupted_routine_signal` распознаёт перелёты, дорогу, командировку и сбитый режим (с защитой от отрицаний и вопросов), добавляя кнопки `🧘 Пауза на 1 дн.` / `🧘 Пауза на 2 дн.` (`pause:quick:1|2`), обработанные в `pause_quick_action` с защитой от протухших callback.
- **Чистый shutdown и фильтр шума Telegram (`main.py`):** `_TelegramPollingNoiseFilter` троттлит повторяющиеся транзиентные `Failed to fetch updates` / `Sleep for ...` ошибки (раз в 10 мин на маркер, не скрывая реальные ошибки и конфликты); `start_polling` запускается с `polling_timeout=10, handle_signals=True, close_bot_session=False`, чтобы сессия закрывалась один раз с жёсткими таймаутами.

## Живой голос, память, тихий UX и честные настройки (Спринт 28)

- **Нетоксичный Пульс и Карма (`services/pulse_service.py`, `services/karma_service.py`, `utils/tone.py`, `handlers/inbox.py`, `handlers/finance.py`, `handlers/natural.py`):** `_effective_tone` учитывает `soft` / `neutral` / `pushy` (всегда `soft` для `student`) во всех слотах и `check_night_violation`; убраны КАПС-эскалации, шейминг и bleed чужих пропусков в `wake`; `KARMA_MODES` переименован (`Строгая мама` → `Честная опора`), `TONE_LABELS` (`Бережный` / `Ровный` / `Прямой`), скрыты внутренние метки `Пометка модели` / `Заметка модели`, `handlers/natural.py:130` приведён к нейтральному роду.
- **Память, живой диалог и смена питания (`services/{inbox_parser,inbox_service,context_builder,advice_service,weekly_review_service}.py`, `handlers/ask_mom.py`):** живые приветствия и рефлексии идут в LLM при `is_configured()` (`temperature=0.35`, `_DIALOG_MAX_TURNS=12`), единый тёплый голос с уточняющими вопросами без дежурных лекций; owner-only `recent_journal_snippets` питают `context_builder`, портрет привычек и `weekly_review_service`; `is_meal_profile_change_signal` предлагает 1-тап `settings:meal_profile:omnivore`; `advice_service` ротирует карточки и использует LLM с заземлением в суть карточки; свободный текст `/ask_mom` отвечает через LLM с контекстом дня.
- **Тихий UX и честные настройки (`scheduler/reminder.py`, `handlers/{settings,menu,help_now,start,day_agent}.py`, `services/day_agent_service.py`, `utils/today.py`):** `_tick_affirmations` уважает `affirm_mode == "off"` и `is_user_in_pulse_silence`, `affirm_enabled` синхронизирован с `affirm_mode`; добавлены `settings:tone_menu`, `settings:tone:*` (привязан `set:tone`) и `settings:meal_profile:*`; `⚙ Ещё` свёрнут до 8 ключевых пунктов (`more:expand` / `more:collapse`); `help:ack` даёт обратную связь; исправлено противоречие пустого `/evening`.

## 24ч память диалога, накопительный портрет и чистый shutdown (Спринт 29)

- **Непрерывный диалог и память (`services/{inbox_service,inbox_parser,context_builder,weekly_review_service}.py`):** `_DIALOG_TTL_SEC` увеличен до `24 * 3600` (короткие шорткаты по-прежнему ограничены `_SHORTCUT_TTL_SEC = 20 * 60` по `ts`); на живых `chat`/`support` убраны квитанции `«Бережно сохранила мысль в 📓 Дневник.»`; `refresh_user_portrait_if_needed` накопительно складывает 3 секции (`Что важно:`, `Паттерны (силы и триггеры):`, `Открытые нити:`) в `user_profile_memory.portrait_text` (0 новых таблиц, офлайн-фолбэк сохраняет открытые нити, owner-only + `student` изоляция), а `weekly_review_service` обновляет портрет best-effort после недельного обзора.
- **Тёплый `wake`, единое меню и быстрый выход (`services/pulse_service.py`, `keyboards/common.py`, `handlers/menu.py`, `main.py`):** утренний слот `wake` подтягивает `open_thread` через `repo.get_or_create_profile_memory` (без карма-бейджа при `karma_enabled=0`/`soft`/`alarm`, пропущено для `student`); `more_menu_keyboard` (8 кнопок) и `more_menu_expanded_keyboard` сведены в `keyboards/common.py` (дубли в `handlers/menu.py` удалены); `_find_lingering_threads` ловит daemon-потоки пула и завершает процесс после flush/shutdown без 20-с `SIGKILL`, обновлена команда `BotCommand("agent", "Мой день и расписание")`.

## Tool-calling EA-агент (Спринт 30)

- **LLM tool-calling (`llm_client.py`):** `ToolCall`, `ToolCompletionResult` и `LLMClient.complete_with_tools(...)` (OpenAI + DeepSeek/Qwen failover, восстановление битого JSON аргументов, проверка квоты по `telegram_id`, ретраи).
- **Поиск и перенос календаря (`db/repos/calendar_repo.py`, `db/repositories.py`, `services/calendar_service.py`):** 6 новых owner-scoped repo-хелперов со 100% паритетом реэкспорта (сброс `pre_alert_sent = 0`), `search_events` (русский стемминг по `calendar_events` и `schedule_events`) и `reschedule_unified_event` (сохранение длительности, локальный SQLite + GCal `PATCH`).
- **Многошаговый EA-цикл (`services/ea_agent_service.py`, `services/inbox_service.py`):** ограниченный цикл (`MAX_STEPS = 5`, `TOTAL_TIMEOUT_SEC = 25.0`), маршрутизация `should_use_ea_agent` (простые логи остаются на быстром пути), read-инструменты (`get_today_snapshot`, `search_calendar_events`, `list_tasks`, `search_journal`, `search_pantry_and_recipes` скрыт/заблокирован для `student`, `web_search`), безопасные записи (`create_reminder`, `create_task`, `create_calendar_event`, честный `draft_message` с `sent: False`) и действия через подтверждение (`ea_reschedule_event`, `ea_delete_event`, `ea_replan_week` → `status='awaiting_confirm'`, подключены к `confirm_inbox_action`/`reject_inbox_action`).

## Свободные окна, цены, люди/факты и настройки из чата (Спринт 31)

- **Календарь и счета (`db/repos/planning_repo.py`, `services/calendar_service.py`):** фикс конца месяца в `bills_due_soon` (`calendar.monthrange` вместо `min(28, ...)`); `is_all_day`/`is_busy` в `search_events` и owner-scoped `find_free_slots` (таймзона, `wake_up_time`..`sleep_time`, слияние занятых интервалов).
- **Память людей и фактов (`services/context_builder.py`):** `save_user_contact_or_fact` и `list_user_contacts_and_facts` хранят секцию `Люди и факты:` (макс. 20 записей, `owner_id`) в `user_profile_memory.portrait_text` (0 новых таблиц, сохраняется при LLM-свёртке и в офлайн-фолбэке).
- **Новые EA-инструменты (`services/ea_agent_service.py`, `services/inbox_service.py`):** 17 adult / 15 `student` инструментов — добавлены `find_free_slots`, `compare_shopping_prices` (`ordered: False`, блок для `student`), `remember_contact_or_fact` (обогащает `draft_message`) и `propose_update_preference` (`ea_update_pref`, через `awaiting_confirm`: `tone`, `meal_profile`, `disabled_pulse_slots`, `pause_days`, `goal`, с проверками `owner_id` и `student`).

## Структурный рефакторинг монолитов и shutdown (Спринт 32)

- **Чистые sibling-модули со 100% реэкспортом (без изменения поведения):**
  - `services/inbox_service.py` (`5 620 → 4 670`) → `inbox_formatting.py` (612), `inbox_pantry_helpers.py` (184), `inbox_rollback.py` (269).
  - `services/kitchen_ai.py` (`4 553 → 3 206`) → `kitchen_matching.py` (1 443; 81/81 символов, 0 DB/IO/`aiogram`).
  - `services/pulse_service.py` (`2 255 → 1 851`) → `pulse_copy.py` (436; оба без `aiogram` при импорте).
  - `scheduler/reminder.py` (`2 211 → 2 151`) → `scheduler/helpers.py` (84; без изменений джобов).
  - `services/ea_agent_service.py` (`1 534 → 1 057`) → `ea_agent_schemas.py` (564; + `_record_ea_action` / `_mark_action_executed`).
- **Shutdown (`main.py`):** per-step тайминги, ограниченный `shutdown_asyncgens(timeout=2.0)` и безусловный `os._exit(0)` после flush/shutdown логов при `exit_on_lingering=True` (устраняет зависание `stop-sigterm` после `HiDL shutdown complete.`).

## Гигиена ошибок, границы SQL и консолидация утилит (Спринт 34)

- **Raw SQL → `db/repos/*`:** добавлены `db/repos/desk_repo.py` (32 функции ← `services/desk_service.py`, 41 `.execute(`), `db/repos/analytics_repo.py` (4 функции ← `services/analytics_service.py`, 4 `.execute(`) и расширен `db/repos/mcp_auth_repo.py` (+8 функций ← `mcp_server/oauth.py`, 10 `.execute(`). В сервисах/OAuth осталось `0` `.execute(`, паритет `db/repositories.py` = 100%.
- **Чистые исключения и декомпозиция `settings_select`:** удалён `debug_aiogram.py` и мёртвый toggle `legacy_pings_enabled` в `handlers/pulse.py`; в `handlers/settings.py` (0 bare `except:`, 0 raw `.edit_text()`) `settings_select` разбит на 5 `_handle_settings_*` хелперов; очищены широкие/немые `except:` в `handlers/custom_reminders.py`, `utils/today.py`, `services/inbox_meal_stt.py` и `llm_client.py`.
- **Канонические утилиты и `llm_client.py`:** `utils/time.py` (`naive_utc`, `hhmm_to_min`, `min_to_hhmm`), `utils/texts.py` (`ru_stem`, `safe_json_dict`); `llm_client.py` (`1 105 → 983L`) использует единый `_post_chat_completion_with_retry`. В `tests/test_sprint33_monolith_decomposition.py` 90 холодных сабпроцессов забатчены в 11.


## Полная декомпозиция оставшихся 11 монолитов (Спринт 33)

Все 11 оставшихся крупных файлов разложены за один проход в 55 новых cohesive sibling-модулей со 100% реэкспортом публичных и `_`-приватных символов через исходные фасады (0 удалённых `.py`, 0 `.utcnow()`, динамический `_hub()` lookup для сохранения совместимости с `unittest.mock.patch`):

- **DB, планировщик и MCP (M1):**
  - `db/database.py` (`1 762 → 146`) → `db/schema_core.py` (520), `db/schema_life_os.py` (498), `db/migrations.py` (283), `db/seeds.py` (353).
  - `scheduler/reminder.py` (`2 151 → 139`) → `scheduler/jobs_core.py` (434), `scheduler/jobs_routines.py` (487), `scheduler/jobs_wellness.py` (646), `scheduler/jobs_proactive.py` (623); `ReminderScheduler` сохраняет все 42 метода, `_tick_desk_outbox` держит ленивый импорт `independent_connection`.
  - `mcp_server/tools.py` (`2 552 → 95`) → `mcp_server/tools_common.py` (131), `mcp_server/tools_read.py` (685), `mcp_server/tools_write.py` (336), `mcp_server/tools_life.py` (748), `mcp_server/tools_registry.py` (793); полностью `aiogram`-free при импорте, `user_id == owner_id` и `student` изоляция сохранены.
- **Пульс, календарь и Агент дня (M2):**
  - `services/pulse_service.py` (`1 851 → 92`) → `pulse_slots.py` (217), `pulse_cards.py` (336), `pulse_checkins.py` (894), `pulse_engine.py` (490); `pulse_service` и все `pulse_*.py` без `aiogram` при импорте.
  - `services/calendar_service.py` (`2 029 → 82`) → `calendar_ics.py` (544), `calendar_gcal.py` (473), `calendar_events.py` (764), `calendar_alerts.py` (323).
  - `services/day_agent_service.py` (`2 352 → 86`) → `day_agent_windows.py` (507), `day_agent_planner.py` (929), `day_agent_playbooks.py` (577), `day_agent_actions.py` (439).
- **Кухня и КБЖУ/фитнес (M3):**
  - `services/kitchen_ai.py` (`3 206 → 208`) → `kitchen_recipes.py` (773), `kitchen_meal_plan.py` (861), `kitchen_adapt_chef.py` (408), `kitchen_cart.py` (402), `kitchen_recipe_import.py` (811).
  - `services/fitness_nutrition.py` (`3 071 → 199`) → `nutrition_catalog.py` (797), `nutrition_labels.py` (563), `nutrition_meal_parser.py` (973), `fitness_scale.py` (433), `fitness_workouts.py` (388).
- **Хендлеры кухни (M4):**
  - `handlers/kitchen.py` (`4 114 → 373`) → `kitchen_common.py` (472), `kitchen_shop.py` (308), `kitchen_recipes.py` (943), `kitchen_cooking.py` (652), `kitchen_mealplan.py` (386), `kitchen_fridge.py` (690), `kitchen_import_chef.py` (758); сохранены порядок регистрации 80 биндингов `router` и алиасы идентичности из `kitchen_ai`.
- **Инбокс и NL-парсер (M5):**
  - `services/inbox_parser.py` (`3 344 → 264`) → `inbox_temporal.py` (455), `inbox_signals.py` (744), `inbox_cleaners.py` (504), `inbox_guardrails.py` (600), `inbox_offline_llm.py` (1 200).
  - `services/inbox_service.py` (`4 670 → 256`) → `inbox_meal_stt.py` (462), `inbox_persist_core.py` (765), `inbox_persist_life.py` (601), `inbox_dialog.py` (209), `inbox_queries_food.py` (617), `inbox_queries.py` (541), `inbox_actions.py` (546), `inbox_pipeline.py` (1 075).







