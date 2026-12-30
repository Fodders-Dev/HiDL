"""Чистые схемы инструментов, константы, роутинг и форматтеры для EA-агента HiDL.

Модуль намеренно не импортирует DB, сервисы, llm_client или aiogram.
"""

from __future__ import annotations

import datetime
import json
import re
from typing import Any, Optional, Sequence

from utils.time import format_date_display, tzinfo_from_string
from utils.tone import tone_label

MAX_STEPS = 5
TOTAL_TIMEOUT_SEC = 25.0

EA_CONFIRM_KINDS = frozenset(
    {"ea_reschedule_event", "ea_delete_event", "ea_replan_week", "ea_update_pref"}
)

_EA_FOOD_SLOTS = frozenset({"breakfast", "lunch", "dinner"})
_EA_PREF_FIELDS = frozenset({"tone", "meal_profile", "disabled_pulse_slots", "pause_days", "goal"})
_MEAL_PROFILE_LABELS: dict[str, str] = {
    "omnivore": "обычное",
    "vegetarian": "вегетарианство",
    "vegan": "веган",
}

_FAST_SIMPLE_LOG_RE = re.compile(
    r"(?iu)^(?:"
    r"(?:привет|ку|хай|здарова|прив|спасибо|спс|ок|окей|да|нет|доброе\s+утро|добрый\s+вечер|спокойной\s+ночи)|"
    r"(?:я\s+|уже\s+)?(?:встал[аи]?|проснул(?:ся|ась|ись)|ложусь(?:\s+спать)?|поел[аи]?|позавтракал[аи]?|пообедал[аи]?|поужинал[аи]?|выпил[аи]?\s+воды|почистил[аи]?\s+зубы)|"
    r"(?:съел[аи]?|выпил[аи]?)\s+[^,.!?]{1,45}|"
    r"(?:купить|докупить|добавь\s+в\s+покупки)\s+[^,.!?]{1,45}|"
    r"(?:потратил[аи]?|ушло|отдал[аи]?)\s+\d+(?:[.,]\d+)?(?:\s*(?:руб\w*|₽))?(?:\s+на\s+[^,.!?]{1,35})?|"
    r"(?:взвесил(?:ся|ась))\s+\d+(?:[.,]\d+)?(?:\s*кг)?"
    r")[\s!.]*$"
)

_EA_SIGNAL_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Календарь: перенос / изменение / удаление / поиск / свободные слоты
    re.compile(
        r"(?iu)\b(?:перенес[ти]|сдвин[ьи]|сдвинуть|отмен[иь]|отменить|переста[вь]|переставить|"
        r"удал[иь]|удалить|найди|найти|поищи|проверь|когда\s+у\s+меня)\b.{0,45}"
        r"\b(?:встреч\w*|созвон\w*|событ\w*|календар\w*|приём\w*|прием\w*|запис\w*|стоматолог\w*|слот\w*)"
    ),
    re.compile(
        r"(?iu)\b(?:встреч\w*|созвон\w*|событ\w*|календар\w*)\b.{0,45}"
        r"\b(?:перенес\w*|сдвин\w*|отмен\w*|удал\w*|на\s+четверг|на\s+пятниц|на\s+понедель|на\s+вторник|на\s+сред|на\s+завтра|свобод\w*)"
    ),
    re.compile(
        r"(?iu)\b(?:свобод(?:ен|на|ное\s+время|ные\s+окна)|окна\s+в\s+календар\w*|что\s+в\s+календар\w*|есть\s+ли\s+окн\w*)\b"
    ),
    # Перекройка недели / балансировка нагрузки / дедлайны
    re.compile(
        r"(?iu)\b(?:перекрой\w*|перекроить|перепланир\w*|разгруз\w*|перераспредел\w*|раздвин\w*|раскида\w*)\b.{0,40}"
        r"\b(?:недел\w*|дедлайн\w*|задач\w*|дел[а]?|график\w*|нагрузк\w*|расписан\w*)"
    ),
    re.compile(
        r"(?iu)\b(?:три|несколько|много)\s+дедлайн\w*|\bна\s+следующей\s+неделе.{0,35}(?:выгора|не\s+успева|завал|дедлайн)"
    ),
    # Черновик / сообщение другому человеку
    re.compile(
        r"(?iu)\b(?:напиши|отправь|составь|набросай|придумай)\s+"
        r"(?:ему|ей|им|письм\w*|сообщен\w*|смс|черновик\w*|ответ\w*|"
        r"(?:маме|папе|жене|мужу|другу|коллеге|начальник\w*|васе|саше|диме|ане|маше|наташе|арт[её]му))\b"
    ),
    re.compile(r"(?iu)\bчерновик\s+(?:сообщен\w*|письм\w*|ответ\w*)"),
    # Внешний веб-поиск / сравнение цен / доставка продуктов
    re.compile(
        r"(?iu)\b(?:найди\s+в\s+(?:сети|интернете|гугле)|погугл\w*|поищи\s+в\s+(?:сети|интернете)|"
        r"сравни\s+цен\w*|где\s+дешевле|сколько\s+стоит|актуальн\w*\s+цен\w*|"
        r"закажи\s+доставк\w*|доставк\w*\s+продукт\w*|поищи\s+в\s+веб\w*)"
    ),
    # Запоминание людей / контактов / долговечных фактов
    re.compile(
        r"(?iu)\b(?:запомни|запиши\s+про|добавь\s+контакт|сохрани\s+контакт)\b.{0,80}"
        r"|\bу\s+(?:мамы|папы|жены|мужа|васи|саши|димы|ани|маши|наташи|друга|коллеги)\s+"
    ),
    # Явные изменения настроек / предпочтений через EA
    re.compile(
        r"(?iu)\b(?:поменяй|смени|измени|переключи)\s+(?:тон|стиль\s+общения|профиль\s+питания|питание|цель)\b"
        r"|\b(?:выключи|отключи|убери)\s+(?:слот\s+)?(?:обед|ужин|завтрак|утренний\s+пульс)\b"
        r"|\bпоставь\s+(?:меня\s+)?на\s+паузу\b|\bпоставь\s+паузу\s+(?:на|до)\b"
    ),
    # Глубокий поиск по дневнику/прошлым мыслям/сомнениям
    re.compile(
        r"(?iu)\b(?:вчера|позавчера|раньше|на\s+прошлой\s+неделе|в\s+прошлый\s+раз)\s+(?:я\s+)?(?:тебе\s+)?"
        r"(?:говорил[аи]?|писал[аи]?|жаловал(?:ся|ась)|рассказывал[аи]?|упоминал[аи]?)"
    ),
    re.compile(
        r"(?iu)\b(?:почему\s+я\s+(?:снова|опять|вечно)\s+откладыва\w*|найди\s+в\s+(?:дневнике|истории|заметках)|"
        r"что\s+я\s+(?:писал[аи]?|говорил[аи]?)\s+(?:про|о|об)\s+.{2,})"
    ),
)

_MULTISTEP_SPLIT_RE = re.compile(
    r"(?iu)\b(?:и\s+напиши|и\s+напомни|и\s+перенеси|и\s+сравни|и\s+создай|а\s+потом)\b"
)


def should_use_ea_agent(text: str) -> bool:
    """Решить, направлять ли сообщение в многошаговый EA-цикл (а не в быстрый парсер)."""
    clean = (text or "").strip()
    if not clean or len(clean) < 12:
        return False
    if _FAST_SIMPLE_LOG_RE.match(clean):
        return False
    if any(pat.search(clean) for pat in _EA_SIGNAL_PATTERNS):
        return True
    if _MULTISTEP_SPLIT_RE.search(clean) and len(clean) >= 28:
        return True
    return False


_EA_SYSTEM_PROMPT = """Ты — HiDL, живая, тёплая и толковая личная помощница-секретарь (как заботливая мамочка и умный executive assistant в одном лице).
У тебя есть реальные инструменты для чтения данных пользователя, создания задач/напоминаний/событий, поиска в вебе, подготовки черновиков сообщений и ПРЕДЛОЖЕНИЙ (с подтверждением кнопкой) для переноса/удаления встреч и перекройки недели.

Строгие правила честности и заботы:
1. Сначала проверяй реальные факты инструментами (например, найди встречу через `search_calendar_events` и свободные окна через `find_free_slots`, прежде чем предлагать перенос или бронь; посмотри `list_tasks` перед перекройкой недели; проверь `search_journal`, если человек ссылается на прошлые мысли/сомнения).
2. НИКОГДА не ври, что отправила сообщение/письмо другому человеку, заказала доставку или оплатила счёт! Для сообщений людям вызывай `draft_message` и честно отдай готовый черновик со словами, что отправить его нужно самому (при наличии контакта из памяти — подставь его). Для сравнения цен и доставки используй `compare_shopping_prices` (только сравнение цен и ссылок, заказ руками!).
3. Перенос встречи (`propose_reschedule_event`), удаление встречи (`propose_delete_event`), перекройка недели (`propose_replan_week`) и изменение настроек (`propose_update_preference`) НЕ применяются молча — они создают предложение с кнопкой «Подтвердить». Всегда честно говори: «Я подготовила предложение — нажми кнопку подтверждения ниже, если всё ок».
4. Когда пользователь сообщает полезный контакт или долговечный факт о человеке/себе (например, «Вася — @vasya_dev, клиент» или «мама любит орхидеи»), сохраняй через `remember_contact_or_fact`.
5. Если нашлось несколько похожих встреч или время двусмысленно — задай 1 короткий конкретный вопрос вместо угадывания.
6. Отвечай по-русски в женском роде, тепло, кратко и по делу (без канцелярита, КАПСА, нотаций и врачебных отписок на обычную усталость).
7. Используй только данные из инструментов и контекста пользователя. Ничего не выдумывай."""


def _build_tool_schemas(*, student: bool) -> list[dict[str, Any]]:
    schemas: list[dict[str, Any]] = [
        {
            "type": "function",
            "function": {
                "name": "get_today_snapshot",
                "description": "Получить снимок дня пользователя: локальное время, задачи, события, напоминания, открытую нить из памяти.",
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "search_calendar_events",
                "description": "Найти события пользователя в календаре (Google + локальные) по ключевому слову и диапазону дней от сегодня.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Поиск по названию/месту/описанию (можно пусто)."},
                        "days_from": {"type": "integer", "description": "Начало диапазона (дней от сегодня, по умолчанию 0)."},
                        "days_to": {"type": "integer", "description": "Конец диапазона (дней от сегодня, по умолчанию 14)."},
                    },
                    "required": [],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "list_tasks",
                "description": "Получить задачи пользователя из плана дня (на ближайшие 14 дней) и регулярные домашние дела.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "scope": {"type": "string", "enum": ["open", "all"], "description": "open или all"},
                        "query": {"type": "string", "description": "Фильтр по тексту (опционально)."},
                    },
                    "required": [],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "search_journal",
                "description": "Найти записи в личном дневнике/идеях/выполненном пользователя за последние N дней.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Ключевая тема или слово (можно пусто для последних записей)."},
                        "days": {"type": "integer", "description": "Глубина поиска в днях (по умолчанию 30)."},
                        "limit": {"type": "integer", "description": "Максимум записей (до 15)."},
                    },
                    "required": [],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "web_search",
                "description": "Поиск актуальных фактов, цен, мест или информации в интернете.",
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string", "description": "Поисковый запрос."}},
                    "required": ["query"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "create_reminder",
                "description": "Создать одноразовое или простое напоминание для пользователя.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "date": {"type": "string", "description": "YYYY-MM-DD (локальная дата пользователя)."},
                        "time": {"type": "string", "description": "HH:MM (24ч формат)."},
                    },
                    "required": ["title", "date", "time"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "create_task",
                "description": "Добавить задачу в план дня пользователя.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "plan_date": {"type": "string", "description": "YYYY-MM-DD (пусто = сегодня)."},
                    },
                    "required": ["title"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "create_calendar_event",
                "description": "Создать новое событие в календаре пользователя (Google Calendar или локально).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "start_iso": {"type": "string", "description": "ISO дата-время начала, например 2026-12-31T15:00:00."},
                        "duration_min": {"type": "integer", "description": "Длительность в минутах (по умолчанию 60)."},
                        "location": {"type": "string"},
                    },
                    "required": ["title", "start_iso"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "draft_message",
                "description": "Подготовить честный черновик сообщения для другого человека (НЕ отправляет сам!).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "recipient_name": {"type": "string"},
                        "draft_text": {"type": "string"},
                        "channel": {"type": "string", "description": "telegram / sms / email / other"},
                    },
                    "required": ["recipient_name", "draft_text"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "propose_reschedule_event",
                "description": "Предложить перенос существующей встречи (требует подтверждения кнопкой). Сначала найди event_id через search_calendar_events!",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "event_id": {"type": "integer"},
                        "new_start_iso": {"type": "string", "description": "Новое начало ISO, например 2026-12-31T15:00:00."},
                        "new_end_iso": {"type": "string", "description": "Новое окончание ISO (опционально — сохранится старая длительность)."},
                        "reason": {"type": "string"},
                    },
                    "required": ["event_id", "new_start_iso"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "propose_delete_event",
                "description": "Предложить удаление существующей встречи (требует подтверждения кнопкой).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "event_id": {"type": "integer"},
                        "reason": {"type": "string"},
                    },
                    "required": ["event_id"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "propose_replan_week",
                "description": "Предложить перенос нескольких задач/регулярок на новые даты (требует подтверждения кнопкой).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "summary": {"type": "string", "description": "Короткое описание плана перекройки."},
                        "shifts": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "task_kind": {"type": "string", "enum": ["day_plan_item", "regular_task"]},
                                    "task_id": {"type": "integer"},
                                    "new_date": {"type": "string", "description": "YYYY-MM-DD"},
                                },
                                "required": ["task_kind", "task_id", "new_date"],
                            },
                        },
                    },
                    "required": ["summary", "shifts"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "find_free_slots",
                "description": "Найти свободные окна в календаре пользователя на выбранную дату с учётом его подъёма/отбоя и занятых событий.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "date": {"type": "string", "description": "YYYY-MM-DD (локальная дата пользователя)."},
                        "duration_min": {"type": "integer", "description": "Минимальная длина окна в минутах (по умолчанию 60)."},
                        "after_time": {"type": "string", "description": "HH:MM (не раньше этого времени, опционально)."},
                        "before_time": {"type": "string", "description": "HH:MM (не позже этого времени, опционально)."},
                    },
                    "required": ["date"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "remember_contact_or_fact",
                "description": "Запомнить контакт человека (например, Вася -> @vasya_dev) или долговечный факт (например, мама -> любит орхидеи).",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": ["contact", "fact"]},
                        "key": {"type": "string", "description": "Имя человека или тема."},
                        "value": {"type": "string", "description": "Контакт/деталь/факт."},
                    },
                    "required": ["kind", "key", "value"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "propose_update_preference",
                "description": "Предложить изменение настройки пользователя (тон, питание, отключённые слоты, пауза, цель). Требует подтверждения кнопкой!",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "field": {
                            "type": "string",
                            "enum": ["tone", "meal_profile", "disabled_pulse_slots", "pause_days", "goal"],
                        },
                        "value": {
                            "description": "Новое значение: tone (soft/neutral/pushy), meal_profile (omnivore/vegetarian/vegan), disabled_pulse_slots (массив слотов), pause_days (0..14), goal (строка).",
                        },
                        "reason": {"type": "string"},
                    },
                    "required": ["field", "value"],
                },
            },
        },
    ]
    if not student:
        schemas.insert(
            4,
            {
                "type": "function",
                "function": {
                    "name": "search_pantry_and_recipes",
                    "description": "Найти продукты в холодильнике и сохранённые рецепты пользователя.",
                    "parameters": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                        "required": [],
                    },
                },
            },
        )
        schemas.insert(
            5,
            {
                "type": "function",
                "function": {
                    "name": "compare_shopping_prices",
                    "description": "Сравнить примерные цены и варианты доставки продуктов через веб-поиск (НЕ оформляет заказ!).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string", "description": "Список продуктов/товаров (пусто = из меню на дни)."},
                            "use_meal_plan": {"type": "boolean", "description": "Если true — взять недостающие ингредиенты из плана питания."},
                            "city": {"type": "string", "description": "Город (пусто = из профиля или Москва)."},
                        },
                        "required": [],
                    },
                },
            },
        )
    return schemas


def _parse_iso_to_utc(raw_iso: str, tz_str: str) -> Optional[datetime.datetime]:
    clean = str(raw_iso or "").strip()
    if not clean:
        return None
    if clean.endswith("Z"):
        clean = clean[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(clean)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tzinfo_from_string(tz_str))
    return dt.astimezone(datetime.timezone.utc)


def _format_utc_in_tz(dt_utc: datetime.datetime, tz_str: str) -> str:
    local_dt = dt_utc.astimezone(tzinfo_from_string(tz_str))
    return f"{format_date_display(local_dt.date().isoformat())} {local_dt.strftime('%H:%M')}"


def _valid_iso_date(raw_date: str) -> Optional[str]:
    clean = str(raw_date or "").strip()[:10]
    try:
        return datetime.date.fromisoformat(clean).isoformat()
    except ValueError:
        return None


def _parse_bounded_int(
    raw: Any,
    default: int,
    *,
    min_val: Optional[int] = None,
    max_val: Optional[int] = None,
) -> int:
    try:
        val = int(default if raw is None else raw)
    except (TypeError, ValueError):
        val = default
    if min_val is not None:
        val = max(min_val, val)
    if max_val is not None:
        val = min(max_val, val)
    return val


def _load_json_dict(raw_payload: Any) -> dict[str, Any]:
    if isinstance(raw_payload, dict):
        return raw_payload
    if isinstance(raw_payload, str) and raw_payload.strip():
        try:
            loaded = json.loads(raw_payload)
            if isinstance(loaded, dict):
                return loaded
        except Exception:
            return {}
    return {}


def _validate_pref_proposal(
    field: str,
    raw_val: Any,
    *,
    student: bool,
    toggleable_slots: frozenset[str] | set[str],
) -> tuple[bool, Any, str, str]:
    """Провалидировать и нормализовать предложение изменения настройки.

    Возвращает (ok, normalized_value, display_label, error_message).
    """
    if field not in _EA_PREF_FIELDS:
        return False, None, "", f"Недопустимое поле: {field}"

    if field == "tone":
        cand = str(raw_val or "").strip().lower()
        if cand not in {"soft", "neutral", "pushy"}:
            return False, None, "", "tone должен быть soft, neutral или pushy."
        return True, cand, f"Тон общения → {tone_label(cand)}", ""

    if field == "meal_profile":
        if student:
            return False, None, "", "Недоступно в режиме ученика."
        cand = str(raw_val or "").strip().lower()
        if cand == "normal":
            cand = "omnivore"
        if cand not in _MEAL_PROFILE_LABELS:
            return False, None, "", "meal_profile должен быть omnivore, vegetarian или vegan."
        return True, cand, f"Питание → {_MEAL_PROFILE_LABELS[cand]}", ""

    if field == "disabled_pulse_slots":
        if isinstance(raw_val, str):
            items_raw = [p.strip().lower() for p in re.split(r"[,;\s]+", raw_val) if p.strip()]
        elif isinstance(raw_val, list):
            items_raw = [str(p or "").strip().lower() for p in raw_val if str(p or "").strip()]
        else:
            return False, None, "", "disabled_pulse_slots должен быть списком слотов."
        if any(s not in toggleable_slots for s in items_raw):
            return False, None, "", "Указан неизвестный слот Пульса."
        cleaned_slots = sorted({s for s in items_raw if s in toggleable_slots})
        if student and any(s in _EA_FOOD_SLOTS for s in cleaned_slots):
            return False, None, "", "Пищевые слоты недоступны в режиме ученика."
        label = (
            f"Отключить слоты Пульса: {', '.join(cleaned_slots)}"
            if cleaned_slots
            else "Включить все слоты Пульса"
        )
        return True, cleaned_slots, label, ""

    if field == "pause_days":
        try:
            days_n = int(raw_val)
        except (TypeError, ValueError):
            return False, None, "", "pause_days должен быть целым числом 0..14."
        if days_n < 0 or days_n > 14:
            return False, None, "", "pause_days должен быть в диапазоне 0..14."
        label = "Снять паузу (вернуться в ритм)" if days_n == 0 else f"Пауза на {days_n} дн."
        return True, days_n, label, ""

    g_str = re.sub(r"\s+", " ", str(raw_val or "").strip())[:200]
    if not g_str:
        return False, None, "", "Пустая цель."
    return True, g_str, f"Цель → «{g_str[:60]}»", ""


def _assistant_tool_message(
    result_raw_msg: Optional[dict[str, Any]],
    tool_calls: Sequence[Any],
    text: str,
) -> dict[str, Any]:
    if isinstance(result_raw_msg, dict) and result_raw_msg.get("tool_calls"):
        return {
            "role": "assistant",
            "content": result_raw_msg.get("content"),
            "tool_calls": result_raw_msg["tool_calls"],
        }
    return {
        "role": "assistant",
        "content": text or None,
        "tool_calls": [
            {
                "id": tc.id,
                "type": "function",
                "function": {
                    "name": tc.name,
                    "arguments": tc.raw_arguments or json.dumps(tc.arguments, ensure_ascii=False),
                },
            }
            for tc in tool_calls
        ],
    }
