# Sprint 34 — Гигиена ошибок, вынос raw SQL в `db/repos/*`, консолидация утилит и ускорение `test_sprint33`

## Цель
Точечно закрыть реальный техдолг из пост-Sprint-33 аудита без дробления ради строк, без новых таблиц и без изменения пользовательского поведения:
- Убрать bare/silent `except:`, разбить 766-строчный `settings_select`, вычистить мёртвый код (`debug_aiogram.py`, `legacy_pings_enabled` UI).
- Вынести все raw SQL `.execute(` из `services/desk_service.py` (41), `mcp_server/oauth.py` (10) и `services/analytics_service.py` (4) в `db/repos/*`.
- Схлопнуть дубли `_naive_utc`, `_hhmm_to_min`/`_min_to_hhmm`, `repo._ru_stem`, `_load_payload`/`_load_json_dict` и дублированный retry-цикл в `llm_client.py`.
- Забатчить 90 последовательных холодных `subprocess.run` в `tests/test_sprint33_monolith_decomposition.py`.

## Что сделано

### 1. Чистые исключения, `settings_select` и удаление мусора
- **Удалён:** `debug_aiogram.py` (`19L`, 0 ссылок в репо; на проде удалён явно `rm -f`).
- **`handlers/settings.py` (`1 424 → 1 360`):** bare `except:` `5 → 0`, broad `except Exception:` `8 → 0`, сырой `.edit_text()` `1 → 0`, inline `import json` `8 → 0`; `settings_select` разбит на 5 приватных хелперов (`_handle_settings_modules`, `_handle_settings_household`, `_handle_settings_profile_and_gender`, `_handle_settings_notifications`, `_handle_settings_affirm`) + `_parse_json_list`; убраны мёртвые редиректы (`settings:profile_menu`, `settings:affirm_cat_menu`, `settings:ignore`).
- **`handlers/custom_reminders.py`:** broad `except Exception:` `17 → 0`.
- **`utils/today.py`:** broad `except Exception:` `11 → 2` (оба логируются через `log_debug`).
- **`handlers/pulse.py`:** удалён мёртвый переключатель `legacy_pings_enabled` (`pulse:toggle:legacy`).
- **`services/inbox_meal_stt.py`:** все 5 немых `except Exception: pass` заменены на `log_debug`.

### 2. Вынос raw SQL в `db/repos/*` (100% паритет в `db/repositories.py`)
- **`db/repos/desk_repo.py` (NEW, 32 функции)** ← все 41 `.execute(` из `services/desk_service.py`.
- **`db/repos/mcp_auth_repo.py` (+8, всего 15)** ← все 10 `.execute(` из `mcp_server/oauth.py`.
- **`db/repos/analytics_repo.py` (NEW, 4 функции)** ← все 4 `.execute(` из `services/analytics_service.py`.
- `.execute(` в `desk_service.py`, `oauth.py`, `analytics_service.py`: **`0 / 0 / 0`**.

### 3. Консолидация утилит и `llm_client.py`
- **`utils/time.py`:** канонические `naive_utc`, `hhmm_to_min`, `min_to_hhmm` (подключены в `calendar_ics`, `calendar_alerts`, `context_builder`, `inbox_dialog`, `karma_service`, `pulse_slots`, `scheduler/helpers`).
- **`utils/texts.py`:** канонические `ru_stem` (+ `_RU_ENDINGS`) и `safe_json_dict`; `db/repos/common.py` реэкспортирует `_ru_stem`; сервисы (`calendar_events`, `inbox_persist_life`, `inbox_queries_food`, `inbox_formatting`, `ea_agent_schemas`) переведены на публичные функции.
- **`llm_client.py` (`1 105 → 983`, `-122`):** общий `_post_chat_completion_with_retry` для `_attempt_completion` и `_attempt_tool_completion`, убран дублированный блок опций провайдера и немые `except Exception: pass`.
- **Заметка на будущее (не менялось по правилу zero-behavior-change):** `services/inbox_pantry_helpers.py:88-90` (`_text_mentions_vocab`) был усечён ещё в Sprint 33.

### 4. Ускорение `tests/test_sprint33_monolith_decomposition.py`
- 90 последовательных холодных `subprocess.run` объединены в 11 сгруппированных изолированных подпроцессов (3 `aiogram`-free + 8 доменных групп циклических импортов). Локально: **`~10.8 с`**.

## Верификация
- Аудиты: 0 `utcnow(`, 0 bare `except:`, 0 `repo._ru_stem`, 0 `.execute(` в `desk`/`oauth`/`analytics`, 0 пропусков паритета `db/repositories.py`, `aiogram`-free импорт (`pulse_copy`, `pulse_slots`, `pulse_service`, `mcp_server.oauth`).
- Локально: **`Ran 410 tests in 159.737s -> OK`**; `tests.smoke` → **`[SMOKE] OK`**.
- На `rodnya` — см. [STATUS.md](../STATUS.md).
