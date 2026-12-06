# HIDL_bot — Статус

- **Ветка:** `main` (подготовлен **Спринт 20** поверх `a76fbe7`)
- **Трек A — Операционная гигиена (`main.py`, `mcp_server/app_keys.py`, `tools/*`, `tests/*`):**
  - Чистое завершение `main.py` по `SIGTERM` (`_shutdown_default_executor` + отсечка зависших потоков без 20с `SIGKILL`), регистрация `/evening` и `/week`.
  - Типизированные `web.AppKey` в `mcp_server/{app_keys,app,oauth}.py` (`NotAppKeyWarning: 0`); удалены остатки `test_crud_r8_*.db-*` и `.utcnow()` в `tools/*.py` и старых тестах (`utcnow_warn: 0`).
- **Трек B — UX/CRUD, `Delete-first` и паритет готовки:**
  - `🧹 Разобрать просрочку` в `/pantry` и `/today` (списание, `+3/+7д`, подтверждённая очистка).
  - UI Rename в `day_plan` (`dplan:renmenu`/`dplan:ren`), inline-edit в `/diary` (`diary:edit`), кнопки `💊 Витамины` (`med:list`) и `📊 Итоги недели` (`stats:week`) в `⚙ Ещё`, `🧽 Зона недели` (`home:zones`) в `🧹 Дом`.
  - Удалён legacy `/shoplist` из `handlers/guides.py` -> `handlers/kitchen.py:send_shoplist`; `kitchen:cook_done` использует `_notify_partners_after_cook` и `_build_tail_cleanup_rows`.
- **Трек C — MCP 2.0 Life OS (`mcp_server/tools.py`):**
  - 6 новых инструментов: `hidl_get_day_agent`, `hidl_manage_day_agent`, `hidl_suggest_culture`, `hidl_get_wardrobe`, `hidl_get_life_vault`, `hidl_add_life_vault_item` (`owner_id` изоляция + `health_doc` строго `personal`).
- **Трек D — Живой цикл дня/недели:**
  - Чат-корректировка Агента дня и live-афиша с фолбэком; `/evening` + черновик завтра + предсонный триггер в `_tick_day_agent`; `weekly_review_service.py` + `/week` + `stats:week` + воскресный тик `_tick_weekly_review`.
- **Проверки (локально):** `tests/test_sprint20_completeness.py` (`5/5 OK`), `python -m unittest discover -s tests -p "test_*.py"` -> `298/298 OK` (`195.6s`), `python -m tests.smoke` -> `[SMOKE] OK`, `25` сценариев -> `23 PASS, 2 PARTIAL, 0 FAIL`.
- **Блокеры:** предстоит коммит/пуш на `main`, деплой и проверка `SIGTERM` + БД на `rodnya`, а также живой смоук в Telegram Web.
