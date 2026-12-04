# Спринт 19 — Закрытие P0/P1/P2 багов по результатам аудита 25 сценариев

**Дата:** 2026-12-05  
**Статус:** Реализация и локальная верификация завершены; готово к деплою на `rodnya`.

## Исправления

1. **P0-1 (Delete-first траты и контроль лимита категории):**
   - Удалён legacy-перехват `looks_like_expense` в `handlers/natural.py`: свободный ввод трат теперь идёт через `inbox_service` с кнопками `✏️ Исправить` и `↩️ Отменить всё`.
   - В `services/inbox_service.py` добавлена проверка месячного лимита категории из `budget_categories` с выводом алёрта о перерасходе прямо в сводке.
2. **P0-2 (Защита от лимита Telegram 4096 символов):**
   - В `utils/sender.py` добавлен HTML-безопасный `clamp_telegram_text`, подключён в `safe_edit` и ответах `handlers/inbox.py`.
   - В `services/inbox_service.py` ограничена длина заголовка элемента в сводке (`<= 240`) и общая длина ответа (`<= 3900`).
3. **P0-3 (Ночной Агент дня, метки времени и пересборка):**
   - `services/day_agent_service.py`: убран откат на прошедшие блоки после конца дня (`(None, None, 0)`).
   - `handlers/day_agent.py`: разделены формулировки `идёт, осталось ~X мин` и `старт через ~X мин`, добавлен честный ночной статус.
   - `services/inbox_service.py` + `services/inbox_parser.py`: распознавание пересборки (`пересобери план на остаток дня`, `^агент...`) и ночная заметка в `00:00–05:00`.
4. **P1-1 (Короткая дата срока годности `DD.MM`):**
   - `handlers/kitchen.py:_parse_expires` переносит `DD.MM` на `year + 1`, если дата уже позади (`< today - 1 day`).
5. **P1-2 (Культурный консьерж):**
   - `services/day_agent_service.py:suggest_cultural_events` исключает все не-`rest` блоки (`workout`, `meal`, `leisure`, `chore`) и учитывает `user_request` (`выходн`, `необыч`), проброшенный из `inbox_service.py` -> `handlers/day_agent.py`.
6. **P1-3 (`/vault` «Гарантия...»):**
   - `services/life_vault_service.py:parse_vault_input_offline` больше не откусывает слово `Гарантия` префиксом.
7. **P1-4 (`meal_check` в чате и поздний кофеин):**
   - Добавлен `get_latest_meal_check` (`db/repos/nutrition_repo.py` + `db/repositories.py`), обработка коротких ответов `ок, съел` / `полпорции` / `не буду` в `handlers/natural.py`, кнопка переименована в `✅ Съел(а)` (`services/inbox_service.py`), добавлено предупреждение про поздний кофеин в `services/fitness_nutrition.py:evaluate_meal_check`.
8. **P1-5 и P2 (Офлайн-комбо, выгорание, дубли этикеток, `sleep_debt`):**
   - `services/inbox_parser.py`: расширен `_SUPPORT_TRIGGER_RE`, добавлено разделение `и ещё идея`, мульти-покупок и неявных записей в календарь (`завтра в HH:MM ...`).
   - `handlers/nutrition.py`: выделен `_save_and_reply_user_label` с отличием обновления существующей этикетки (`🔄 Обновила существующую этикетку!`).
   - `services/context_builder.py`: к `sleep_debt` добавлена единица `проп.`.

## Проверки
- `tests/test_sprint19_audit_fixes.py`: `9/9 OK`.
- `python -m unittest discover -s tests -p "test_*.py"`: `Ran 270 tests in 245.960s OK`.
- `python -m tests.smoke`: `[SMOKE] OK`.
- Повторный прогон `run_25_scenarios.py`: `23 PASS, 2 PARTIAL (06, 14), 0 FAIL` (сценарий `[06]` реально создал все 5 сущностей, `PARTIAL` в скрипте из-за проверки кэша `calendar_events` и запроса уточнения для расплывчатого «вечером»).
