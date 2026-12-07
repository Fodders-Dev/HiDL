# HIDL_bot — Статус

- **Ветка:** `main` (`545f0fd` Спринт 20 + `3c03647` хотфикс форматирования афиши)
- **Трек A — Операционная гигиена (`main.py`, `mcp_server/app_keys.py`, `tools/*`, `tests/*`):**
  - Чистый `SIGTERM` в `main.py` (`_shutdown_default_executor` + отсечка зависших потоков без 20с `SIGKILL`: рестарт на `rodnya` за `203–1002 мс`), регистрация `/evening` и `/week`.
  - Типизированные `web.AppKey` в `mcp_server/{app_keys,app,oauth}.py` (`NotAppKeyWarning: 0`); удалены остатки `test_crud_r8_*.db-*` и `.utcnow()` в `tools/*.py` и тестах (`utcnow_warn: 0`).
- **Трек B — UX/CRUD, `Delete-first` и паритет готовки:**
  - `🧹 Разобрать просрочку` в `/pantry` и `/today` (списание, `+3/+7д`, подтверждённая очистка).
  - UI Rename в `day_plan` (`dplan:renmenu`/`dplan:ren`), inline-edit в `/diary` (`diary:edit`), кнопки `💊 Витамины` (`med:list`) и `📊 Итоги недели` (`stats:week`) в `⚙ Ещё`, `🧽 Зона недели` (`home:zones`) в `🧹 Дом`.
  - Удалён legacy `/shoplist` из `handlers/guides.py` -> `handlers/kitchen.py:send_shoplist`; `kitchen:cook_done` использует `_notify_partners_after_cook` и `_build_tail_cleanup_rows`.
- **Трек C — MCP 2.0 Life OS (`mcp_server/tools.py`):**
  - 6 новых инструментов: `hidl_get_day_agent`, `hidl_manage_day_agent`, `hidl_suggest_culture`, `hidl_get_wardrobe`, `hidl_get_life_vault`, `hidl_add_life_vault_item` (`owner_id` изоляция + `health_doc` строго `personal`).
- **Трек D — Живой цикл дня/недели:**
  - Чат-корректировка Агента дня и live-афиша с очисткой markdown-цитат/URL, пословной обрезкой (`_clean_culture_text`) и офлайн-фолбэком; `/evening` + черновик завтра + предсонный триггер в `_tick_day_agent`; `weekly_review_service.py` + `/week` + `stats:week` + воскресный тик `_tick_weekly_review`.
- **Проверки и прод (`rodnya`):**
  - До хотфикса `3c03647` локально: `298/298 OK` (`195.6s`), `[SMOKE] OK`; после `3c03647` локально и на `rodnya`: `18/18 OK` (`test_sprint20_completeness`, `test_sprint18_day_agent`, `test_sprint19_audit_fixes`), `[SMOKE] OK`.
  - На `rodnya`: `BACKUP_QUICK_CHECK: ok`, `PROD_DB_QUICK_CHECK: ok`, `hidl.service` и `hidl-mcp.service` -> `active / active`, рестарт без `SIGKILL` (`1002 мс`).
  - Живое QA в Telegram Web на `@HiDL_bot`: `5/5 PASS` (`/pantry` -> `🧹 Разобрать просрочку (8)`, `/evening`, `/week`, `/agent` -> `🌙 Итог дня` + `🗓 На завтра`, живая афиша Москвы без битых URL и обрывов слов; чистый `journalctl`).
- **Блокеры:** нет.
