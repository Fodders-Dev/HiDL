# HiDL Status

- **Релиз / Спринт:** Sprint 25 (`HiDL = Единый Личный Агент`), выкачен на `rodnya` (`74daf5a`).
- **Продакшен (`rodnya`, `130.12.46.239`):** сервисы `hidl.service` и `hidl-mcp.service` → `active / active`, `Run polling for bot @HiDL_bot`, бэкап `/var/lib/hidl/backups/hidl_pre_sprint25.db` (`BACKUP_QUICK_CHECK: ok`), продовая БД `PROD_DB_QUICK_CHECK: ok`, `SPRINT25_COLS_PRESENT: True`.

## Что сделано в Sprint 25
1. **Фикс прод-багов (аудит 2026-12-08..13):**
   - `db/repos/karma_pulse_repo.py`: атомарный `INSERT OR IGNORE INTO day_plans` в `rollover_unfinished_day_plan_items` и `sync_overdue_day_plan_items` (фикс гонки `IntegrityError: UNIQUE constraint failed: day_plans.user_id, day_plans.plan_date`).
   - `handlers/wellness.py`: безопасный ответ на callback (`_safe_callback_answer`) + `safe_edit` + скрытие строки кармы при `karma_enabled=0`.
   - `services/fitness_nutrition.py`: расширено уточнение блюда (`looks_like_meal_clarification`) для фраз вида «Хлеба гр.150. Сыров гр.100», без молока/сахара.
   - `services/analytics_service.py`: убрана фильтрация удалённых `pantry_items` (`is_active = 1`) при сборе активности и метрик за 7 дней (на проде теперь корректно видны `Обновлений холодильника: 4`).
2. **Умный планировщик дня (`services/day_agent_service.py`, `db/repos/day_agent_repo.py`):**
   - Биологические окна питания, спорта, прогулок, выездов и домашних дел (завтрак не в `21:40`, ужин и тяжёлые дела не перед сном, пропуск отключённых и уже съеденных слотов питания).
   - Город профиля по умолчанию определяется из `users.timezone` (`Asia/Novosibirsk` → `Новосибирск`).
   - Унификация UI: кнопка и экран «🧭 Мой день» (синонимы `/agent`, `/producer`, `agent:*` сохранены) + «🌊 День поехал» + воскресная ссылка на итоги.
3. **Живые итоги недели (`services/weekly_review_service.py`, `scheduler/reminder.py`, `handlers/stats.py`, `handlers/settings.py`):**
   - Настоящие хайлайты за 7 дней: выполненные и зависшие задачи, заметки дня, повторяющиеся пропущенные слоты пульса, подсказка ревизии холодильника, счётчик общих домашних дел без утечки личных деталей, LLM-синтез + детерминированный фолбэк.
   - `/weekly_report` объединено с `/week`; автоматическая рассылка по воскресеньям (`19:00–21:00` локального времени) для взрослых пользователей по умолчанию (`users.weekly_digest_enabled`, переключатель в `/settings`).
4. **Честный пульс и NL-инбокс (`services/pulse_service.py`, `handlers/pulse.py`, `services/inbox_parser.py`, `services/inbox_service.py`):**
   - Персональные отключаемые слоты (`users.disabled_pulse_slots_json`, экран `⚙️ Слоты дня` и фразы «я не обедаю» / «в обед не ем», без срабатывания на разовые отгулы).
   - Возврат штрафа кармы (`grace_refunded`) при закрытии `ignored`-слота в течение 60 минут.
   - Составной `pulse_log` («Проснулся и позавтракал» → `wake` + `breakfast` с русскими названиями) и авто-закрытие совпадающих регулярных дел по дому (`_match_regular_task_by_text`).

## Проверки
- Локально: `python -m unittest discover -s tests -p "test_*.py"` → **Ran 328 tests in 220.105s -> OK**; `python -m tests.smoke` → **`[SMOKE] OK`**.
- На `rodnya` (Python 3.12): `tests/test_sprint{18,20,21,22,23,24,25}_*.py` → **Ran 36 tests in 22.183s -> OK**; `tests.smoke` → **`[SMOKE] OK`**; `tools.retention_report` → ОК; `RESTART_MS: 6339`.
