# HiDL Status

- **Релиз / Спринт:** Sprint 26 (Глубокий аудит прода, баланс Пульса/Кармы, кухня, Агент дня, UX и MCP), на базе Sprint 25 (`74daf5a`).
- **Продакшен (`rodnya`, `130.12.46.239`):** сервисы `hidl.service` и `hidl-mcp.service`, продовая БД `PROD_DB_QUICK_CHECK: ok`, инвариант `wellness_settings.meal_profile='vegan'` для `user_id=1` сохранён.

## Что сделано в Sprint 26 (M1–M5)
1. **БД и APScheduler (M1):**
   - `db/repositories.py` доведён до 100% паритета экспорта (`day_agent_repo`), добавлен `sync_agent_city_for_timezone` (`city_is_custom=0`) и проверка `user_id` в `mark_day_plan_item_done`.
   - `postpone_regular_task` считает следующую дату от `max(current_due, today_iso)`; добавлено восстановление зависших `inbox_messages` (`status='received'`) и персистентный `dialog_history_json` в `user_profile_memory`.
   - `scheduler/reminder.py`: `misfire_grace_time=300`, изоляция тиков таймаутами, асинхронный heartbeat и чистый shutdown.
2. **Пульс дня, Карма, UX и MCP (M5):**
   - `services/pulse_service.py`: `SLOT_MAX_AGE` закрывает протухшие слоты того же дня (`#10892`) без пингов и штрафа; расширены окна еды (`[30, 35, 40]` → 105м) и подъёма (`[30, 40, 50]` → 120м, grace-возврат 180м, `#10884`, `#116`).
   - `services/karma_service.py` + `services/pulse_service.py`: баланс кармы (`-5` / `+1` долг за игнор, `-2` / `+0` долг за честный пропуск, `+4..+6` за выполнение), динамический `grace_refund` по фактической дельте `checkin_ignored`, 1-тап кнопка `pulse:slot_off:<slot_key>` при `>= 3` пропусках за 7 дней и отдельный хендлер `cb_pulse_slot_off` в `handlers/pulse.py`.
   - `handlers/{pulse,menu,settings}.py` & `utils/today.py`: передача `is_student` в `cb_pulse_hygiene`, `more:menu` с `user`, `food:plate` → `nutrition.render_kbju_card`, показ `🌱 Отпустить старые` при наличии `ancient_stale`, вызов `sync_agent_city_for_timezone` при смене таймзоны в `/settings`.
   - `mcp_server/{app,tools}.py`: передача `user_id=uid` в `mark_day_plan_item_done` и `asyncio.Event` вместо мутации `app[MCP_SHUTTING_DOWN_KEY]` при остановке (0 `DeprecationWarning`).

## Проверки
- Статические аудиты: `utcnow_ok`, `parity_ok`.
- Целевые прогоны (`tests.test_m5_pulse_ux_mcp`, `test_sprint10_karma_pulse`, `test_sprint11_brain_advice`, `test_audit_fixes_v1`, `test_pulse_card_cleanup`, `test_sprint25_unified_hidl_agent_and_prod_fixes`, `test_mcp_server`, `test_breakfast_pulse`, `test_milestone2_pulse_karma_sleep`): все целевые наборы зелёные (`Ran 40 tests in 36.120s -> OK` + `Ran 29 tests in 13.063s -> OK`).
