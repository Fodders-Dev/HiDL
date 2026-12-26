# Sprint 27 — Тихий, нетоксичный и контекстный HiDL

Основан на 14-дневном read-only аудите `rodnya` (`2026-12-13..2026-12-26`).

## Выявленные проблемы прода
1. **Спам-долбёжка молчащих пользователей:** при `0` ответов 10 дней подряд HiDL продолжал слать 6 слотов в день и списывать `-5` на уже нулевой счёт (`user_id=1`: `score=0`, `net=-132`; `user_id=7`: `score=0`, `net=-75`, ручная пауза до `2027-01-19`).
2. **Двойной выстрел просроченного слота:** `2026-12-25` `dinner` (`20:30 MSK`) и `winddown` (`22:30 MSK`) получили пинг в одну и ту же секунду (`23:12 MSK`).
3. **Штраф за весы при полном молчании:** `-10` за `Пропуск весов 7+ дней` при нулевой активности.
4. **Нет действий из контекста речи:** `#162` («я сегодня на самолет, так что режим сбит») сохранялось в дневник без предложения поставить паузу.
5. **Тухнущие `meal_plans`:** все 30 записей до `2026-12-06` оставались в `'planned'`, потому что архивация висела только на открытии кухни.
6. **Shutdown и ночной шум Telegram:** `SIGKILL` после 30с на `SIGTERM` (`2026-12-25 06:54`) и 42 `ERROR` / 47 `WARNING` из-за ночного окна Telegram `01:14–01:16 UTC`.

## Что сделано
- `services/pulse_service.py`: коллапс перекрывшихся слотов (`OVERLAP_COLLAPSE_MINUTES = 45`), адаптивная тихая пауза (`AUTO_QUIET_DAYS = 3`, `AUTO_QUIET_MIN_IGNORED = 4`, `AUTO_QUIET_PAUSE_DAYS = 7`) с кнопкой `pause:resume`, подавление спама `-5 → 0/100`.
- `scheduler/reminder.py`: пропуск весов и штрафа при тишине пульса или `score <= 0`; фоновая архивация прошлых `meal_plans` в `_tick_regular_tasks_hygiene`.
- `services/inbox_parser.py`, `services/inbox_service.py`, `handlers/pause.py`: `is_disrupted_routine_signal` + кнопки `pause:quick:1` / `pause:quick:2` + безопасный `_safe_answer`.
- `main.py`: `_TelegramPollingNoiseFilter` (cooldown 600 с на транзиентные маркеры) + `start_polling(polling_timeout=10, handle_signals=True, close_bot_session=False)`.
- `tests/test_sprint27_quiet_hygiene_and_travel.py`: 6 регрессионных `:memory:` тестов.
