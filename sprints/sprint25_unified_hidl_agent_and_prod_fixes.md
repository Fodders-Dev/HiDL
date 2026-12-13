# Спринт 25 — HiDL как единый агент, умный план дня, живые итоги недели, слоты пульса и фикс прод-багов

## Контекст
Аудит реального прода за 8–13 декабря (`rodnya`) выявил 3 технических сбоя (`UNIQUE constraint failed: day_plans`, падение `waterconfirm` при `query is too old`, уход уточнения КБЖУ в дневник) и главные продуктовые боли: Агент воспринимался как отдельная сломанная фича и ставил «Завтрак/Обед/Тренировку» на поздний вечер, Пульс штрафовал за привычный режим («не обедаю») и не прощал ответ через 25 секунд после `ignored`, а недельные итоги приходили только при `proactive_enabled=1` и состояли из сухих счётчиков.

## Реализованные треки
1. **Фикс 3 прод-багов и аналитики:**
   - Атомарный `INSERT OR IGNORE` для `day_plans` (`db/repos/karma_pulse_repo.py`).
   - Защита `water_confirm` от `TelegramBadRequest("query is too old")` и гейтинг текста кармы (`handlers/wellness.py`).
   - Расширение `looks_like_meal_clarification` для `гр.150`, склонений «ложки/куска/порции» и модификаторов «без молока / с сахаром» (`services/fitness_nutrition.py`).
   - Учёт списаний `pantry_items` (`is_active=0`) в `services/analytics_service.py`.
2. **Умный планировщик (`services/day_agent_service.py`, `db/repos/day_agent_repo.py`):**
   - Жёсткие биологические окна еды, спорта, прогулок и бытовых дел + фильтр уже съеденных и отключённых слотов.
   - Дефолтный город `agent_profiles.city` определяется по `users.timezone`.
3. **Единый «🧭 Мой день» (`Delete-first`):**
   - Удалён дубль `/weekly_report` (`handlers/stats.py` -> алиас `/week`).
   - «Агент дня» объединён с `/today` и меню под единым названием **`🧭 Мой день`** (с сохранением `/agent`, `/producer`, `agent:*`).
4. **Живые итоги недели (`services/weekly_review_service.py`, `scheduler/reminder.py`, `handlers/settings.py`):**
   - Сводка побед, висяков, трения слотов пульса, состояния кухни/дома и пары; LLM-синтез с детерминированным фолбэком; воскресная доставка всем взрослым пользователям (`users.weekly_digest_enabled`).
5. **Честный Пульс и NL-качество (`services/{pulse_service,inbox_parser,inbox_service}.py`, `handlers/pulse.py`, `utils/profile.py`):**
   - Отключаемые слоты (`users.disabled_pulse_slots_json`, чат-триггеры «я не обедаю» и экран `⚙️ Слоты дня`).
   - 60-мин grace-окно возврата штрафа при закрытии `ignored` чек-ина.
   - Мульти-слот разбор («проснулся и позавтракал») и авто-закрытие `regular_tasks` из сообщений о быте.
