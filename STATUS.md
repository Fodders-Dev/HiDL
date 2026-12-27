# HiDL Status

- **Релиз / Спринт:** Sprint 28 (`Живой голос, память, тихий UX и честные настройки`), выкачен на `rodnya` (`5093154`).
- **Аудит прода (`rodnya`, read-only):** `19/61` таблиц пусты (`9` по 1 строке); `u1` (`21/38` дн. на `score=0`, `-834` vs `+369`) и `u7` (`8/13` дн. на `score=0`, `-185` vs `+36`) уходили в паузу из-за КАПС-эскалаций, штрафов и отсутствия живой памяти; `affirm_mode="off"` не гасил `_tick_affirmations`. Данные пользователей прода в Sprint 28 не менялись.

## Что сделано в Sprint 28
1. **Нетоксичный Пульс, Карма и чистый тон (`services/{pulse_service,karma_service}.py`, `utils/tone.py`, `handlers/{inbox,finance,natural}.py`):**
   - `_effective_tone` учитывает `soft` / `neutral` / `pushy` (всегда `soft` для `student`) во всех слотах, тестовом пинге и `check_night_violation`.
   - Убраны КАПС, шейминг, bleed чужих пропусков на `wake`, `Строгая мама` → `Честная опора`, утечки `Пометка модели` / `Тон установлен: {tone}` и женский род в `handlers/natural.py:130`.
2. **Память, живой диалог и профиль питания (`services/{inbox_parser,inbox_service,context_builder,advice_service,weekly_review_service}.py`, `handlers/ask_mom.py`):**
   - Приветствия и рефлексии идут в LLM (`temperature=0.35`, `_DIALOG_MAX_TURNS=12`) с единым тёплым голосом и 1 точным вопросом вместо перехвата словарём.
   - Owner-only `recent_journal_snippets` питают `context_builder`, портрет и `weekly_review_service`; `advice_service` ротирует карточки и отвечает через LLM; `/ask_mom` отвечает через LLM с контекстом дня.
   - Добавлен `is_meal_profile_change_signal` + 1-тап `🍽 Сменить питание на обычное` (`settings:meal_profile:omnivore`).
3. **Тихий UX и честные настройки (`scheduler/reminder.py`, `handlers/{settings,menu,help_now,start,day_agent}.py`, `services/day_agent_service.py`, `utils/today.py`):**
   - `_tick_affirmations` уважает `affirm_mode == "off"` и `is_user_in_pulse_silence`; `affirm_enabled` синхронизирован с `affirm_mode`.
   - Добавлены `settings:tone_menu` / `settings:tone:*` (привязан `set:tone`) и `settings:meal_profile:*`; `⚙ Ещё` свёрнут до 8 кнопок (`more:expand` / `more:collapse`); `help:ack` отвечает подтверждением; исправлен пустой `/evening`.

## Проверки
- Локально (`5093154`): полный сьют `python -m unittest discover -s tests -p "test_*.py"` → **Ran 382 tests in 154.896s -> OK**; `python -m tests.smoke` → **`[SMOKE] OK`**.
- На `rodnya` (`5093154`, Python 3.12): бэкап `/var/lib/hidl/backups/hidl_pre_sprint28.db` (`BACKUP_QUICK_CHECK: ok`); `RESTART_MS: 21366` (старый процесс Sprint 27 поймал `SIGKILL` после `stop-sigterm` timeout 20s); 7 целевых сьютов → **Ran 55 tests in 48.417s -> OK**; `tests.smoke` → **`[SMOKE] OK`**; `PROD_DB_QUICK_CHECK: ok`; `USER1_MEAL_PROFILE: ('vegan',)`; `SERVICES_FINAL: active / active` (`Run polling for bot @HiDL_bot`, 0 tracebacks).
