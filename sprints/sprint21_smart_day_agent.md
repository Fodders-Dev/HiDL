# Спринт 21 — Умный продюсер дня v2 и защита от утаскивания задач

## Контекст
Реальный утренний прогон вскрил 6 проблем в Агенте дня и Плане дня:
1. `/evening` при сборке черновика завтра вызывал `sync_overdue_day_plan_items` для `tomorrow_d`, утаскивая сегодняшние `day_plan_items` на завтра и оставляя сегодняшний день с `0` задачами.
2. Свежая вечерняя задача «Проснуться и прибраться дома» не вытесняла старый кэш/хвосты, а на `06:30` (подъём и умывание) вставали `Фокус-блок` и `Поменять полотенца`.
3. Дела с внешними часами работы (почта/магазин) ставились на `06:30`.
4. Ремонты без материалов («Починить ванну») ставились на 50 минут вместо 15-минутного осмотра и списка покупок.
5. Свободные фразы смены планов («планы у меня уже сменились, пиво мы не берем») не удаляли старую задачу из `day_plan_items` и `agent_day_blocks`.

## Изменения
- `services/day_agent_service.py`:
  - Изолирован `sync_overdue_day_plan_items` (`target_date <= today_str`); для будущего превью в `build_evening_review` используется read-only `preview_extra_tasks`.
  - Резерв утренней рутины `MORNING_ROUTINE_MIN = 45` (`block_kind="routine"`) + сдвиг `work_floor`; удалён фейковый `focus_prompt` для взрослого профиля.
  - `_sort_and_dedup_open_tasks`, `_infer_task_plan_offline`, `_plan_tasks_with_llm`, `_allocate_window(..., max_end=...)`, `_needs_schedule_auto_sync`, `invalidate_planned_day_blocks`, `sync_removed_day_plan_item`.
  - Проброс `playbook["context_note"]` в UI `/agent` и плейбуки (`get_or_build_playbook`).
- `db/repos/day_agent_repo.py`, `db/repos/karma_pulse_repo.py`, `db/repositories.py`:
  - `delete_planned_agent_blocks`, `delete_planned_agent_blocks_by_source` (+ паритет реэкспортов).
  - Расширен `find_open_day_plan_item_by_title` (горизонт `[today, tomorrow, -7d]` + частичное совпадение по сильным основам).
- `services/inbox_parser.py`, `services/inbox_service.py`, `handlers/day_plan.py`, `handlers/day_agent.py`:
  - `_extract_task_delete_query` + склейка фразы смены планов; немедленная инвалидация/удаление `planned`-блоков Агента дня при любых правках `day_plan_items`; подсказки пустого дня и старых хвостов (`>5 дн.`) в `/agent`.

## Тесты
- `tests/test_sprint21_smart_day_agent.py` (6 сценариев).
