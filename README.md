# HiDL Bot (`HIDL_bot`) — бытовой и жизненный помощник (HiDL v2 Life OS)

<img width="1024" height="1024" alt="HiDL" src="https://github.com/user-attachments/assets/b8785613-2b1d-48cb-a9b9-90ffa4be2bbd" />

Telegram-ассистент на **Python 3.12+ / aiogram v3 / SQLite WAL / APScheduler**, объединяющий голос/текст/фото-инбокс, кухню и КБЖУ, умный гардероб, «Память дома и жизни», Карму и Пульс дня, Google Calendar, общий дом для пары, интеграцию **Fodder's Desk** и удалённый **MCP 2.0 сервер**.

## Как запустить локально

1. Python 3.12+ и SQLite (входят в стандартную поставку).
2. Создай окружение и установи зависимости:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
3. Настрой `.env` из шаблона (секреты не коммитятся):
   ```powershell
   Copy-Item .env.example .env
   # Укажи BOT_TOKEN, LLM/STT-ключи; DATABASE_URL можно оставить sqlite:///hidl.db
   ```
4. Старт:
   ```powershell
   python main.py
   ```
   Таблицы и индексы создаются автоматически через `db.database.init_db`.

Перед пушем:
```powershell
python -m unittest discover -s tests -p "test_*.py"; if ($LASTEXITCODE -eq 0) { python -m tests.smoke }
```

## Деплой на продакшен (VPS `rodnya`)

Продакшен работает на `rodnya` под `systemd` (`hidl.service` + `hidl-mcp.service`) в `/opt/hidl/app` с БД `/var/lib/hidl/hidl.db`. Подробная инструкция и процедура безопасного релиза описаны в [docs/deploy_rodnya.md](./docs/deploy_rodnya.md) и скилле [.agents/skills/hidl-deploy-rodnya/SKILL.md](./.agents/skills/hidl-deploy-rodnya/SKILL.md).

## Основные возможности

- **Голосовой, текстовый и фото Inbox (`/diary`):** разбор смешанных фраз (задачи с датами, напоминания, события календаря, покупки, траты, дневник, идеи) с 1-тап правкой и `↩️ Отменить всё`, STT failover (`OpenAI` / `Qwen` / `Groq` / `custom`) и Vision по фото.
- **Дашборд `/today` и План дня:** рутины, прогресс, режим сна, календарь с оценкой нагрузки, детектор «висяков» >= 5 дней с разбиением на 3 микро-шага, разбор фото бардака/поломки («Анти-паралич»).
- **Еда, холодильник, рецепты и КБЖУ:** `/pantry`, меню на 3 дня, умная адаптация рецепта под холодильник, мультискрин-импорт корзины доставки, учёт КБЖУ и личных этикеток, парсер умных весов Xiaomi.
- **Умный гардероб (`/wardrobe`):** добавление вещей по фото/альбому с хранением `telegram_file_id`, подбор образа дня под погоду и календарь с реальными фото, стирка/архив, Примерочная и список в поездку.
- **Память дома / жизни (`/vault`):** полки Где лежит / Аптечка / Анализы и врачи (строго `personal`) / Близкие и подарки / Гарантии и подписки / Досуг пары, поиск по фото и тексту, алерты за 14/3/0 дней.
- **Сон, Пульс и Карма:** мягкий график будни/выходные, утренний/вечерний чек-ин, заморозка при болезни, амнистия «с чистого листа», тренд веса и тренировок.
- **Наш дом (пара) и Финансы:** общий холодильник/покупки/уборка, опрос ужина, бытовые просьбы с откладыванием, траты, лимиты и счета.
- **Внешние интеграции:** двусторонний Google Calendar (`OAuth 2.0` + `.ics`), **Fodder's Desk** (`/desk`, режим «Ученик»/учитель) и MCP-сервер (`mcp_main.py`).

## Для разработчиков и Antigravity

- Правила и карта рабочего пространства: [AGENTS.md](./AGENTS.md)
- Текущий статус и последние изменения: [STATUS.md](./STATUS.md)
- Продуктовая OOUX-карта, CRUD × Роли и Delete-first: [docs/hidl-object-map.md](./docs/hidl-object-map.md)
- Архитектура модулей и БД: [docs/architecture.md](./docs/architecture.md)
- Актуальные спринты: [sprints/](./sprints/) (последний — `sprints/sprint16_optimization_refactor.md`)
- Заметки и бэклог идей: [IDEAS/](./IDEAS/) и [docs/dev_notes.md](./docs/dev_notes.md)

### Терминальный симулятор HiDL

Для быстрой проверки UX без Telegram есть терминальный симулятор (отдельная БД `hidl_simulator.db`):

```powershell
python -m tools.simulate_ui interactive
```

## Безопасность

- Никогда не коммить `.env`, токены и локальные `*.db*` файлы.
- Используй `.env.example` как шаблон для новых переменных окружения.
