# HIDL_bot — Статус

- **Ветка:** `main` (после Спринта 16 `91796c1`)
- **Конфигурация рабочего пространства (Antigravity / Gemini):**
  - Удалены устаревшие файлы правил и старый релизный handoff; добавлена актуальная инструкция деплоя на VPS [docs/deploy_rodnya.md](./docs/deploy_rodnya.md).
  - Переписан [AGENTS.md](./AGENTS.md) под Antigravity / Gemini и стек HiDL v2 Life OS (`db/repos/*`, `utc_now()`, `:memory:` тесты, `rodnya`).
  - Добавлены 2 проектных скилла: `.agents/skills/hidl-deploy-rodnya/SKILL.md` и `.agents/skills/hidl-qa-and-testing/SKILL.md`.
  - Обновлены `README.md`, `CONTRIBUTING.md`, `docs/architecture.md`, `docs/dev_notes.md` и добавлен архивный баннер в `docs/audit_current_state.md`.
- **Состояние прода (`rodnya`):** работают `hidl.service` и `hidl-mcp.service` на релизе Спринта 16 (`91796c1`, 24 индекса, 251 тест локально, 19 тестов и `[SMOKE] OK` на проде).
- **Следующие шаги:**
  1. Живой прогон в Telegram: `/wardrobe`, `/vault`, разбор висяка на `/today` и фото бардака.
  2. Поэтапная декомпозиция оставшихся крупных блоков (`db/repositories.py`, `services/kitchen_ai.py`) и снос остаточных legacy-путей (`guides.py`, `stats.py`).
- **Блокеры:** нет.
