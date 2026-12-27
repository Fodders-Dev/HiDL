# Sprint 28 — Живой голос, память, тихий UX и честные настройки

## Контекст и диагноз аудита прода (`rodnya`)
Реальный прод-анализ (`file:/var/lib/hidl/hidl.db?mode=ro`) и аудит тона/UX вскрыли причины падения вовлечённости:
- **Асимметрия наказаний и токсичный тон:** штрафы кармы били в 2.3–5.1× больнее наград (`u1`: `-834` против `+369`, 21/38 дн. на `score=0`; `u7`: `-185` против `+36`, 8/13 дн. на `score=0`); уровни 2–3 Пульса кричали КАПСОМ и игнорировали `wellness_settings.tone`, а `wake` припоминал чужие пропуски.
- **Расщепление персоны и мёртвая память:** 4 конфликтующих голоса (`Строгая мама`, КАПС-надзиратель, SQL-дашборд, канцелярский fallback), 36 жёстких фраз перехватывали `привет`/`спасибо` до LLM, `temperature=0.1`, а в промпты не попадали осмысленные записи `journal_entries`.
- **Ловушки настроек и шум:** `affirm_mode="off"` не выключал `_tick_affirmations` при `affirm_enabled=1` (до 8 аффирмаций в день); `set:tone` вёл в корень настроек; в UI торчали `Пометка модели (гипотеза):` и сырой enum `Тон установлен: {tone}`; `⚙ Ещё` показывал 17 inline-кнопок сразу; `/evening` противоречил пустому дню; `handlers/natural.py:130` содержал захардкоженный женский род.

## Что сделано

### 1. Голос, Пульс и Карма (`services/pulse_service.py`, `services/karma_service.py`, `utils/tone.py`, `handlers/inbox.py`, `handlers/finance.py`, `handlers/natural.py`)
- `_effective_tone(wellness, user)` учитывает `soft` / `neutral` / `pushy` (для `student` и без настроек всегда `soft`) во всех слотах Пульса, тестовом пинге и `check_night_violation`.
- Удалён весь КАПС, шейминг и пассивная агрессия (`ТРЕТИЙ СИГНАЛ`, `ПОСЛЕДНЕЕ ПРЕДУПРЕЖДЕНИЕ`, `НОЧНАЯ ТРЕВОГА`, `ПОПАЛСЯ!`, `Я это запомнила.`); убран bleed чужих пропусков на карточку `wake`.
- `KARMA_MODES`: `Строгая мама` → `Честная опора` (`🤝`), `alarm` → `🫂`; смягчены `domain_debt_callout` и `format_karma_screen`.
- `utils/tone.py`: `TONE_LABELS` (`Бережный` / `Ровный` / `Прямой`), `tone_label()`, ротация коротких ack, убран автоматический хвост `«Ты молодец, что стараешься.»`.
- Убраны утечки промпта (`Пометка модели (гипотеза):` → `Заметка:`, `Заметка модели:` → `Пометка:`), сырой вывод `Тон установлен: {tone}` заменён на читаемый стиль, `handlers/natural.py:130` приведён к гендерно-нейтральной формулировке (`«Если хочешь изменить…»`).

### 2. Память, живой диалог и смена профиля питания (`services/inbox_parser.py`, `services/inbox_service.py`, `services/context_builder.py`, `services/advice_service.py`, `services/weekly_review_service.py`, `handlers/ask_mom.py`)
- Живые приветствия, благодарности и рефлексии идут в LLM при `client.is_configured()` вместо перехвата словарём; убраны филлеры `«Напиши или надиктуй...»`.
- Единый тёплый, любопытный голос в `_INBOX_SYSTEM_PROMPT` (2–4 предложения для `chat`/`support`, 1 точный вопрос по чувствам, без нотаций и дежурных дисклеймеров врача), `temperature` поднята `0.1 → 0.35`, `_DIALOG_MAX_TURNS` увеличена `6 → 12`.
- Добавлен `is_meal_profile_change_signal` + 1-тап кнопка `🍽 Сменить питание на обычное` (`settings:meal_profile:omnivore`, скрыта для `student`).
- `_extract_meaningful_journal_snippets` (строго `user_id == owner_id`, без шума/`QA`/рецептов) передаётся в `context_builder` и `weekly_review_service`; обновлён `refresh_user_portrait_if_needed`; `advice_service` получил ротацию карточек и LLM-ответ с заземлением в карточку; свободный текст `/ask_mom` идёт в LLM с контекстом дня.

### 3. Тихий UX и честные настройки (`scheduler/reminder.py`, `handlers/settings.py`, `handlers/menu.py`, `handlers/help_now.py`, `handlers/start.py`, `handlers/day_agent.py`, `services/day_agent_service.py`, `utils/today.py`)
- `_tick_affirmations` уважает `affirm_mode == "off"` и `is_user_in_pulse_silence`; `affirm_enabled` синхронизирован с `affirm_mode` в `settings:affirm:set:*` и `settings:affirm_toggle`.
- Добавлены `settings:tone_menu` / `settings:tone:soft|neutral|pushy` (прокинут `set:tone`) и `settings:meal_profile:<mode>` (через `ensure_user`).
- `⚙ Ещё` свёрнут до 8 ключевых пунктов с кнопкой `⋯ Остальные разделы` (`more:expand` / `more:collapse`).
- `help:ack` (`✅ Сделал микро‑шаг`) отправляет подтверждение и навигацию; исправлен пустой `/evening` (без противоречия `0/0` и `хвостов нет`); онбординг `start.py` стал гендерно-нейтральным; `day_agent` переведён с «продюсера» на спокойный голос `Мой день`.

## Верификация
- Регрессионные тесты: `tests/test_sprint28_soul_and_calm.py` (8 тестов) + обновлены устаревшие ассерты в `test_sprint10_karma_pulse.py`, `test_sprint11_brain_advice.py`, `test_milestone5_stability_and_settings.py`, `test_refactor_m2_hotpaths.py`.
- Прогон `unittest` (полный сьют), `tests.smoke` и прод-верификация на `rodnya` — см. актуальный `STATUS.md`.
- Данные пользователей прода (`meal_profile`, `tone`, `disabled_pulse_slots_json`, `pause_until`) в этом релизе не изменялись.
