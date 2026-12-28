"""Гибридный разбор свободных текстовых и расшифрованных голосовых сообщений.

LLM отвечает только за понимание и извлечение структурных кандидатов.
Временные вычисления, защита от ложных обязательств и fallback без сети
выполняются детерминированным кодом Python.
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from llm_client import LLMClient, client as default_llm_client
from utils.time import format_date_display, parse_hhmm, tzinfo_from_string

VALID_KINDS = {
    "task",
    "reminder",
    "calendar_event",
    "shopping",
    "shopping_remove",
    "expense",
    "diary",
    "idea",
    "done",
    "pantry_add",
    "pantry_remove",
    "pantry_expiry",
    "pulse_log",
    "pulse_slot_toggle",
    "profile_update",
    "rollover_tasks",
    "shift_bedtime",
    "shift_wake",
    "task_delete",
    "reminder_delete",
    "meal_log",
    "weight_log",
    "workout_log",
    "recipe_add",
}
VALID_INTENTS = {"capture", "query", "chat", "support"}
VALID_QUERY_TYPES = {
    "none",
    "today",
    "calendar",
    "shopping",
    "food",
    "diary",
    "karma",
    "pantry",
    "advice",
    "meal_check",
    "kbju",
    "wardrobe",
    "vault",
    "agent",
    "culture",
}

WEEKDAY_STEMS = {
    "понедель": 0,
    "вторник": 1,
    "сред": 2,
    "четвер": 3,
    "пятниц": 4,
    "суббот": 5,
    "воскрес": 6,
}

SHORT_WEEKDAYS = {
    "пн": 0,
    "вт": 1,
    "ср": 2,
    "чт": 3,
    "пт": 4,
    "сб": 5,
    "вс": 6,
}

_WEEKDAY_STEM_PATTERNS: tuple[tuple[int, re.Pattern[str]], ...] = tuple(
    (wd, re.compile(rf"\b{stem}\w*\b")) for stem, wd in WEEKDAY_STEMS.items()
)

_SHORT_WEEKDAY_PATTERNS: tuple[tuple[int, re.Pattern[str]], ...] = tuple(
    (wd, re.compile(rf"\b(?:в|во|на)\s+{short_wd}\b")) for short_wd, wd in SHORT_WEEKDAYS.items()
)

_IDEA_GUARDRAIL_RE = re.compile(
    r"(?iu)(?:\bкогда-?нибудь\b|\bхочу\s+когда-?нибудь\b|\bмечтаю\b|"
    r"\bпридумал[аи]?\s+иде\w*|\bиде[яюией]\b|\bзадумк\w*|\bбыло\s+бы\s+круто\b|"
    r"\bможно\s+было\s+бы\b|\bхотелось\s+бы\s+как-?нибудь\b)"
)

_LONG_HORIZON_IDEA_RE = re.compile(
    r"(?iu)(?:\bдо\s+конца\s+(?:этого\s+)?года\b|\bв\s+этом\s+году\b|"
    r"\bв\s+ближайшие\s+месяц\w*\b|\bв\s+этом\s+месяце\b|\bкак-?нибудь\b|\bна\s+будущее\b)"
)

_IMMEDIATE_TASK_TIME_RE = re.compile(
    r"(?iu)(?:\bсегодня\b|\bзавтра\b|\bпослезавтра\b|\bутром\b|\bвечером\b|"
    r"\bчерез\s+\d+\s*(?:мин|час)\w*|\b\d{1,2}:\d{2}\b)"
)

_DIARY_FEELING_RE = re.compile(
    r"(?iu)(?:\bустал[аи]?\b|\bвыжат[аы]?\b|\bвыгорел[аи]?\b|\bтревож\w*|\bтревог\w*|"
    r"\bне\s+могу\s+заснуть\b|\bбессонниц\w*|\bплохо\s+спал[аи]?\b|\bтяжело\b|"
    r"\bнет\s+сил\b|\bмало\s+сил\b|\bгрустн\w*|\bраздраж\w*|\bпережива\w*|"
    r"\bголова\s+болит\b|\bболит\b|\bнастроени\w*|\bчувствую\b)"
)

_EXPLICIT_OBLIGATION_RE = re.compile(
    r"(?iu)(?:\bнапомн\w*|\bнадо\b|\bнужно\b|\bне\s+забыть\b|\bзапланируй\b|\bдобавь\s+задач\w*)"
)

_STATUS_UPDATE_TASK_GUARD_RE = re.compile(
    r"(?iu)(?:^сейчас\s+(?:на\s+\S+\s+)?(?:еду|поеду|победу|иду|пойду|выхожу|работаю|сижу|занимаюсь)\b|"
    r"\bсейчас\b.*\b(?:еду|поеду|победу|иду|пойду|выхожу)\b|"
    r"\bработаю\b.*\b(?:за\s+компом|параллельно|сейчас)\b|"
    r"\bуже\s+(?:еду|иду|работаю|сижу)\b)"
)

_REMINDER_TRIGGER_RE = re.compile(
    r"(?iu)(?:\bнапомн\w*|\bне\s+дать\s+забыть\b|\bпоставь\s+напоминан\w*|\bнапоминалк\w*)"
)

_SHOPPING_REMOVE_RE = re.compile(
    r"(?iu)(?:\b(?:убер[иь]|удал[иь]|убрать|удалить|вычеркн[иь]|вычеркнуть)\b.*\b(?:из\s+(?:списка\s+)?покупок|покупк\w*)\b|"
    r"\bнаш(?:ёл|елся|лась|лось|лись)\b.*\b(?:убер[иь]|удал[иь]|не\s+надо|не\s+нужно|из\s+(?:списка\s+)?покупок)\b|"
    r"\bне\s+(?:надо|нужно)\s+(?:покупать|брать)\b)"
)

_EXPENSE_TRIGGER_RE = re.compile(
    r"(?iu)(?:\b(?:потратил[аи]?|ушло|вышло|отдал[аи]?|заплатил[аи]?)\s+\d+|"
    r"\bкупил[аи]?\s+.+?\s+за\s+\d+|"
    r"\b\d+(?:[.,]\d+)?\s*(?:руб\w*|₽)\b)"
)

_SHOPPING_TRIGGER_RE = re.compile(
    r"(?iu)(?:\bзакончил(?:ся|ась|ись|ось)\b|\bкончил(?:ся|ась|ись|ось)\b|"
    r"\bнадо\s+купить\b|\bнужно\s+купить\b|\bдокупить\b|\bв\s+список\s+покупок\b|"
    r"\bдобавь\s+в\s+покупки\b|\bкупить\b)"
)

_TASK_TRIGGER_RE = re.compile(
    r"(?iu)(?:\bнадо\b|\bнужно\b|\bнеобходимо\b|\bне\s+забыть\b|\bпредстоит\b|"
    r"\bзаняться\b|\b(?:запиши|добавь|поставь)\s+в\s+план\w*\b|\bв\s+планах\b|\bсделать\b)"
)

_TASK_ACTION_START_RE = re.compile(
    r"(?iu)^(?:позвонить|написать|сделать|забрать|оплатить|убрать|помыть|записаться|отправить|сходить|проверить)\b"
)

_SUPPORT_TRIGGER_RE = re.compile(
    r"(?iu)(?:\bтревож\w*|\bтревог\w*|\bпаник\w*|\bне\s+могу\s+заснуть\b|\bбессонниц\w*|"
    r"\bплохо\s+сп(?:ал[аи]?|лю)\b|\bнет\s+сил\b|\bмало\s+сил\b|\bсил\s+ноль\b|\bвыжат[аы]?\b|"
    r"\bвыгор\w*|\bтяжело\b|\bгрустн\w*|\bпережива\w*|\bбоюсь\b|\bстрашно\b|\bодиноко\b|"
    r"\bзаебал\w*|\bдостал[оаи]?\b|\bне\s+могу\s+(?:начать|заставить\w*)\b)"
)

_SICK_SIGNAL_RE = re.compile(
    r"(?iu)(?:\bзаболел[аи]?\b|\bприболел[аи]?\b|\bпростыл[аи]?\b|\bболею\b|"
    r"\bтемператур\w*|\bподхватил[аи]?\s+вирус\b|\bломит\s+тело\b|\bозноб\b|"
    r"\bплохо\s+себя\s+чувствую\b|\bголова\s+раскалыва\w*\b|\bраскалыва\w*\s+голова\b|"
    r"\bмигрен\w*\b|\b(?:совсем\s+)?нет\s+сил\s+(?:сегодня\s+)?(?:ничего|что[- ]либо)\b|\bвыгорел[аи]?\b)"
)
_SICK_NEGATED_RE = re.compile(
    r"(?iu)\bне\s+(?:заболел[аи]?|приболел[аи]?|болею|простыл[аи]?)\b"
)


def is_sick_signal(text: str) -> bool:
    """Проверить, сообщает ли пользователь о болезни (без отрицания «не заболел»)."""
    clean = (text or "").strip()
    if not clean or _SICK_NEGATED_RE.search(clean):
        return False
    return bool(_SICK_SIGNAL_RE.search(clean))


_DISRUPTED_ROUTINE_RE = re.compile(
    r"(?iu)(?:\bна\s+самол[её]т\w*|\bсамол[её]т\w*\s+сегодня|\bперел[её]т\w*|\bлечу\b|\bвылета[юем]\b|"
    r"\bаэропорт\w*|\bночн(?:ой|ого|ым)\s+рейс\w*|\bв\s+дорог[еу]\b|\bв\s+поезд[еу]\b|"
    r"\bкомандировк\w*|\bджетлаг\w*|\bрежим\s+сбит\b|\bсби(?:лся|л|ла)\s+режим\b|"
    r"\bне\s+спал[аи]?\s+всю\s+ночь\b|\bвсю\s+ночь\s+не\s+спал[аи]?\b)"
)
_DISRUPTED_ROUTINE_NEGATED_RE = re.compile(
    r"(?iu)\b(?:не\s+лечу|не\s+в\s+дороге|режим\s+не\s+сбит)\b"
)


def is_disrupted_routine_signal(text: str) -> bool:
    """Проверить, сообщает ли пользователь о дороге/перелёте/сбитом режиме."""
    clean = (text or "").strip()
    if not clean or _DISRUPTED_ROUTINE_NEGATED_RE.search(clean):
        return False
    if clean.endswith("?"):
        return False
    return bool(_DISRUPTED_ROUTINE_RE.search(clean))


_MEAL_PROFILE_CHANGE_RE = re.compile(
    r"(?iu)(?:\bне\s+веган\w*\b|\bбольше\s+не\s+веган\w*\b|"
    r"\b(?:забил[аи]?|бросил[аи]?|плюнул[аи]?|завязал[аи]?)\s+(?:на|с)\s+веганств\w*\b|"
    r"\bпере(?:хожу|шёл|шел|шла|шли)\s+на\s+обычн\w*\s+(?:питан\w*|рацион\w*|ед[уы])\b|"
    r"\bна\s+обычн(?:ом|ый)\s+(?:питан\w*|рацион\w*)\b|"
    r"\b(?:снова|опять|теперь)\s+(?:ем|кушаю)\s+(?:мяс\w*|вс[её])\b|"
    r"^(?:я\s+)?(?:ем|кушаю)\s+мяс\w*\b)"
)
_MEAL_PROFILE_CHANGE_NEGATED_RE = re.compile(
    r"(?iu)(?:\bне\s+(?:ем|кушаю)\s+(?:мяс\w*|вс[её])\b|"
    r"\bне\s+пере(?:хожу|шёл|шел|шла)\s+на\s+обычн\w*\b|"
    r"\b(?:вс[её]\s+ещ[её]|остаюсь)\s+веган\w*\b)"
)


def is_meal_profile_change_signal(text: str) -> bool:
    """Проверить, сообщает ли пользователь о переходе на обычное питание (без вопросов/отрицаний)."""
    clean = (text or "").strip()
    if not clean or clean.endswith("?"):
        return False
    if _MEAL_PROFILE_CHANGE_NEGATED_RE.search(clean):
        return False
    return bool(_MEAL_PROFILE_CHANGE_RE.search(clean))


_EXPLICIT_RECIPE_START_RE = re.compile(r"^(?:запиши|сохрани|добавь)\s+(?:этот\s+)?рецепт\b")
_RECIPE_INGREDIENTS_LINE_RE = re.compile(r"(?im)^\s*(?:ингредиент\w*|понадобится|состав|продукты)\b")
_RECIPE_STEPS_LINE_RE = re.compile(
    r"(?im)^\s*(?:приготовлен\w*|шаг[иа]?|инструкц\w*|способ(?:\s+приготовления)?)\b"
)


def is_explicit_recipe_capture(text: str) -> bool:
    """Проверить, просит ли пользователь сохранить структурированный рецепт."""
    clean = (text or "").strip()
    if not clean:
        return False
    low = clean.casefold()
    if _EXPLICIT_RECIPE_START_RE.match(low) and len(clean) >= 60:
        return True
    if len(clean) >= 150 and not clean.rstrip().endswith("?"):
        has_ing = bool(_RECIPE_INGREDIENTS_LINE_RE.search(clean))
        has_steps = bool(_RECIPE_STEPS_LINE_RE.search(clean))
        if has_ing and has_steps:
            return True
    return False

_DONE_TRIGGER_RE = re.compile(
    r"(?iu)(?:\bуже\s+(?:сделал|купил|оплатил|помыл|убрал|приготовил|позвонил|отправил)[аи]?\b|"
    r"^(?:сделал|выполнил|закрыл|доделал|помыл|убрал|оплатил|приготовил|вынес|позвонил|"
    r"отправил|сходил|проверил|купил|поел|поспал|встал)[аи]?\b)"
)

_VAGUE_WHEN_RE = re.compile(
    r"(?iu)(?:\bпотом\b|\bпозже\b|\bкак-?нибудь\b|\bкогда-?нибудь\b|\bскоро\b|"
    r"\bна\s+днях\b|\bна\s+следующей\s+неделе\b|\bна\s+этой\s+неделе\b|\bна\s+неделе\b|"
    r"\bв\s+следующ\w+\s+(?:понедель|вторник|сред|четвер|пятниц|суббот|воскрес)\w*\b)"
)

_RU_MONTHS = {
    "январ": 1,
    "феврал": 2,
    "март": 3,
    "апрел": 4,
    "ма": 5,
    "июн": 6,
    "июл": 7,
    "август": 8,
    "сентябр": 9,
    "октябр": 10,
    "ноябр": 11,
    "декабр": 12,
}

_RU_MONTH_DATE_RE = re.compile(
    r"\b(\d{1,2})\s+(январ[яь]|феврал[яь]|март[а]?|апрел[яь]|ма[йя]|июн[яь]|июл[яь]|"
    r"август[а]?|сентябр[яь]|октябр[яь]|ноябр[яь]|декабр[яь])(?:\s+(\d{4}))?\b",
    re.IGNORECASE,
)

_RELATIVE_DATE_MARKER_RE = re.compile(
    r"(?iu)(?:\bсегодня\b|\bзавтра\b|\bпослезавтра\b|\bчерез\s+\d+\s*(?:дн|день|дня|дней|суток)\b|"
    r"\bпонедель|\bвторник|\bсред|\bчетвер|\bпятниц|\bсуббот|\bвоскрес|"
    r"\b\d{1,2}\s+(?:январ[яь]|феврал[яь]|март[а]?|апрел[яь]|ма[йя]|июн[яь]|июл[яь]|"
    r"август[а]?|сентябр[яь]|октябр[яь]|ноябр[яь]|декабр[яь])\b|"
    r"\b\d{1,2}\.\d{1,2}(?:\.\d{4})?\b|\b\d{4}-\d{2}-\d{2}\b)"
)

_SECONDARY_SPLIT_RE = re.compile(
    r",\s*(?=(?:а\s+ещё|и\s+ещё|ещё|дома|надо|нужно|напомн\w*|сегодня|вчера|кстати|"
    r"купить|докупить|закончил\w*|кончил\w*|придумал\w*|потратил\w*|"
    r"(?:завтрак|обед|ужин)(?:\s+(?:теперь|обычно|будет|у\s+меня|переношу|сдвигаю))?\s*(?:[:—–-]\s*)?(?:(?:в|на|к)\s*)?\d|"
    r"в\s+обед\s+не\s+ем|вечером\s+не\s+ем|не\s+(?:завтракаю|обедаю|ужинаю)|"
    r"работа(?:ю)?\s+(?:в\s+офис|офис|из\s+дома)|из\s+дома\s+работаю|дома\s+работаю|"
    r"сидяч(?:ая|ий|ее)\s+(?:работа|образ\s+жизни)|(?:на\s+)?удаленк\w*|(?:на\s+)?удалёнк\w*|"
    r"много\s+(?:хожу|гуляю)|регулярно\s+тренируюсь)\b)",
    re.IGNORECASE,
)

_AND_ACTION_SPLIT_RE = re.compile(
    r"\s+и\s+(?=(?:позвонить|написать|сделать|забрать|оплатить|купить|убрать|помыть|"
    r"напомн\w*|записаться|отправить|потратил\w*|(?:ещё\s+)?иде[яю]\b|а\s+ещё\b|кстати\b))",
    re.IGNORECASE,
)

_INBOX_SYSTEM_PROMPT = """Ты — HiDL, тёплая, живая и любопытная личная спутница (как заботливая мамочка без нотаций, чувства вины и шаблонных терапевтических лозунгов).
Определи намерение (intent), при необходимости тип запроса (query_type) и живой человеческий ответ (reply), а также разложи факты/дела в items.

Голос HiDL (соблюдай всегда):
- Общайся по-русски в женском роде, просто, тепло и с искренним интересом к человеку.
- Для intent="chat" и "support" пиши естественно: 2–4 коротких живых предложения. Когда человек делится чувствами, размышлениями, событием или усталостью, можно задать 1 конкретный, тёплый вопрос, чтобы лучше его понять (не анкетный и не «чем ещё помочь?»).
- Никогда не обесценивай маленькую победу (kind="done"): порадуйся за неё и НЕ добавляй «но остальные дела ещё открыты».
- Никогда не лепи «повод обсудить это с врачом» на обычную усталость, плохую ночь или выматывающий день — упоминай врача только при реальных красных флагах (высокая температура, боль в груди, обмороки, резкое ухудшение, затяжная острая боль).
- Никогда не читай нотации про диету или веганство, если человек съел что-то сытное/комфортное или просто устал.
- Никакого канцелярита, КАПСА и стыда. Не превращай приветствия в команду диктофону («напиши или надиктуй, что записать»).

Допустимые intent:
- "capture": пользователь фиксирует дела, напоминания, покупки, траты, мысли, идеи или выполненное.
- "query": пользователь спрашивает о своих данных ("что на сегодня", "что купить", "что приготовить", "что я писал про ...").
- "chat": приветствие, благодарность, короткое подтверждение ("привет", "спасибо", "ок").
- "support": эмоциональная тяжесть, тревога, бессонница, выгорание без явной задачи/напоминания.

Допустимые query_type (для intent="query", иначе "none"):
- "today": планы, дела, напоминания на сегодня.
- "calendar": события в календаре / расписание / встречи на сегодня и ближайшие дни.
- "shopping": список покупок / что купить.
- "food": ТОЛЬКО вопрос что приготовить / поесть / идеи на приём пищи ("что приготовить", "что у нас на ужин", "что бы поесть"). Если пользователь спрашивает по конкретному блюду/ингредиенту ("какая фасоль — консервированная или замачивать?", "сколько варить?"), используй "advice", а НЕ "food"!
- "diary": поиск в записях дневника/входящих (в query_term укажи ключевую тему, например "папа").
- "karma": уровень кармы, долги по сферам, статус режима.
- "pantry": что сейчас есть в холодильнике/кладовке дома.
- "advice": запрос совета или объяснения по текущей ситуации, питанию, кулинарии/рецепту, дефициту/профициту калорий, набору/сбросу веса, весам, белку и тренировкам ("что мне сейчас делать", "дай совет", "2210 ккал это надо есть или нельзя больше?", "если переем, буду толстеть?", "почему вес стоит?", "а че за фасоль — консервированная или замачивать надо?", "сколько варить гречку?").
- "meal_check": пользователь только ДУМАЕТ / ПЛАНИРУЕТ / СПРАШИВАЕТ, стоит ли съесть или выпить конкретное блюдо/напиток ("думаю съесть мороженое", "хочу заказать шаурму, норм?", "можно мне сейчас латте с круассаном?"). В "query_term" верни чистое название блюда/напитка (НЕ создавай meal_log!).
- "kbju": ТОЛЬКО короткий запрос показать сводку/остаток калорий и БЖУ за сегодня ("сколько калорий осталось", "что мне добрать по белку", "мой кбжу", "покажи кбжу"). Если человек спрашивает ЗАЧЕМ/ПОЧЕМУ/МОЖНО ЛИ больше/буду ли толстеть — это "advice", а НЕ "kbju"!
- "wardrobe": что надеть, подобрать образ/лук из гардероба ("что надеть сегодня", "собери образ на встречу", "покажи мой гардероб").
- "vault": поиск в Памяти дома/жизни ("где лежит загранпаспорт", "что в аптечке", "что есть от головы", "что подарить папе", "куда сходить вдвоём", "мои анализы", "гарантия на ноут").
- "agent": личный продюсер/агент дня ("что мне сейчас делать", "чем сейчас заняться", "составь расписание на день", "агент дня", "какой у меня сейчас блок").
- "culture": культурные мероприятия, досуг, выставки, кино, театр, концерты ("какие культурные мероприятия", "куда сходить вечером", "куда сходить на выходных", "что интересного в городе").

Допустимые типы элементов (kind):
- "task": конкретное дело/задача на сегодня, завтра или ближайшие дни с явным намерением сделать (но НЕ просто рассказ о текущем статусе вроде «сейчас еду на занятия», «работаю за компом» — такие статус-апдейты пиши в "diary"!).
- "reminder": поручение напомнить к дате/времени ("напомни выпить таблетку").
- "calendar_event": встреча/событие для записи в Google Calendar ("запиши в календарь завтра в 15:00 стоматолог на час", "поставь встречу..."). Передай "date_hint", "time_hint", "duration_minutes" (по умолчанию 60) и "location".
- "shopping": что нужно купить или что закончилось дома.
- "shopping_remove": убрать товар из списка покупок ("гречка нашлась, убери из покупок" -> title="Гречка").
- "pantry_add": купленный или имеющийся дома продукт в холодильник ("купил тофу" -> title="Тофу"). Не используй для будущих покупок ("надо купить") или трат с суммой. Если пользователь назвал и штуки/банки/пачки, и вес или объём («4 штуки хурмы, 1 кг 150 г», «2 банки соуса по 260 г», «2 пачки по 500 г») — ВСЕГДА указывай суммарный вес/объём в г/кг/мл/л (1150 г, 520 г, 1 кг), а не штуки/банки.
- "pantry_remove": явная просьба убрать/вычеркнуть/выкинуть продукт из холодильника ("убери молоко из холодильника" -> title="Молоко"). Для съеденных блюд используй meal_log!
- "pantry_expiry": обновление срока годности продукта в холодильнике ("лаваш сделан 23.11, трое суток", "молоко годен до 15.12"). В title укажи название продукта, в date_hint — дату производства или окончания срока.
- "pulse_slot_toggle": постоянное отключение слота питания в Пульсе ("не обедаю", "в обед не ем", "не завтракаю", "не ужинаю"). В category укажи "breakfast"|"lunch"|"dinner".
- "profile_update": обновление настроек времени еды или активности пользователя (НЕ сохраняй в "diary"!):
  - для времени приёма пищи ("ужин в 20-00", "завтрак в 09:00", "обед в 13:30") -> category="meal_time:dinner"|"meal_time:breakfast"|"meal_time:lunch", time_hint="HH:MM".
  - для образа жизни/активности ("работа офис, сидячая", "сидячий образ жизни", "много хожу") -> category="activity_level:sedentary"|"activity_level:light"|"activity_level:moderate"|"activity_level:active".
- "recipe_add": пользователь просит сохранить/записать рецепт блюда ("запиши рецепт: ...", текст с ингредиентами и шагами приготовления). НЕ сохраняй рецепты в "diary"!
- "meal_log": пользователь сообщает, что КОНКРЕТНО съел, выпил или поел на приём пищи ("поел суп", "съел овсянку с бананом", "выпил капучино на овсяном в Surf Coffee", "на обед был борщ", "пообедал борщом", "позавтракал сырниками"). В title укажи полное описание еды с граммами/местом.
- "weight_log": замеры веса или умных весов ("взвесился 84.8, жир 22.1, мышцы 61").
- "workout_log": выполненная тренировка/активность ("сделал 15 минут с гантелями", "пробежал 20 мин", "позанимался на турнике").
- "pulse_log": только голая отметка Пульса БЕЗ конкретного блюда/названия еды (category: "wake"|"breakfast"|"lunch"|"dinner"|"water"|"teeth"|"bedtime", например "я поел", "уже позавтракал", "уже пообедал", "выпил воды", "почистил зубы", "ложусь спать"). Поле title ВСЕГДА пиши по-русски ("Подъём", "Завтрак", "Обед", "Ужин", "Стакан воды", "Чистка зубов", "Отбой"). Если пользователь объединил два события Пульса ("проснулся и позавтракал", "встал и выпил воды") — верни ДВА отдельных элемента pulse_log (category="wake" и category="breakfast"/"water"). НИКОГДА не возвращай pulse_log за еду вместе с meal_log за ту же еду, и не ставь category="wake" для завтрака/еды. Если сказано "съел овсянку и выпил воды" -> верни ОДНОВРЕМЕННО meal_log ("овсянка") и pulse_log (category="water").
- "rollover_tasks": перенести незавершённые дела/хвосты дня на завтра ("перенеси хвосты на завтра").
- "shift_bedtime": перенести время отбоя сегодня на час HH:MM (time_hint="HH:MM", например "ложусь в 00:30").
- "shift_wake": изменить время подъёма/будильника ("завтра подъёмы будут в 6:30", "подъём в 7:00", time_hint="HH:MM") или отметить день без будильника ("завтра без будильника").
- "task_delete": удалить/убрать конкретную задачу из плана дня ("удали задачу ...", "убери задачу ...", или когда пользователь говорит что планы сменились и дело больше не актуально: "планы сменились, пиво не берём", "отмени посылку", "убери из плана ..." — в title укажи ключевые слова отменяемого дела).
- "reminder_delete": удалить/отменить существующее напоминание ("удали напоминание про ...", "отмени напоминание ...").
- "expense": денежная трата ("потратил 450 на кофе" -> amount=450, category="кофе", title="Кофе").
- "diary": мысли, переживания, усталость, самочувствие, события дня без поручения.
- "idea": задумки, мечты и долгосрочные дела без срока на сегодня ("хочу когда-нибудь...", "до конца года починить ванну", "в этом месяце...", "как-нибудь разобрать балкон").
- "done": то, что пользователь уже сделал или просит отметить/закрыть выполненную задачу ("закрой задачу ...", "отметь задачу ...", "я уже купил билеты").

Строгие правила:
1. Приветствия / "спасибо" / "как дела" / "скучно" / "ок" -> intent="chat", items=[], query_type="none", живой тёплый reply (2–4 предложения по-русски в женском роде; если в снимке дня есть раздел «Открытые нити:» или «Открытая нить для бережного вопроса:», можно естественно и бережно вспомнить ОДНУ такую нить и задать 1 живой конкретный вопрос — без навязчивости, без чувства «досье» и без нотаций).
2. Вопросы о плане на сегодня / списке покупок / что приготовить / карме / холодильнике / совете / заметках / КБЖУ / примерке еды ("думаю съесть...") -> intent="query", соответствующий query_type (и query_term), items=[] (НЕ создавай пустую запись в дневнике или meal_log!).
3. Тревога / бессонница / усталость без явной задачи или напоминания -> intent="support", живой тёплый и конкретный reply (2–4 предложения с учётом «Снимка дня» и без врачебных отписок на обычную усталость; можно задать 1 бережный уточняющий вопрос) И один элемент kind="diary". Если сообщение смешанное (intent="capture"), но человек явно устал — добавь 1 короткое тёплое предложение поддержки в "reply". Если есть маленькая победа (kind="done") — поддержи её без упоминания незакрытых хвостов!
4. Если передан «Снимок дня пользователя» (время, карма, отбой, задачи, холодильник, диета, цель, недавние записи дневника, открытые нити), опирайся на реальные факты и не выдумывай отсутствующие события.
5. Чистые мечты, задумки и долгосрочные дела без ближнего срока ("до конца года", "в этом месяце", "когда-нибудь", "как-нибудь") -> только kind="idea", НИКОГДА "task" или "reminder".
6. Сохраняй "source_quote" дословным фрагментом исходного текста. В "model_note" пиши только пометку-гипотезу, не выдумывай факты.
7. Для "shopping", "shopping_remove", "pantry_add", "pantry_remove", "task_delete", "reminder_delete" в "title" пиши чистое название объекта.
8. Для "task", "reminder", "calendar_event", "shift_bedtime" и "shift_wake" передай "date_hint" ("сегодня", "завтра", "послезавтра", "19.11.2026") и "time_hint" ("12:00", "00:30", "в 8", "утром") без вычисления дат.
9. Если дан "Недавний контекст диалога", используй его для коротких продолжений вроде "а ещё?", "другое", "без картошки", "побыстрее". Если в предыдущем ответе обсуждалась еда/рецепты, а пользователь просит "а ещё?" или уточняет пожелание — возвращай intent="query", query_type="food", query_term="more" (или текст фильтра, например "без картошки"), НЕ "diary"!
10. Отвечай строго валидным JSON объектом формата:
{
  "intent": "capture|query|chat|support",
  "reply": "живой тёплый ответ (для chat/support 2–4 предложения, уместен 1 конкретный вопрос к пользователю)",
  "query_type": "none|today|calendar|shopping|food|diary|karma|pantry|advice|meal_check|kbju|wardrobe|vault|agent|culture",
  "query_term": "",
  "items": [
    {
      "kind": "task|reminder|calendar_event|shopping|shopping_remove|pantry_add|pantry_remove|pantry_expiry|pulse_slot_toggle|profile_update|recipe_add|meal_log|weight_log|workout_log|pulse_log|rollover_tasks|shift_bedtime|shift_wake|task_delete|reminder_delete|expense|diary|idea|done",
      "title": "...",
      "source_quote": "...",
      "model_note": "",
      "date_hint": "",
      "time_hint": "",
      "duration_minutes": 60,
      "location": "",
      "quantity": 1,
      "unit": "шт",
      "amount": 0,
      "category": "",
      "tags": []
    }
  ]
}"""


@dataclass
class ResolvedSchedule:
    resolved_date: Optional[str]
    resolved_time: Optional[str]
    is_ambiguous: bool
    ambiguity_reason: Optional[str] = None
    candidate_times: list[str] = field(default_factory=list)
    question: Optional[str] = None


@dataclass
class ParsedInboxItem:
    kind: str
    title: str
    source_quote: str
    model_note: str = ""
    tags: list[str] = field(default_factory=list)
    quantity: float = 1.0
    unit: str = "шт"
    schedule: Optional[ResolvedSchedule] = None
    amount: float = 0.0
    category: str = ""
    duration_minutes: int = 60
    location: str = ""


@dataclass
class InboxParseResult:
    items: list[ParsedInboxItem]
    used_llm: bool
    llm_provider: str = ""
    llm_model: str = ""
    llm_raw_json: str = ""
    llm_error: Optional[str] = None
    intent: str = "capture"
    reply_text: str = ""
    query_type: str = "none"
    query_term: str = ""


def compute_one_time_last_sent(
    target_date: Optional[str], today_date: str, freq: int = 9999
) -> Optional[str]:
    """Сместить last_sent назад на freq-delta дней для будущего одноразового напоминания."""
    if not target_date or target_date <= today_date:
        return None
    try:
        due = datetime.date.fromisoformat(target_date)
    except ValueError:
        return None
    return (due - datetime.timedelta(days=freq)).isoformat()


def _to_local_now(now_utc: datetime.datetime, tz_str: str) -> datetime.datetime:
    if now_utc.tzinfo is None:
        utc_dt = now_utc.replace(tzinfo=datetime.timezone.utc)
    else:
        utc_dt = now_utc.astimezone(datetime.timezone.utc)
    return utc_dt.astimezone(tzinfo_from_string(tz_str))


_REL_HALF_HOUR_RE = re.compile(r"\bчерез\s+полчас\w*\b")
_REL_MINUTES_RE = re.compile(r"через\s+(\d+)\s*(мин\w*|м)\b")
_REL_HOURS_RE = re.compile(r"через\s+(\d+)\s*(час\w*|ч)\b")
_REL_ONE_HOUR_RE = re.compile(r"\bчерез\s+час\b")

_DATE_IN_DAYS_RE = re.compile(r"через\s+(\d+)\s*(?:день|дня|дней|дн|суток)\b")
_DATE_ISO_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DATE_DMY_RE = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b")
_DATE_DM_RE = re.compile(r"(?<![вк]\s)\b(\d{1,2})\.(\d{1,2})\b(?!\.\d)")

_TIME_COLON_RE = re.compile(r"\b(\d{1,2}):(\d{2})\b")
_TIME_PREP_DOT_RE = re.compile(r"\b(?:в|на|к)\s*(\d{1,2})\.(\d{2})\b")
_TIME_HOURS_MIN_RE = re.compile(r"\b(\d{1,2})\s*(?:час\w*|ч)\s+(\d{1,2})(?:\s*мин\w*)?\b")
_TIME_QUALIFIER_RE = re.compile(r"(?:\b(?:в|на|к)\s*)?(\d{1,2})\s*(?:час\w*\s*)?(утра|дня|вечера|ночи)\b")
_TIME_BARE_PREP_RE = re.compile(
    r"(?<!через\s)\b(?:в|на|к)\s*(\d{1,2})(?:\s*час\w*)?(?!\s*(?:[:.]\d|\d|мин|дн|раз|шт|₽|руб))"
)
_TIME_STANDALONE_HOUR_RE = re.compile(r"^\s*(\d{1,2})\s*$")
_PART_MORNING_RE = re.compile(r"\bутр(?:ом|а)\b")
_PART_DAY_RE = re.compile(r"\bдн(?:ём|ем)\b")
_PART_EVENING_RE = re.compile(r"\bвечер(?:ом|а)\b")
_PART_NIGHT_RE = re.compile(r"\bночь(?:ю)?\b")
_EXPLICIT_CAL_DATE_RE = re.compile(r"\b\d{1,2}\.\d{1,2}(?:\.\d{4})?\b|\b\d{4}-\d{2}-\d{2}\b")


def _extract_relative_delta(src: str) -> Optional[datetime.timedelta]:
    txt = src.lower()
    if _REL_HALF_HOUR_RE.search(txt):
        return datetime.timedelta(minutes=30)
    m = _REL_MINUTES_RE.search(txt)
    if m:
        return datetime.timedelta(minutes=int(m.group(1)))
    m = _REL_HOURS_RE.search(txt)
    if m:
        return datetime.timedelta(hours=int(m.group(1)))
    if _REL_ONE_HOUR_RE.search(txt):
        return datetime.timedelta(hours=1)
    return None


def _extract_date_from_text(src: str, local_today: datetime.date) -> Optional[datetime.date]:
    txt = src.lower()
    if "послезавтра" in txt:
        return local_today + datetime.timedelta(days=2)
    if "завтра" in txt:
        return local_today + datetime.timedelta(days=1)
    if "сегодня" in txt:
        return local_today

    m_days = _DATE_IN_DAYS_RE.search(txt)
    if m_days:
        return local_today + datetime.timedelta(days=int(m_days.group(1)))

    m_iso = _DATE_ISO_RE.search(txt)
    if m_iso:
        try:
            return datetime.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except ValueError:
            pass

    m_dmy = _DATE_DMY_RE.search(txt)
    if m_dmy:
        try:
            return datetime.date(int(m_dmy.group(3)), int(m_dmy.group(2)), int(m_dmy.group(1)))
        except ValueError:
            pass

    m_ru_date = _RU_MONTH_DATE_RE.search(txt)
    if m_ru_date:
        dd = int(m_ru_date.group(1))
        m_word = m_ru_date.group(2).lower().replace("ё", "е")
        yy = int(m_ru_date.group(3)) if m_ru_date.group(3) else None
        mm = next((val for stem, val in _RU_MONTHS.items() if m_word.startswith(stem)), None)
        if mm and 1 <= dd <= 31:
            if yy is not None:
                try:
                    return datetime.date(yy, mm, dd)
                except ValueError:
                    pass
            else:
                try:
                    cand = datetime.date(local_today.year, mm, dd)
                except ValueError:
                    cand = None
                if cand is not None:
                    if cand < local_today:
                        try:
                            cand = datetime.date(local_today.year + 1, mm, dd)
                        except ValueError:
                            cand = None
                    if cand is not None:
                        return cand

    # DD.MM without year (ignore HH.MM preceded by "в"/"на")
    for m_dm in _DATE_DM_RE.finditer(txt):
        dd, mm = int(m_dm.group(1)), int(m_dm.group(2))
        if 1 <= mm <= 12 and 1 <= dd <= 31:
            try:
                cand = datetime.date(local_today.year, mm, dd)
            except ValueError:
                continue
            if cand < local_today:
                try:
                    cand = datetime.date(local_today.year + 1, mm, dd)
                except ValueError:
                    continue
            return cand

    for wd, stem_re in _WEEKDAY_STEM_PATTERNS:
        if stem_re.search(txt):
            delta = (wd - local_today.weekday()) % 7
            if delta == 0:
                delta = 7
            return local_today + datetime.timedelta(days=delta)

    for wd, short_re in _SHORT_WEEKDAY_PATTERNS:
        if short_re.search(txt):
            delta = (wd - local_today.weekday()) % 7
            if delta == 0:
                delta = 7
            return local_today + datetime.timedelta(days=delta)

    return None


def _extract_time_from_text(
    src: str,
) -> tuple[Optional[str], list[str], Optional[str]]:
    """Return (resolved_hhmm, ambiguous_candidates, part_of_day)."""
    txt = src.lower()

    # 1. Explicit HH:MM or "в/на/к HH.MM"
    m_hhmm = _TIME_COLON_RE.search(txt)
    if not m_hhmm:
        m_hhmm = _TIME_PREP_DOT_RE.search(txt)
    if m_hhmm:
        hh, mm = int(m_hhmm.group(1)), int(m_hhmm.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return f"{hh:02d}:{mm:02d}", [], None

    # 2. "12 часов 30" / "8 ч 15"
    m_hm = _TIME_HOURS_MIN_RE.search(txt)
    if m_hm:
        hh, mm = int(m_hm.group(1)), int(m_hm.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return f"{hh:02d}:{mm:02d}", [], None

    # 3. "в 8 утра / в 8 вечера / в 3 дня / в 2 ночи"
    m_qual = _TIME_QUALIFIER_RE.search(txt)
    if m_qual:
        hh = int(m_qual.group(1))
        qual = m_qual.group(2)
        if 0 <= hh <= 23:
            if qual == "дня" and 1 <= hh <= 5:
                hh += 12
            elif qual == "вечера" and 1 <= hh <= 11:
                hh += 12
            elif qual == "ночи" and hh == 12:
                hh = 0
            return f"{hh:02d}:00", [], None

    if "полдень" in txt:
        return "12:00", [], None
    if "полночь" in txt:
        return "00:00", [], None

    # 4. Bare "в 8" / "на 10" / "к 15" (excluding "в 2 раза" or "через 8")
    m_bare = _TIME_BARE_PREP_RE.search(txt)
    if m_bare:
        hh = int(m_bare.group(1))
        if hh == 0 or 12 <= hh <= 23:
            return f"{hh:02d}:00", [], None
        if 1 <= hh <= 11:
            return None, [f"{hh:02d}:00", f"{hh + 12:02d}:00"], None

    # 5. Standalone hour e.g. when user answers "14:00" or "8" in clarification
    m_only = _TIME_STANDALONE_HOUR_RE.match(txt)
    if m_only:
        hh = int(m_only.group(1))
        if hh == 0 or 12 <= hh <= 23:
            return f"{hh:02d}:00", [], None
        if 1 <= hh <= 11:
            return None, [f"{hh:02d}:00", f"{hh + 12:02d}:00"], None

    # 6. Part of day without explicit hour
    if _PART_MORNING_RE.search(txt):
        return None, [], "morning"
    if _PART_DAY_RE.search(txt):
        return None, [], "day"
    if _PART_EVENING_RE.search(txt):
        return None, [], "evening"
    if _PART_NIGHT_RE.search(txt):
        return None, [], "night"

    return None, [], None


def resolve_temporal_expression(
    date_hint: Optional[str],
    time_hint: Optional[str],
    raw_fragment: str,
    now_utc: datetime.datetime,
    tz_str: str,
) -> ResolvedSchedule:
    """Вычислить дату и время напоминания строго по часовому поясу пользователя."""
    local_now = _to_local_now(now_utc, tz_str)
    local_today = local_now.date()

    raw_lower = (raw_fragment or "").lower()
    combined_for_rel = " ".join(x for x in (raw_fragment or "", date_hint or "", time_hint or "") if x)

    # 1. Relative offset ("через 2 часа", "через 30 минут")
    rel_delta = _extract_relative_delta(combined_for_rel)
    if rel_delta is not None:
        target_dt = local_now + rel_delta
        return ResolvedSchedule(
            resolved_date=target_dt.date().isoformat(),
            resolved_time=target_dt.strftime("%H:%M"),
            is_ambiguous=False,
        )

    # 2. Vague wording check on raw fragment
    has_vague = bool(_VAGUE_WHEN_RE.search(raw_lower))
    has_explicit_cal = bool(
        _EXPLICIT_CAL_DATE_RE.search(raw_lower)
        or _RU_MONTH_DATE_RE.search(raw_lower)
    )
    if has_vague and not has_explicit_cal:
        # Preserve time if user wrote "потом в 18:00" -> still vague date
        return ResolvedSchedule(
            resolved_date=None,
            resolved_time=None,
            is_ambiguous=True,
            ambiguity_reason="vague_when",
            candidate_times=[],
            question="Не уверена в дате и времени. Напиши точнее, например: завтра в 12:00.",
        )

    # 3. Date resolution: prefer raw_fragment if it contains any date expression
    date_obj: Optional[datetime.date] = None
    if _RELATIVE_DATE_MARKER_RE.search(raw_lower):
        date_obj = _extract_date_from_text(raw_lower, local_today)
    if date_obj is None and date_hint:
        date_obj = _extract_date_from_text(date_hint, local_today)
    if date_obj is None and raw_lower:
        date_obj = _extract_date_from_text(raw_lower, local_today)

    # 4. Time resolution: check raw_fragment first, then time_hint
    hhmm, ampm_candidates, part_of_day = _extract_time_from_text(raw_lower)
    if hhmm is None and not ampm_candidates and time_hint:
        hhmm, ampm_candidates, hint_part = _extract_time_from_text(time_hint)
        part_of_day = part_of_day or hint_part

    if ampm_candidates:
        resolved_date_str = date_obj.isoformat() if date_obj else None
        date_note = f" на {format_date_display(resolved_date_str)}" if resolved_date_str else ""
        return ResolvedSchedule(
            resolved_date=resolved_date_str,
            resolved_time=None,
            is_ambiguous=True,
            ambiguity_reason="ambiguous_ampm",
            candidate_times=ampm_candidates,
            question=f"Уточни время{date_note}: {ampm_candidates[0]} или {ampm_candidates[1]}?",
        )

    if date_obj is not None and hhmm is None:
        presets = {
            "morning": ["09:00", "11:00"],
            "day": ["13:00", "15:00"],
            "evening": ["19:00", "21:00"],
            "night": ["22:00", "23:00"],
        }.get(part_of_day or "", ["10:00", "14:00", "19:00"])
        date_iso = date_obj.isoformat()
        return ResolvedSchedule(
            resolved_date=date_iso,
            resolved_time=None,
            is_ambiguous=True,
            ambiguity_reason="missing_time",
            candidate_times=presets,
            question=f"Во сколько напомнить {format_date_display(date_iso)}?",
        )

    if date_obj is None and hhmm is not None:
        parsed_t = datetime.datetime.strptime(hhmm, "%H:%M").time()
        target_d = local_today if parsed_t > local_now.time() else local_today + datetime.timedelta(days=1)
        return ResolvedSchedule(
            resolved_date=target_d.isoformat(),
            resolved_time=hhmm,
            is_ambiguous=False,
        )

    if date_obj is None and hhmm is None:
        return ResolvedSchedule(
            resolved_date=None,
            resolved_time=None,
            is_ambiguous=True,
            ambiguity_reason="vague_when",
            candidate_times=[],
            question="На какую дату и время поставить напоминание?",
        )

    return ResolvedSchedule(
        resolved_date=date_obj.isoformat(),
        resolved_time=hhmm,
        is_ambiguous=False,
    )


_MULTISPACE_RE = re.compile(r"\s+")
_CONSONANT_YU_RE = re.compile(r"[бвгджзклмнпрстфхцчшщ]ю$")
_BUY_VERB_RE = re.compile(r"(?iu)\b(?:купить|докупить|покупать)\b")
_SHOPPING_TITLE_STRIP_RES = (
    re.compile(r"(?iu)^(?:у\s+нас\s+)?(?:дома\s+)?(?:совсем\s+)?(?:уже\s+)?(?:закончил(?:ся|ась|ись|ось)|кончил(?:ся|ась|ись|ось))\s+"),
    re.compile(r"(?iu)^(?:дома\s+)?(?:надо|нужно|пора)\s+(?:бы\s+)?(?:купить|докупить)\s+"),
    re.compile(r"(?iu)^(?:добавь\s+в\s+(?:список\s+)?покупки?\s+)"),
    re.compile(r"(?iu)^(?:купить|докупить)\s+"),
    re.compile(r"(?iu)\b(?:дома|в\s+холодильнике)\b"),
)
_SHOPPING_QTY_STRIP_RE = re.compile(
    r"(?iu)\b(?:\d+(?:[.,]\d+)?\s*(?:пач\w*|уп\w*|банк\w*|шт\w*|кг|г|гр|л|мл)\.?|"
    r"половин\w*\s+упаковк\w*|полпачки|пачк[ауи]|банк[ауи])\b"
)
_HALF_PACK_RE = re.compile(r"полпачк|половин\w*\s+упаковк|пол\s+пачк")
_HALF_JAR_RE = re.compile(r"полбанк")
_SHOPPING_QTY_UNIT_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(пач\w*|уп\w*|банк\w*|шт\w*|кг|мл|л|гр|г)\b")
_WORD_PACK_RE = re.compile(r"\bпачк[ауи]\b")
_WORD_JAR_RE = re.compile(r"\bбанк[ауи]\b")
_WORD_UP_RE = re.compile(r"\bупаковк[ауи]\b")
_TASK_TITLE_STRIP_RES = (
    re.compile(r"(?iu)^(?:а\s+)?(?:ещё\s+)?(?:сегодня\s+)?(?:надо|нужно|необходимо|не\s+забыть|добавь\s+в\s+план)\s+"),
    re.compile(r"(?iu)^(?:надо|нужно)\s+"),
)


def _capitalize_first(text: str) -> str:
    clean = _MULTISPACE_RE.sub(" ", (text or "").strip(" ,.;:-"))
    if not clean:
        return ""
    return clean[0].upper() + clean[1:]


_SHOPPING_UNINFLECTED_U = {"тофу", "рагу", "азу", "тирамису", "кешью", "меню", "барбекю", "фондю"}


def _nominative_shopping_phrase(phrase: str) -> str:
    words = phrase.split()
    out: list[str] = []
    for w in words:
        lw = w.lower()
        if lw in _SHOPPING_UNINFLECTED_U or len(lw) < 4:
            out.append(w)
        elif lw.endswith("ую"):
            out.append(w[:-2] + "ая")
        elif lw.endswith("юю"):
            out.append(w[:-2] + "яя")
        elif lw.endswith("у"):
            out.append(w[:-1] + "а")
        elif _CONSONANT_YU_RE.search(lw):
            out.append(w[:-1] + "я")
        else:
            out.append(w)
    return " ".join(out)


def _clean_shopping_title(raw: str) -> str:
    txt = (raw or "").strip()
    had_buy_verb = bool(_BUY_VERB_RE.search(txt))
    for pat in _SHOPPING_TITLE_STRIP_RES:
        txt = pat.sub(" ", txt)
    # Strip quantity words at start or end like "2 пачки", "полпачки", "1 банка"
    txt = _SHOPPING_QTY_STRIP_RE.sub(" ", txt)
    cleaned = _capitalize_first(txt)
    if cleaned and had_buy_verb:
        cleaned = _capitalize_first(_nominative_shopping_phrase(cleaned))
    return cleaned or _capitalize_first(raw)


def _extract_shopping_qty_unit(raw: str) -> tuple[float, str]:
    txt = (raw or "").lower()
    if _HALF_PACK_RE.search(txt):
        return 0.5, "уп"
    if _HALF_JAR_RE.search(txt):
        return 0.5, "банк"
    m = _SHOPPING_QTY_UNIT_RE.search(txt)
    if m:
        qty = float(m.group(1).replace(",", "."))
        u_raw = m.group(2)
        if u_raw.startswith("пач"):
            unit = "пач"
        elif u_raw.startswith("уп"):
            unit = "уп"
        elif u_raw.startswith("банк"):
            unit = "банк"
        elif u_raw in {"г", "гр"}:
            unit = "г"
        elif u_raw in {"кг", "л", "мл"}:
            unit = u_raw
        else:
            unit = "шт"
        return qty, unit
    if _WORD_PACK_RE.search(txt):
        return 1.0, "пач"
    if _WORD_JAR_RE.search(txt):
        return 1.0, "банк"
    if _WORD_UP_RE.search(txt):
        return 1.0, "уп"
    return 1.0, "шт"


def _clean_task_title(raw: str) -> str:
    txt = (raw or "").strip()
    for pat in _TASK_TITLE_STRIP_RES:
        txt = pat.sub("", txt).strip()
    return _capitalize_first(txt) or _capitalize_first(raw)


_ROLLOVER_RE = re.compile(
    r"(?iu)(?:\bперенес[ит]\w*\b|\bперекинь\b|\bскинь\b|\bотложи\b|\bсдвин[иь]\b).*"
    r"\b(?:хвост\w*|дела|задач\w*|несделан\w*|незаверш\w*|остатк\w*)\b.*\bна\s+завтра\b"
)

_SHIFT_BEDTIME_RE = re.compile(
    r"(?iu)(?:\b(?:сегодня\s+)?(?:ложусь|пойду\s+спать|уйду\s+спать|отбой)\s+(?:в|на|к)\s*(\d{1,2}\s*[:.]\s*\d{2})|"
    r"\b(?:подвин[иь]|сдвин[иь]|перенес[ит]\w*)\s+отбой\s+(?:на|в|к)\s*(\d{1,2}\s*[:.]\s*\d{2}))"
)

_SHIFT_WAKE_RE = re.compile(
    r"(?iu)(?:\b(?:завтра|сегодня|обычно)?\s*(?:подъ[её]м\w*|будильник\w*|встаю|вставать|проснуться)\s*(?:буд(?:ет|ут))?\s*(?:в|на|к)\s*(\d{1,2}\s*[:.]\s*\d{2})|"
    r"\b(?:перенес[ит]\w*|постав[иь]|сдвин[иь]|поменяй|измени)\s+(?:подъ[её]м\w*|будильник\w*)\s+(?:на|в|к)\s*(\d{1,2}\s*[:.]\s*\d{2})|"
    r"\b(?:завтра|сегодня)\s+без\s+будильник\w*\b|\bсплю\s+без\s+будильник\w*\b)"
)

_TASK_DELETE_RE = re.compile(
    r"(?iu)\b(?:удал[иь]|удалить|убер[иь]|убрать|вычеркн[иь]|отмен[иь])\s+"
    r"(?:(?:из\s+плана\s+)?(?:задач[уи]|дело|пункт)(?:\s+(?:про|о|об))?\s+|из\s+плана\s+)(.+)"
)

_PLAN_CHANGE_HEAD_RE = re.compile(
    r"(?iu)(?:планы(?:\s+\S+){0,4}\s+(?:поменял\w*|сменил\w*|изменил\w*)|передумал[аи]?|отбой\s+по)\b"
)

_PLAN_CHANGE_CANCEL_RE = re.compile(
    r"(?iu)(?:планы(?:\s+\S+){0,4}\s+(?:поменял\w*|сменил\w*|изменил\w*)|передумал[аи]?|отбой\s+по)\s*[,:—-]?\s*(.+)"
)

_CANCEL_FILLER_RE = re.compile(
    r"(?iu)\b(?:мы|я|уже|тогда|пожалуй|кстати|теперь|больше|в\s+плане|из\s+плана|про|насч[её]т|задач[уи]|дело)\b|"
    r"\b(?:не\s+бер[её]м|не\s+покупаем|не\s+нужно|не\s+надо|не\s+актуальн\w*|отменя(?:ем|ю)|отмен[иь]|убер[иь]|удал[иь])\b"
)


def _extract_task_delete_query(clause: str) -> Optional[str]:
    text = str(clause or "").strip()
    m_td = _TASK_DELETE_RE.search(text)
    if m_td:
        cleaned = _CANCEL_FILLER_RE.sub(" ", m_td.group(1).strip(" ,.?!\"'«»"))
        cleaned = _MULTISPACE_RE.sub(" ", cleaned).strip(" ,.?!\"'«»-")
        return cleaned or m_td.group(1).strip(" ,.?!\"'«»")
    m_pc = _PLAN_CHANGE_CANCEL_RE.search(text)
    if m_pc:
        tail = m_pc.group(1).strip(" ,.?!\"'«»")
        cleaned = _CANCEL_FILLER_RE.sub(" ", tail)
        cleaned = _MULTISPACE_RE.sub(" ", cleaned).strip(" ,.?!\"'«»-")
        return cleaned or None
    return None

_REMINDER_DELETE_RE = re.compile(
    r"(?iu)\b(?:удал[иь]|удалить|убер[иь]|убрать|отмен[иь]|выключ[иь])\s+напоминан\w*(?:\s+(?:про|о|об))?\s+(.+)"
)

_PANTRY_REMOVE_RE = re.compile(
    r"(?iu)(?:^(?:я\s+|мы\s+|уже\s+)?(?:съел[аи]?|доел[аи]?)\s+([а-яёa-z-]+)$|"
    r"(?:убер[иь]|удал[иь]|убрать|удалить|вычеркн[иь]|выкинул[аи]?)\s+(.+?)\s+из\s+(?:холодильник\w*|кладовк\w*))"
)

_WEIGHT_LOG_RE = re.compile(
    r"(?iu)(?:^(?:я\s+|сегодня\s+|утром\s+)?(?:взвесил(?:ся|ась|ись)?|мой\s+вес|вес(?:\s+(?:сейчас|сегодня|стал))?)\s*[:=-]?\s*\d{2,3}(?:[.,]\d+)?\b|"
    r"\b\d{2,3}(?:[.,]\d+)?\s*кг\b.*\bжир\b|\bжир\s+\d+(?:[.,]\d+)?\s*%)"
)

_WORKOUT_LOG_RE = re.compile(
    r"(?iu)(?:^(?:я\s+|уже\s+|сегодня\s+)?(?:сделал[аи]?|пробежал[аи]?|отжал(?:ся|ась|ись)|подтянул(?:ся|ась|ись)|"
    r"позанимал(?:ся|ась|ись)|потренировал(?:ся|ась|ись)|поприседал[аи]?|прош(?:ёл|ла)|проехал[аи]?)\b.*"
    r"(?:\b\d+\s*(?:мин\w*|м|ч|час\w*|км|раз)\b.*\b(?:гантел\w*|турник\w*|резинк\w*|коврик\w*|дорожк\w*|вело\w*|эллипс\w*|тренировк\w*|присед\w*|отжиман\w*|подтягиван\w*|бег|планк\w*)\b|"
    r"\b(?:гантел\w*|турник\w*|резинк\w*|коврик\w*|дорожк\w*|вело\w*|эллипс\w*|тренировк\w*|отжиман\w*|подтягиван\w*|планк\w*)\b)|"
    r"\bтренировк[ауе]\s+(?:сделана|выполнена|готова|закончил\w*)\b)"
)

_MEAL_LOG_EXPLICIT_RE = re.compile(
    r"(?iu)(?:^(?:я\s+|только\s+что\s+|сегодня\s+|утром\s+|днём\s+|вечером\s+|на\s+(?:завтрак|обед|ужин|перекус)\s+)*"
    r"(?:съел[аи]?|доел[аи]?|перекусил[аи]?|позавтракал[аи]?|пообедал[аи]?|поужинал[аи]?|поел[аи]?)\s+(.+)|"
    r"^(?:я\s+|сегодня\s+|утром\s+|только\s+что\s+)*выпил[аи]?\s+(?!вод[ауы]?\b)(.+)|"
    r"^на\s+(?:завтрак|обед|ужин|перекус)\s+(?:был[аои]?|ел[аи]?|съел[аи]?)\s+(.+))"
)

_PANTRY_ADD_RE = re.compile(
    r"(?iu)(?:^(?:я\s+|мы\s+|уже\s+)?(?:купил[аи]?|взял[аи]?|прин[её]с(?:ла|ли)?|докупил[аи]?)\s+(.+)|"
    r"^(?:дома\s+есть|положи\s+в\s+холодильник|добавь\s+в\s+холодильник|в\s+холодильнике\s+есть)\s+(.+))"
)

_PULSE_NEG_RE = re.compile(r"(?iu)\bне\s+(?:поел|пообедал|поужинал|позавтракал|встал|пил|выпил|чистил|убрал|ложусь)")

_PULSE_LOG_RULES = (
    (re.compile(r"(?iu)\b(?:убрал[аи]?\s+(?:телефон|мобил\w*)|ложусь(?:\s+спать)?|иду\s+спать)\b"), "bedtime", "Отбой"),
    (re.compile(r"(?iu)\bпочистил[аи]?\s+зуб\w*\b"), "teeth", "Чистка зубов"),
    (re.compile(r"(?iu)\b(?:выпил[аи]?|попил[аи]?)\s+(?:стакан\s+)?вод\w*\b"), "water", "Стакан воды"),
    (
        re.compile(r"(?iu)^(?:я\s+|уже\s+|сегодня\s+|только\s+что\s+)*поужинал[аи]?(?:\s+(?:дома|хорошо|вкусно|плотно|уже))?$"),
        "dinner",
        "Ужин",
    ),
    (
        re.compile(
            r"(?iu)^(?:я\s+|уже\s+|сегодня\s+|только\s+что\s+)*позавтракал[аи]?(?:\s+(?:дома|хорошо|вкусно|плотно|уже))?$"
        ),
        "breakfast",
        "Завтрак",
    ),
    (
        re.compile(
            r"(?iu)^(?:я\s+|уже\s+|сегодня\s+|только\s+что\s+)*(?:пообедал[аи]?|поел[аи]?)(?:\s+(?:дома|хорошо|вкусно|плотно|уже))?$"
        ),
        "lunch",
        "Приём пищи",
    ),
    (re.compile(r"(?iu)^(?:(?:я|вот|только|сейчас|уже)\s+)*(?:встал[аи]?|проснул(?:ся|ась))\b"), "wake", "Подъём"),
)


_PANTRY_LOCATION_STRIP_RE = re.compile(
    r"(?iu)\b(?:в\s+холодильник\w*|из\s+холодильник\w*|из\s+кладовк\w*|дома|сегодня|уже)\b"
)
_PANTRY_PER_PACK_STRIP_RE = re.compile(
    r"(?iu)\bпо\s+\d+(?:[.,]\d+)?\s*(?:кг|килограмм\w*|г|гр|грамм\w*|мл|миллилитр\w*|л|литр\w*)\b"
)
_COMMA_OR_AND_SPLIT_RE = re.compile(r",|\s+и\s+")
_HHMM_EXTRACT_RE = re.compile(r"(\d{1,2})\s*[:.-]\s*(\d{2})")
_IDEA_PREFIX_1_RE = re.compile(r"(?iu)^(?:а\s+)?(?:ещё\s+)?(?:придумал[аи]?\s+)")
_IDEA_PREFIX_2_RE = re.compile(r"(?iu)^(?:а\s+)?(?:ещё\s+)?иде[яю]\b(?:\s*[:\-–—]\s*|\s+)(?=\S)")
_IDEA_PREFIX_3_RE = re.compile(r"(?iu)^(?:хочу\s+когда-?нибудь\s+|когда-?нибудь\s+хочу\s+|когда-?нибудь\s+)")
_IDEA_ACCUSATIVE_START_RE = re.compile(r"(?iu)^идею\b")
_SHOPPING_REMOVE_STRIP_RES = (
    re.compile(r"(?iu)\bиз\s+(?:списка\s+)?покупок\b"),
    re.compile(r"(?iu)\bв\s+списке\s+покупок\b"),
    re.compile(r"(?iu)\bне\s+(?:надо|нужно)\s+(?:покупать|брать)\b"),
    re.compile(r"(?iu)\b(?:уже\s+)?наш(?:ёл|елся|лась|лось|лись)\b"),
    re.compile(r"(?iu)\b(?:пожалуйста\s+)?(?:убер[иь]|удал[иь]|убрать|удалить|вычеркн[иь]|вычеркнуть)\b"),
    re.compile(r"(?iu)\b(?:не|нет|кстати|её|его|их|это|уже)\b"),
)
_EXPENSE_BUY_FOR_RE = re.compile(r"(?iu)\bкупил[аи]?\s+(.+?)\s+за\s+(\d+(?:[.,]\d+)?)")
_EXPENSE_TIME_STOPWORDS_RE = re.compile(r"(?iu)\b(?:уже|сегодня|вчера|там)\b")
_EXPENSE_AMOUNT_RE = re.compile(r"(\d+(?:[.,]\d+)?)")
_EXPENSE_CAT_PREP_RE = re.compile(r"(?iu)\b(?:на|за)\s+([а-яёa-z0-9-]+)")
_ALPHA_WORD_RE = re.compile(r"[а-яёa-z]+")
_REMINDER_TITLE_STRIP_RES = (
    re.compile(r"(?iu)^(?:пожалуйста\s+)?(?:напомни(?:\s+мне)?|поставь\s+напоминание|сделай\s+напоминание)\s*"),
    re.compile(r"(?iu)\b(?:сегодня|завтра|послезавтра|потом|позже|утром|днём|вечером|ночью)\b"),
    re.compile(r"(?iu)\bчерез\s+\d+\s*(?:мин\w*|час\w*|ч|дн\w*|день|дня|дней)\b"),
    re.compile(r"(?iu)\b(?:в|во|на)\s+(?:понедель\w*|вторник\w*|сред\w*|четвер\w*|пятниц\w*|суббот\w*|воскрес\w*)\b"),
    re.compile(r"(?iu)\b(?:в|на|к)\s*\d{1,2}\s*[:.]\s*\d{2}\b"),
    re.compile(r"(?iu)\b(?:в|на|к)\s*\d{1,2}(?:\s*час\w*)?(?:\s*(?:утра|дня|вечера|ночи))?\b"),
    re.compile(r"(?iu)\b\d{1,2}\.\d{1,2}(?:\.\d{4})?\b"),
)


def _split_pantry_products_with_qty(tail: str) -> list[tuple[str, float, str]]:
    clean = _PANTRY_LOCATION_STRIP_RE.sub(" ", tail or "")
    parts = _COMMA_OR_AND_SPLIT_RE.split(clean)
    out: list[tuple[str, float, str]] = []
    for p in parts:
        raw_p = p.strip()
        if not raw_p:
            continue
        qty, unit = _extract_shopping_qty_unit(raw_p)
        stripped = _PANTRY_PER_PACK_STRIP_RE.sub(" ", raw_p)
        stripped = _SHOPPING_QTY_STRIP_RE.sub(" ", stripped)
        cand = _capitalize_first(_nominative_shopping_phrase(stripped.strip()))
        if cand and len(cand) >= 2 and cand.lower() not in {"все", "всё", "это"}:
            out.append((cand, qty, unit))
    return out


def _split_pantry_products(tail: str) -> list[str]:
    return [name for name, _, _ in _split_pantry_products_with_qty(tail)]


# --- Phonetic / edit-distance vocab normalization ---

_CYR_TOKEN_RE = re.compile(r"[а-яёa-z]{3,}", re.IGNORECASE)

_PHONETIC_PAIRS: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"м", "н"}),
        frozenset({"п", "б"}),
        frozenset({"т", "д"}),
        frozenset({"к", "г"}),
        frozenset({"ф", "в"}),
        frozenset({"с", "з"}),
        frozenset({"ш", "ж"}),
        frozenset({"о", "а"}),
        frozenset({"е", "и"}),
        frozenset({"и", "я"}),
        frozenset({"е", "я"}),
        frozenset({"ц", "с"}),
        frozenset({"щ", "ш"}),
    }
)

_FOOD_PREP_BEFORE_RE = re.compile(
    r"(?iu)(?:^|\s)(?:из|с|со|без|для|добавил\w*|поел\w*|съел\w*|плов\w*|суп\w*|салат\w*|каш\w*)\s+$"
)

_VOCAB_NORM_STOPWORDS: frozenset[str] = frozenset(
    {
        "что", "как", "где", "когда", "почему", "зачем", "кто", "куда", "откуда",
        "это", "этот", "эта", "эти", "того", "тому", "тем", "все", "всё", "вся", "всех",
        "или", "для", "про", "без", "при", "под", "над", "перед", "после", "через", "между",
        "меня", "тебя", "себя", "него", "нее", "них", "нам", "вам", "мне", "тебе", "себе",
        "мой", "моя", "мое", "мои", "твой", "наш", "ваш", "свой", "сам", "сама", "сами", "там",
        "быть", "было", "была", "были", "будет", "буду", "есть", "нет", "нету", "надо", "нужно",
        "можно", "хочу", "могу", "поел", "поела", "съел", "съела", "выпил", "выпила",
        "пообедал", "пообедала", "поужинал", "поужинала", "позавтракал", "позавтракала",
        "перекусил", "перекусила", "купил", "купила", "взял", "взяла", "сделал", "сделала",
        "пришел", "пришла", "пришли", "дождь", "дождя", "дождем", "дождём",
        "завтрак", "обед", "ужин", "перекус", "еда", "блюдо", "порция", "грамм", "грамма", "литр",
        "сегодня", "вчера", "завтра", "утром", "днем", "вечером", "ночью", "сейчас", "уже", "еще",
        "очень", "просто", "только", "много", "мало", "больше", "меньше", "примерно", "около",
        "вода", "воды", "воду", "хлеб", "хлеба", "мясо", "мяса", "мясом", "рыба", "рыбы", "рыбой",
        "сыр", "сыра", "сыром", "рис", "риса", "рисом", "суп", "супа", "супом", "чай", "чая", "кофе",
        "плов", "плова", "пловом", "каша", "каши", "кашу", "кашей", "салат", "салата", "салатом",
        "молоко", "молока", "молоком", "масло", "масла", "маслом", "сахар", "соль", "соли", "солью",
        "яйцо", "яйца", "мука", "творог", "сметана", "сметаны", "сметаной", "йогурт",
        "гречка", "гречки", "гречкой", "овсянка", "овсянки", "овсянкой", "паста", "макароны",
        "курица", "курицы", "курицей", "индейка", "говядина", "тофу", "лаваш", "лаваша",
        "банан", "банана", "яблоко", "яблока", "картошка", "картофель", "морковь", "лук", "лука",
        "чеснок", "огурец", "огурцы", "помидор", "помидоры", "томат", "перец", "капуста",
        "офис", "работа", "сидячая", "сидячий", "дома", "домой", "хорошо", "ладно", "спасибо",
        "привет", "пока", "давай", "конечно", "именно", "выбираю", "беру",
        "сделан", "сделана", "годен", "годна", "суток", "день", "дня", "дней", "неделя", "недели",
        "написано", "сказано", "значит",
    }
)


def _phonetic_edit_distance(a: str, b: str) -> float:
    la, lb = len(a), len(b)
    if a == b:
        return 0.0
    if abs(la - lb) > 2:
        return float(abs(la - lb) + 1)
    prev = [float(j) for j in range(lb + 1)]
    for i in range(1, la + 1):
        curr = [float(i)] + [0.0] * lb
        ca = a[i - 1]
        for j in range(1, lb + 1):
            cb = b[j - 1]
            if ca == cb:
                sub_cost = 0.0
            elif frozenset({ca, cb}) in _PHONETIC_PAIRS:
                sub_cost = 0.65
            else:
                sub_cost = 1.0
            curr[j] = min(
                prev[j] + 1.0,
                curr[j - 1] + 1.0,
                prev[j - 1] + sub_cost,
            )
        prev = curr
    return prev[lb]


def _build_vocab_inflections(vocab_names: Sequence[str]) -> dict[str, set[str]]:
    forms_by_base: dict[str, set[str]] = {}
    for raw_name in vocab_names:
        norm = str(raw_name or "").strip().lower().replace("ё", "е")
        for w in _CYR_TOKEN_RE.findall(norm):
            if len(w) < 3 or w in _VOCAB_NORM_STOPWORDS:
                continue
            forms = forms_by_base.setdefault(w, set())
            forms.add(w)
            if w.endswith(("а", "я")):
                stem = w[:-1]
                for suf in ("а", "ы", "е", "у", "ой", "ою", "и", "я", "ю", "ей"):
                    forms.add(stem + suf)
            elif w.endswith(("о", "е", "ь")):
                stem = w[:-1]
                for suf in ("о", "а", "у", "ом", "ем", "е", "ь", "и", "ью", "ей"):
                    forms.add(stem + suf)
            else:
                for suf in ("", "а", "у", "ом", "ем", "е", "ы", "и", "ов", "ев", "ам", "ами", "ах"):
                    forms.add(w + suf)
    return forms_by_base


def normalize_text_with_vocab(
    text: str,
    vocab_names: Sequence[str],
) -> tuple[str, list[tuple[str, str]]]:
    """Исправить фонетические STT-опечатки (например, «мута» -> «нута») по словарю продуктов/рецептов."""
    raw = str(text or "")
    if not raw or not vocab_names:
        return raw, []
    forms_by_base = _build_vocab_inflections(vocab_names)
    if not forms_by_base:
        return raw, []

    all_exact_forms: set[str] = set()
    for fset in forms_by_base.values():
        all_exact_forms.update(fset)

    replacements: list[tuple[str, str]] = []

    def _replace_match(m: re.Match[str]) -> str:
        orig = m.group(0)
        low = orig.lower().replace("ё", "е")
        if len(low) < 4 or low in _VOCAB_NORM_STOPWORDS or low in all_exact_forms:
            return orig
        if len(low) == 4:
            prefix = raw[: m.start()].lower().replace("ё", "е")
            if not _FOOD_PREP_BEFORE_RE.search(prefix):
                return orig
        best_cand = ""
        best_dist = 99.0
        max_allowed = 0.75 if len(low) == 4 else 1.05
        for fset in forms_by_base.values():
            for cand in fset:
                if len(low) == 4:
                    if len(cand) != 4:
                        continue
                else:
                    if len(cand) < 5 or abs(len(low) - len(cand)) > 1:
                        continue
                d = _phonetic_edit_distance(low, cand)
                if d <= max_allowed and d < best_dist:
                    best_dist = d
                    best_cand = cand
        if not best_cand:
            return orig
        replacement = best_cand.capitalize() if orig[0].isupper() else best_cand
        replacements.append((orig, replacement))
        return replacement

    normalized = _CYR_TOKEN_RE.sub(_replace_match, raw)
    return normalized, replacements


# --- NL Fridge Expiry (pantry_expiry) ---

_EXPIRY_PROD_MARKER_RE = re.compile(
    r"(?iu)\b(?:сделан[оаы]?|изготовлен[оаы]?|произведен[оаы]?|выпечен[оаы]?|"
    r"упакован[оаы]?|дат[аы]\s+(?:изготовления|производства|выработки))\b"
)
_EXPIRY_UNTIL_MARKER_RE = re.compile(
    r"(?iu)\b(?:год(?:ен|на|но|ны)|срок(?:\s+годности)?|использовать|употребить)\s+до\b"
)
_EXPIRY_SHELF_LIFE_HEADER_RE = re.compile(
    r"(?iu)\b(?:срок(?:\s+годности)?|год(?:ен|на|но|ны)|хранить(?:ся)?)\b"
)
_EXPIRY_DURATION_RE = re.compile(
    r"(?iu)\b(\d+(?:[.,]\d+)?|один|одна|одни|одних|одну|два|две|двое|двух|"
    r"три|трое|тр[её]х|четыре|четверо|четыр[её]х|пять|пяти|шесть|шести|"
    r"семь|семи|восемь|девять|десять|двенадцать|четырнадцать|полтора|полторы|пар[ау])\s*"
    r"(сут(?:ок|ки|ках)?|дн(?:ей|я|ь)?|день|недел(?:я|и|ь|ю)?|месяц(?:а|ев)?|час(?:а|ов)?)\b"
)
_EXPIRY_DM_FLEX_RE = re.compile(r"\b(\d{1,2})\s*[.,/]\s*(\d{1,2})(?:\s*[.,/]\s*(\d{2,4}))?\b")
_EXPIRY_STRIP_PATTERNS: tuple[re.Pattern[str], ...] = (
    _EXPIRY_PROD_MARKER_RE,
    _EXPIRY_UNTIL_MARKER_RE,
    _EXPIRY_SHELF_LIFE_HEADER_RE,
    _EXPIRY_DURATION_RE,
    _RU_MONTH_DATE_RE,
    _EXPIRY_DM_FLEX_RE,
    re.compile(r"(?iu)\b(?:написано|указано|там|то\s+есть|в\s+холодильник\w*|срок|годности|годность|до|от|на|в|с|по|и|строгодец|вчера|сегодня|позавчера)\b"),
)
_EXPIRY_NON_ACTION_GUARD_RE = re.compile(
    r"(?iu)(?:\bнапомн\w*|\bв\s+календар\w*|\bпотратил\w*|\bсъел[аи]?\b|\bпоел[аи]?\b|\bкупил[аи]?\b)"
)

_RU_NUM_WORDS: dict[str, float] = {
    "один": 1, "одна": 1, "одни": 1, "одних": 1, "одну": 1,
    "два": 2, "две": 2, "двое": 2, "двух": 2, "пара": 2, "пару": 2,
    "три": 3, "трое": 3, "трех": 3, "трёх": 3,
    "четыре": 4, "четверо": 4, "четырех": 4, "четырёх": 4,
    "пять": 5, "пяти": 5,
    "шесть": 6, "шести": 6,
    "семь": 7, "семи": 7,
    "восемь": 8,
    "девять": 9,
    "десять": 10,
    "двенадцать": 12,
    "четырнадцать": 14,
    "полтора": 1.5, "полторы": 1.5,
}


def _extract_shelf_life_days(raw: str) -> Optional[int]:
    m = _EXPIRY_DURATION_RE.search(raw or "")
    if not m:
        return None
    num_raw = m.group(1).strip().lower().replace(",", ".")
    unit_raw = m.group(2).strip().lower().replace("ё", "е")
    if num_raw in _RU_NUM_WORDS:
        val = _RU_NUM_WORDS[num_raw]
    else:
        try:
            val = float(num_raw)
        except ValueError:
            return None
    if val <= 0:
        return None
    if unit_raw.startswith("недел"):
        return max(1, int(round(val * 7)))
    if unit_raw.startswith("месяц"):
        return max(1, int(round(val * 30)))
    if unit_raw.startswith("час"):
        return max(1, int(round(val / 24.0)))
    return max(1, int(round(val)))


def _parse_flex_date(raw: str, local_today: datetime.date, *, is_production: bool) -> Optional[datetime.date]:
    txt = (raw or "").lower()
    if is_production:
        if "позавчера" in txt:
            return local_today - datetime.timedelta(days=2)
        if "вчера" in txt:
            return local_today - datetime.timedelta(days=1)
        if "сегодня" in txt:
            return local_today
    m_dm = _EXPIRY_DM_FLEX_RE.search(txt)
    if m_dm:
        dd, mm = int(m_dm.group(1)), int(m_dm.group(2))
        yy_raw = m_dm.group(3)
        if 1 <= mm <= 12 and 1 <= dd <= 31:
            if yy_raw:
                yy = int(yy_raw)
                if yy < 100:
                    yy += 2000
                try:
                    return datetime.date(yy, mm, dd)
                except ValueError:
                    pass
            else:
                try:
                    cand = datetime.date(local_today.year, mm, dd)
                except ValueError:
                    cand = None
                if cand is not None:
                    if is_production:
                        if cand > local_today + datetime.timedelta(days=60):
                            try:
                                cand = datetime.date(local_today.year - 1, mm, dd)
                            except ValueError:
                                pass
                    else:
                        if cand < local_today - datetime.timedelta(days=180):
                            try:
                                cand = datetime.date(local_today.year + 1, mm, dd)
                            except ValueError:
                                pass
                    return cand

    m_ru = _RU_MONTH_DATE_RE.search(txt)
    if m_ru:
        dd = int(m_ru.group(1))
        m_word = m_ru.group(2).lower().replace("ё", "е")
        yy = int(m_ru.group(3)) if m_ru.group(3) else None
        mm = next((val for stem, val in _RU_MONTHS.items() if m_word.startswith(stem)), None)
        if mm and 1 <= dd <= 31:
            if yy is not None:
                try:
                    return datetime.date(yy, mm, dd)
                except ValueError:
                    return None
            try:
                cand = datetime.date(local_today.year, mm, dd)
            except ValueError:
                return None
            if is_production and cand > local_today + datetime.timedelta(days=60):
                try:
                    cand = datetime.date(local_today.year - 1, mm, dd)
                except ValueError:
                    pass
            elif not is_production and cand < local_today - datetime.timedelta(days=180):
                try:
                    cand = datetime.date(local_today.year + 1, mm, dd)
                except ValueError:
                    pass
            return cand
    return None


def _clean_expiry_product_title(raw: str) -> str:
    txt = str(raw or "").strip()
    for pat in _EXPIRY_STRIP_PATTERNS:
        txt = pat.sub(" ", txt)
    txt = _MULTISPACE_RE.sub(" ", txt).strip(" ,.;:!?\"'«»-…")
    return _capitalize_first(_nominative_shopping_phrase(txt)) if txt else ""


def _extract_pantry_expiry(
    raw: str,
    now_utc: datetime.datetime,
    tz_str: str,
) -> Optional[ParsedInboxItem]:
    txt = str(raw or "").strip()
    if not txt:
        return None
    has_prod = bool(_EXPIRY_PROD_MARKER_RE.search(txt))
    has_until = bool(_EXPIRY_UNTIL_MARKER_RE.search(txt))
    has_header = bool(_EXPIRY_SHELF_LIFE_HEADER_RE.search(txt))
    shelf_days = _extract_shelf_life_days(txt)

    if not (has_prod or has_until or (has_header and shelf_days is not None)):
        return None
    if _EXPIRY_NON_ACTION_GUARD_RE.search(txt) and not (has_prod or has_until):
        return None

    local_today = _to_local_now(now_utc, tz_str).date()
    expires_date: Optional[datetime.date] = None

    if has_prod and shelf_days is not None:
        m_prod = _EXPIRY_PROD_MARKER_RE.search(txt)
        tail_for_date = txt[m_prod.start() :] if m_prod else txt
        prod_date = _parse_flex_date(tail_for_date, local_today, is_production=True) or _parse_flex_date(
            txt, local_today, is_production=True
        )
        if prod_date is not None:
            expires_date = prod_date + datetime.timedelta(days=shelf_days)
    elif has_until:
        m_until = _EXPIRY_UNTIL_MARKER_RE.search(txt)
        tail_for_date = txt[m_until.end() :] if m_until else txt
        expires_date = _parse_flex_date(tail_for_date, local_today, is_production=False) or _parse_flex_date(
            txt, local_today, is_production=False
        )
    elif has_header and shelf_days is not None:
        expires_date = local_today + datetime.timedelta(days=shelf_days)

    if expires_date is None:
        return None

    prod_title = _clean_expiry_product_title(txt)
    if not prod_title:
        return None
    return ParsedInboxItem(
        kind="pantry_expiry",
        title=prod_title,
        source_quote=txt,
        schedule=ResolvedSchedule(
            resolved_date=expires_date.isoformat(),
            resolved_time=None,
            is_ambiguous=False,
        ),
    )


# --- Lifestyle profile_update & pulse_slot_toggle ---

_MEAL_TIME_SLOT_RE = re.compile(
    r"(?iu)\b(завтрак|обед|ужин)\b(?:\s+(?:теперь|обычно|будет|у\s+меня|переношу|сдвигаю))?"
    r"\s*(?:[:—–-]\s*)?"
    r"(?:(?:в|на|к)\s*(\d{1,2}\s*[:.-]\s*\d{2}|\d{1,2}(?:\s*(?:час\w*\s*)?(?:утра|дня|вечера|ночи))?)"
    r"|(\d{1,2}\s*[:-]\s*\d{2}))\b"
)
_MEAL_TIME_EXCLUDE_RE = re.compile(
    r"(?iu)(?:\b(?:съел|поел|выпил|был[аои]?|позавтракал|пообедал|поужинал|готовил|приготовил|"
    r"напомн\w*|календар\w*|встреч\w*|купить|покупк\w*)\b)"
)
_MEAL_SLOT_RU_TO_EN: dict[str, tuple[str, str]] = {
    "завтрак": ("breakfast", "Завтрак"),
    "обед": ("lunch", "Обед"),
    "ужин": ("dinner", "Ужин"),
}

_ACTIVITY_STATUS_EXCLUDE_RE = re.compile(
    r"(?iu)(?:\bсейчас\b|\bустал[аи]?\b|\bболит\b|\bнапомн\w*\b|\bзадач\w*\b)"
)
_ACTIVITY_LEVEL_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "sedentary",
        "малоподвижный (офис)",
        re.compile(
            r"(?iu)(?:\bработа\b.*\b(?:офис\w*|сидяч\w*|из\s+дома|удален\w*|удалён\w*|за\s+комп\w*)\b|"
            r"\bсидяч(?:ая|ий|ее)\s+(?:работа|образ\s+жизни)\b|\bработа\s+офис\b|"
            r"\bработа(?:ю)?\s+из\s+дома\b|\bиз\s+дома\s+работаю\b|\bдома\s+работаю\b|"
            r"\b(?:на\s+)?удаленк\w*\b|\b(?:на\s+)?удалёнк\w*\b|"
            r"\bудаленн(?:ая|ый|о)\s+работ\w*\b|\bудалённ(?:ая|ый|о)\s+работ\w*\b|"
            r"\bофисная\s+работа\b|\bмалоподвижн\w*\b|\bмало\s+двигаюсь\b)"
        ),
    ),
    (
        "active",
        "высокая активность",
        re.compile(
            r"(?iu)(?:\bвысок(?:ая|ой)\s+активност\w*\b|\bтренируюсь\s+(?:каждый\s+день|5|6|7)\b|"
            r"\bфизическая\s+работа\b)"
        ),
    ),
    (
        "moderate",
        "средняя активность",
        re.compile(
            r"(?iu)(?:\bсредн(?:яя|ей)\s+активност\w*\b|\bтренируюсь\s+[234]\s*раз\w*\b|"
            r"\bрегулярно\s+тренируюсь\b|\bхожу\s+в\s+зал\b)"
        ),
    ),
    (
        "light",
        "лёгкая активность",
        re.compile(
            r"(?iu)(?:\bмного\s+хожу\b|\bхожу\s+пешком\b|\bл[её]гк(?:ая|ой)\s+активност\w*\b|\bмного\s+гуляю\b)"
        ),
    ),
)

_SLOT_DISABLE_RULES: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "breakfast",
        "Завтрак",
        re.compile(
            r"(?iu)(?:\b(?:я\s+|обычно\s+|вообще\s+)?не\s+(?:завтракаю|ем\s+по\s+утрам|ем\s+утром)\b|"
            r"\b(?:отключи|убери|не\s+напоминай\s+про)\s+(?:слот\s+)?завтрак\w*\b)"
        ),
    ),
    (
        "lunch",
        "Обед",
        re.compile(
            r"(?iu)(?:\b(?:я\s+|обычно\s+|вообще\s+)?не\s+обедаю\b|\bв\s+обед\s+не\s+ем\b|\bбез\s+обеда\b|"
            r"\bтолько\s+завтрак\s+и\s+ужин\b|"
            r"\b(?:отключи|убери|не\s+напоминай\s+про)\s+(?:слот\s+)?обед\w*\b)"
        ),
    ),
    (
        "dinner",
        "Ужин",
        re.compile(
            r"(?iu)(?:\b(?:я\s+|обычно\s+|вообще\s+)?не\s+ужинаю\b|\bвечером\s+не\s+ем\b|"
            r"\b(?:отключи|убери|не\s+напоминай\s+про)\s+(?:слот\s+)?ужин\w*\b)"
        ),
    ),
)
_ONE_OFF_SLOT_SKIP_RE = re.compile(
    r"(?iu)\b(?:сегодня|щас|сейчас|пропускаю|пропущу|не\s+буду|не\s+стал[аи]?|не\s+успел[аи]?)\b"
)
_EXPLICIT_SLOT_DISABLE_RE = re.compile(
    r"(?iu)\b(?:отключи|убери|не\s+напоминай|обычно|вообще|только\s+завтрак\s+и\s+ужин)\b"
)


def _normalize_flexible_hhmm(raw_time: str) -> Optional[str]:
    txt = str(raw_time or "").strip().lower()
    if not txt:
        return None
    m_hm = _HHMM_EXTRACT_RE.search(txt)
    if m_hm:
        hh, mm = int(m_hm.group(1)), int(m_hm.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return f"{hh:02d}:{mm:02d}"
    m_q = _TIME_QUALIFIER_RE.search(txt)
    if m_q:
        hh = int(m_q.group(1))
        qual = m_q.group(2)
        if qual == "дня" and 1 <= hh <= 5:
            hh += 12
        elif qual == "вечера" and 1 <= hh <= 11:
            hh += 12
        elif qual == "ночи" and hh == 12:
            hh = 0
        if 0 <= hh <= 23:
            return f"{hh:02d}:00"
    m_only = _TIME_STANDALONE_HOUR_RE.match(txt)
    if m_only:
        hh = int(m_only.group(1))
        if 0 <= hh <= 23:
            return f"{hh:02d}:00"
    return None


def _extract_profile_update_item(clause: str) -> Optional[ParsedInboxItem]:
    raw = str(clause or "").strip()
    if not raw:
        return None
    if not _MEAL_TIME_EXCLUDE_RE.search(raw):
        m_mt = _MEAL_TIME_SLOT_RE.search(raw)
        if m_mt:
            slot_ru_raw = m_mt.group(1).lower()
            slot_info = _MEAL_SLOT_RU_TO_EN.get(slot_ru_raw)
            hhmm = _normalize_flexible_hhmm(m_mt.group(2) or m_mt.group(3) or "")
            if slot_info and hhmm:
                slot_en, slot_ru = slot_info
                return ParsedInboxItem(
                    kind="profile_update",
                    title=f"{slot_ru} в {hhmm}",
                    source_quote=raw,
                    category=f"meal_time:{slot_en}",
                    schedule=ResolvedSchedule(
                        resolved_date=None,
                        resolved_time=hhmm,
                        is_ambiguous=False,
                    ),
                )
    if not _ACTIVITY_STATUS_EXCLUDE_RE.search(raw):
        for level_key, level_ru, pat in _ACTIVITY_LEVEL_PATTERNS:
            if pat.search(raw):
                return ParsedInboxItem(
                    kind="profile_update",
                    title=f"Активность: {level_ru}",
                    source_quote=raw,
                    category=f"activity_level:{level_key}",
                )
    return None


def _extract_pulse_slot_toggle_items(clause: str) -> list[ParsedInboxItem]:
    clean = str(clause or "").strip().replace("ё", "е")
    if not clean:
        return []
    if _ONE_OFF_SLOT_SKIP_RE.search(clean) and not _EXPLICIT_SLOT_DISABLE_RE.search(clean):
        return []
    out: list[ParsedInboxItem] = []
    for slot_key, slot_ru, pat in _SLOT_DISABLE_RULES:
        if pat.search(clean):
            out.append(
                ParsedInboxItem(
                    kind="pulse_slot_toggle",
                    title=f"Отключить слот «{slot_ru}»",
                    source_quote=clause,
                    category=slot_key,
                )
            )
    return out


def _extract_bedtime_hhmm(raw: str) -> Optional[str]:
    m = _HHMM_EXTRACT_RE.search(raw or "")
    if not m:
        return None
    hh = int(m.group(1))
    mm = int(m.group(2))
    if hh > 23 or mm > 59:
        return None
    return f"{hh:02d}:{mm:02d}"


def _clean_idea_title(raw: str) -> str:
    txt = (raw or "").strip()
    txt = _IDEA_PREFIX_1_RE.sub("", txt).strip()
    txt = _IDEA_PREFIX_2_RE.sub("", txt).strip()
    txt = _IDEA_PREFIX_3_RE.sub("", txt).strip()
    txt = _IDEA_ACCUSATIVE_START_RE.sub("Идея", txt)
    return _capitalize_first(txt) or _capitalize_first(raw)


def _split_shopping_items(clause: str) -> list[str]:
    """Разбить короткую покупку с запятыми/'и' (например 'купить овсяное молоко и бананы') на позиции."""
    cleaned = _clean_shopping_title(clause)
    if not cleaned:
        return []
    parts = [p.strip(" ,.;") for p in _COMMA_OR_AND_SPLIT_RE.split(cleaned) if p.strip(" ,.;")]
    if len(parts) <= 1:
        return [cleaned]
    if all(1 <= len(p.split()) <= 4 for p in parts):
        return [_capitalize_first(_nominative_shopping_phrase(p)) for p in parts if p]
    return [cleaned]


def _clean_shopping_remove_title(raw: str) -> str:
    txt = (raw or "").strip()
    for pat in _SHOPPING_REMOVE_STRIP_RES:
        txt = pat.sub(" ", txt)
    cleaned = _capitalize_first(txt)
    return cleaned or _capitalize_first(raw)


def _extract_expense_details(raw: str) -> tuple[float, str, str]:
    txt = (raw or "").strip()
    m_buy = _EXPENSE_BUY_FOR_RE.search(txt)
    if m_buy:
        amount = float(m_buy.group(2).replace(",", "."))
        cat_raw = _EXPENSE_TIME_STOPWORDS_RE.sub(" ", m_buy.group(1))
        cat = _MULTISPACE_RE.sub(" ", cat_raw).strip(" ,.;:-").lower() or "другое"
        return amount, cat, _capitalize_first(cat)

    m_num = _EXPENSE_AMOUNT_RE.search(txt)
    if not m_num:
        return 0.0, "другое", _capitalize_first(txt)
    amount = float(m_num.group(1).replace(",", "."))

    cat = ""
    m_for = _EXPENSE_CAT_PREP_RE.search(txt)
    if m_for:
        cand = m_for.group(1).strip().lower()
        if cand not in {"руб", "рубля", "рублей", "р"}:
            cat = cand
    if not cat:
        skip = {
            "потратил", "потратила", "потратили", "ушло", "вышло",
            "отдал", "отдала", "заплатил", "заплатила", "купил", "купила",
            "руб", "рубля", "рублей", "р", "на", "за", "в", "сегодня", "вчера",
        }
        for tok in _ALPHA_WORD_RE.findall(txt.lower()):
            if tok not in skip and len(tok) > 1:
                cat = tok
                break
    cat = cat or "другое"
    return amount, cat, _capitalize_first(cat)


def _clean_reminder_title(raw: str, resolved_time: Optional[str]) -> str:
    txt = (raw or "").strip()
    for pat in _REMINDER_TITLE_STRIP_RES:
        txt = pat.sub(" ", txt)
    if resolved_time:
        txt = txt.replace(resolved_time, " ")
    return _capitalize_first(txt) or "Напоминание"


_IMPLICIT_APPT_DATE_RE = re.compile(
    r"(?iu)\b(?:сегодня|завтра|послезавтра)\b.*\bв\s+\d{1,2}:\d{2}\b|\bв\s+\d{1,2}:\d{2}\b.*\b(?:сегодня|завтра|послезавтра)\b"
)
_IMPLICIT_APPT_EXCLUDE_RE = re.compile(
    r"(?iu)\b(?:вчера|напомн\w*|потратил\w*|купил\w*|съел\w*|поел\w*|выпил\w*|"
    r"проснул\w*|встал\w*|лёг\w*|легла|ложусь|взвесил\w*|пробежал\w*|сделал\w*|отмен\w*|удал\w*)\b"
)
_CALENDAR_EVENT_TRIGGER_RE = re.compile(
    r"(?iu)(?:\b(?:запиш[иь]|добав[иь]|постав[иь]|внес[иь]|занес[иь]|сохран[иь])\s+в\s+(?:google\s+|гугл\s+)?календар\w*|"
    r"\bв\s+(?:google\s+|гугл\s+)?календар\w*\s+(?:на|в|завтра|сегодня|послезавтра|\d)|"
    r"\b(?:постав[иь]|запланируй|назнач[иь])\s+(?:встречу|созвон|событие)\b)"
)

_QUERY_CALENDAR_RE = re.compile(
    r"(?iu)^(?:а\s+)?(?:покажи\s+|подскажи\s+|скажи\s+|глянь\s+)?"
    r"(?:что\s+(?:у\s+меня\s+)?в\s+(?:google\s+|гугл\s+)?календар\w*|"
    r"какие\s+(?:у\s+меня\s+)?(?:встречи|события|планы\s+в\s+календаре)|"
    r"(?:мой\s+)?(?:google\s+|гугл\s+)?календарь|"
    r"(?:мо[её]\s+)?расписание(?:\s+на\s+\S+)?)\b"
)


_TIME_RANGE_RE = re.compile(
    r"(?iu)(?:с\s*)?(\d{1,2})\s*[:.]\s*(\d{2})\s*(?:-|–|—|\bдо\b)\s*(\d{1,2})\s*[:.]\s*(\d{2})"
)
_DUR_15H_RE = re.compile(r"\b(?:на\s+)?полтора\s+часа\b|\b1[.,]5\s*час")
_DUR_HALF_H_RE = re.compile(r"\b(?:на\s+)?полчаса\b")
_DUR_HOURS_RE = re.compile(r"\bна\s+(\d+(?:[.,]\d+)?)\s*(?:час\w*|ч)\b")
_DUR_ONE_HOUR_RE = re.compile(r"\bна\s+(?:один\s+)?час\b")
_DUR_MIN_RE = re.compile(r"\bна\s+(\d+)\s*(?:мин\w*|м)\b")
_CAL_EVENT_STRIP_RES = (
    re.compile(r"(?iu)^(?:пожалуйста\s+)?(?:запиш[иь]|добав[иь]|постав[иь]|внес[иь]|занес[иь]|сохран[иь])(?:\s+мне)?\s+"),
    re.compile(r"(?iu)\bв\s+(?:google\s+|гугл\s+)?календар\w*\b"),
    re.compile(r"(?iu)\b(?:сегодня|завтра|послезавтра|потом|позже|утром|днём|вечером|ночью)\b"),
    re.compile(r"(?iu)\b(?:в|во)\s+(?:понедель\w*|вторник\w*|сред\w*|четвер\w*|пятниц\w*|суббот\w*|воскрес\w*)\b"),
    re.compile(r"(?iu)\b(?:с\s*)?\d{1,2}\s*[:.]\s*\d{2}\s*(?:-|–|—|\bдо\b)\s*\d{1,2}\s*[:.]\s*\d{2}\b"),
    re.compile(r"(?iu)\b(?:в|на|к)\s*\d{1,2}\s*[:.]\s*\d{2}\b"),
    re.compile(r"(?iu)\b(?:в|на|к)\s*\d{1,2}(?:\s*час\w*)?(?:\s*(?:утра|дня|вечера|ночи))?\b"),
    re.compile(r"(?iu)\bна\s+(?:полтора\s+часа|полчаса|(?:один\s+)?час|\d+(?:[.,]\d+)?\s*(?:час\w*|ч|мин\w*|м))\b"),
    re.compile(r"(?iu)\b\d{1,2}\.\d{1,2}(?:\.\d{4})?\b"),
)
_PRIMARY_CLAUSE_SPLIT_RE = re.compile(r"(?:(?<!\d)|(?<=:\d{2}))\.(?!\d)|[!?\n;]+")


def _extract_time_range(raw: str) -> Optional[tuple[str, str, int]]:
    m = _TIME_RANGE_RE.search(raw or "")
    if not m:
        return None
    h1, m1, h2, m2 = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    if h1 > 23 or m1 > 59 or h2 > 23 or m2 > 59:
        return None
    s_min = h1 * 60 + m1
    e_min = h2 * 60 + m2
    if e_min <= s_min:
        return None
    return f"{h1:02d}:{m1:02d}", f"{h2:02d}:{m2:02d}", max(15, min(720, e_min - s_min))


def _extract_duration_minutes(raw: str, default: int = 60) -> int:
    rng = _extract_time_range(raw)
    if rng is not None:
        return rng[2]
    txt = (raw or "").lower()
    if _DUR_15H_RE.search(txt):
        return 90
    if _DUR_HALF_H_RE.search(txt):
        return 30
    m_hr = _DUR_HOURS_RE.search(txt)
    if m_hr:
        val = float(m_hr.group(1).replace(",", "."))
        return max(15, min(720, int(round(val * 60))))
    if _DUR_ONE_HOUR_RE.search(txt):
        return 60
    m_min = _DUR_MIN_RE.search(txt)
    if m_min:
        return max(15, min(720, int(m_min.group(1))))
    return max(15, min(720, int(default or 60)))


def _clean_calendar_event_title(raw: str, resolved_time: Optional[str]) -> str:
    txt = (raw or "").strip()
    for pat in _CAL_EVENT_STRIP_RES:
        txt = pat.sub(" ", txt)
    if resolved_time:
        txt = txt.replace(resolved_time, " ")
    return _capitalize_first(txt) or "Событие"


def _try_split_compound_clauses(piece: str) -> list[str]:
    clauses: list[str] = []
    for sub in _SECONDARY_SPLIT_RE.split(piece):
        for part in _AND_ACTION_SPLIT_RE.split(sub):
            clean = part.strip(" ,")
            if clean:
                clauses.append(clean)
    return clauses


def _split_clauses(raw_text: str) -> list[str]:
    text = (raw_text or "").strip()
    if not text:
        return []
    clauses: list[str] = []
    for chunk in _PRIMARY_CLAUSE_SPLIT_RE.split(text):
        piece = chunk.strip(" ,")
        if piece:
            clauses.extend(_try_split_compound_clauses(piece))
    return clauses


def _guardrail_kind_override(item: ParsedInboxItem, quote: str, kind: str) -> str:
    """Переопределить ложные задачи/напоминания/дневник в идеи, профиль или срок годности."""
    if kind in {"diary", "task", "query"}:
        prof_hit = _extract_profile_update_item(quote)
        if prof_hit is not None:
            item.category = prof_hit.category
            item.schedule = prof_hit.schedule
            item.title = prof_hit.title
            return "profile_update"
        slot_hits = _extract_pulse_slot_toggle_items(quote)
        if slot_hits:
            item.category = slot_hits[0].category
            item.title = slot_hits[0].title
            return "pulse_slot_toggle"
    if (
        kind not in {"shopping_remove", "expense"}
        and (
            _IDEA_GUARDRAIL_RE.search(quote)
            or (
                kind == "task"
                and _LONG_HORIZON_IDEA_RE.search(quote)
                and not _IMMEDIATE_TASK_TIME_RE.search(quote)
            )
        )
        and not _REMINDER_TRIGGER_RE.search(quote)
    ):
        if not item.title or item.title == quote:
            item.title = _clean_idea_title(quote)
        return "idea"
    if (
        kind in {"task", "reminder"}
        and _DIARY_FEELING_RE.search(quote)
        and not _EXPLICIT_OBLIGATION_RE.search(quote)
    ):
        return "diary"
    if (
        kind == "task"
        and _STATUS_UPDATE_TASK_GUARD_RE.search(quote)
        and not _EXPLICIT_OBLIGATION_RE.search(quote)
        and not _TASK_TRIGGER_RE.search(quote)
    ):
        return "diary"
    return kind


def _guardrail_shopping_item(item: ParsedInboxItem, quote: str) -> None:
    qty, unit = _extract_shopping_qty_unit(quote)
    if item.quantity == 1.0 and qty != 1.0:
        item.quantity = qty
    if item.unit == "шт" and unit != "шт":
        item.unit = unit
    if any(w in (item.title or "").lower() for w in ("закончил", "кончил", "дома", "купить")):
        item.title = _clean_shopping_title(item.title or quote)
    else:
        item.title = _capitalize_first(item.title or _clean_shopping_title(quote))


def _guardrail_shopping_remove_item(item: ParsedInboxItem, quote: str) -> None:
    raw_title = item.title or quote
    if any(w in raw_title.lower() for w in ("убер", "удал", "покуп", "нашл", "нашёл", "надо", "нужно")):
        item.title = _clean_shopping_remove_title(raw_title)
    else:
        item.title = _capitalize_first(raw_title or _clean_shopping_remove_title(quote))


def _guardrail_expense_item(item: ParsedInboxItem, quote: str) -> None:
    amt, cat, exp_title = _extract_expense_details(quote)
    if item.amount <= 0 and amt > 0:
        item.amount = amt
    item.category = (item.category or cat or "другое").strip().lower()
    if not item.title or item.title.lower() == quote.lower():
        item.title = _capitalize_first(item.category) if item.category != "другое" else exp_title
    else:
        item.title = _capitalize_first(item.title)


_PULSE_SLOT_TITLES_RU: dict[str, str] = {
    "wake": "Подъём",
    "breakfast": "Завтрак",
    "lunch": "Обед",
    "dinner": "Ужин",
    "water": "Стакан воды",
    "teeth": "Чистка зубов",
    "bedtime": "Отбой",
}

_WAKE_COMPOUND_RE = re.compile(r"(?iu)\b(?:встал[аи]?|проснул(?:ся|ась))\b")

_PULSE_COMPOUND_RULES = (
    (_WAKE_COMPOUND_RE, "wake", "Подъём"),
    (re.compile(r"(?iu)\bпозавтракал[аи]?\b"), "breakfast", "Завтрак"),
    (re.compile(r"(?iu)\bпообедал[аи]?\b"), "lunch", "Обед"),
    (re.compile(r"(?iu)\bпоужинал[аи]?\b"), "dinner", "Ужин"),
    (re.compile(r"(?iu)\b(?:выпил[аи]?|попил[аи]?)\s+(?:стакан\s+)?вод\w*\b"), "water", "Стакан воды"),
    (re.compile(r"(?iu)\bпочистил[аи]?\s+зуб\w*\b"), "teeth", "Чистка зубов"),
    (re.compile(r"(?iu)\b(?:убрал[аи]?\s+(?:телефон|мобил\w*)|ложусь(?:\s+спать)?|иду\s+спать)\b"), "bedtime", "Отбой"),
)


def _guardrail_pulse_log_item(item: ParsedInboxItem, quote: str) -> str:
    is_bare_pulse = any(pat.search(quote) for pat, _, _ in _PULSE_LOG_RULES)
    if not is_bare_pulse and _MEAL_LOG_EXPLICIT_RE.search(quote):
        item.category = ""
        item.title = _capitalize_first(quote)
        return "meal_log"
    slot = (item.category or "").strip().lower()
    if slot not in {"wake", "breakfast", "lunch", "dinner", "water", "teeth", "bedtime"}:
        slot = "lunch"
        for pat, slot_key, _ in _PULSE_LOG_RULES:
            if pat.search(quote):
                slot = slot_key
                break
    if slot == "wake" and "завтрак" in f"{item.title} {quote}".lower() and not _WAKE_COMPOUND_RE.search(quote):
        slot = "breakfast"
    item.category = slot
    raw_t = (item.title or "").strip()
    low_t = raw_t.lower()
    if not raw_t or low_t in _PULSE_SLOT_TITLES_RU or low_t in {"приём пищи", "прием пищи"}:
        item.title = _PULSE_SLOT_TITLES_RU.get(slot, "Приём пищи")
    else:
        item.title = _capitalize_first(raw_t)
    return "pulse_log"


def _guardrail_single_item(
    item: ParsedInboxItem,
    *,
    now_utc: datetime.datetime,
    tz_str: str,
    date_hint: str = "",
    time_hint: str = "",
) -> ParsedInboxItem:
    quote = (item.source_quote or item.title or "").strip()
    kind = item.kind if item.kind in VALID_KINDS else "diary"
    kind = _guardrail_kind_override(item, quote, kind)

    if kind == "shopping":
        _guardrail_shopping_item(item, quote)
    elif kind == "shopping_remove":
        _guardrail_shopping_remove_item(item, quote)
    elif kind == "expense":
        _guardrail_expense_item(item, quote)
    elif kind == "reminder":
        schedule = resolve_temporal_expression(
            date_hint=date_hint,
            time_hint=time_hint,
            raw_fragment=quote,
            now_utc=now_utc,
            tz_str=tz_str,
        )
        item.schedule = schedule
        base_title = quote if (not item.title or "напомн" in item.title.lower()) else item.title
        item.title = _clean_reminder_title(base_title, schedule.resolved_time)
    elif kind == "calendar_event":
        rng = _extract_time_range(quote)
        eff_time_hint = rng[0] if rng else time_hint
        schedule = resolve_temporal_expression(
            date_hint=date_hint,
            time_hint=eff_time_hint,
            raw_fragment=quote,
            now_utc=now_utc,
            tz_str=tz_str,
        )
        item.schedule = schedule
        item.duration_minutes = _extract_duration_minutes(quote, item.duration_minutes or 60)
        raw_t = (item.title or "").strip()
        if not raw_t or "календар" in raw_t.lower() or raw_t.lower() == quote.lower():
            item.title = _clean_calendar_event_title(quote, schedule.resolved_time)
        else:
            item.title = _clean_calendar_event_title(raw_t, schedule.resolved_time)
    elif kind in {"pantry_add", "pantry_remove"}:
        item.title = _capitalize_first(_nominative_shopping_phrase(item.title or quote))
    elif kind == "pantry_expiry":
        exp_hit = _extract_pantry_expiry(quote, now_utc, tz_str)
        if exp_hit is not None:
            if not item.title or item.title == quote:
                item.title = exp_hit.title
            else:
                item.title = _capitalize_first(_nominative_shopping_phrase(item.title))
            item.schedule = exp_hit.schedule
        else:
            if date_hint:
                sched = resolve_temporal_expression(
                    date_hint=date_hint,
                    time_hint="",
                    raw_fragment=quote,
                    now_utc=now_utc,
                    tz_str=tz_str,
                )
                item.schedule = sched
            item.title = _clean_expiry_product_title(item.title or quote) or _capitalize_first(item.title or quote)
    elif kind == "profile_update":
        prof_hit = _extract_profile_update_item(quote)
        if prof_hit is not None:
            if not item.category:
                item.category = prof_hit.category
            if item.schedule is None:
                item.schedule = prof_hit.schedule
            item.title = prof_hit.title
        elif item.category.startswith("meal_time:") and not (item.schedule and item.schedule.resolved_time):
            hhmm = _normalize_flexible_hhmm(time_hint) or _normalize_flexible_hhmm(quote)
            if hhmm:
                item.schedule = ResolvedSchedule(resolved_date=None, resolved_time=hhmm, is_ambiguous=False)
    elif kind == "pulse_slot_toggle":
        slot_hits = _extract_pulse_slot_toggle_items(quote)
        if slot_hits and item.category not in {"breakfast", "lunch", "dinner"}:
            item.category = slot_hits[0].category
            item.title = slot_hits[0].title
    elif kind == "pulse_log":
        kind = _guardrail_pulse_log_item(item, quote)
    elif kind in {"shift_bedtime", "shift_wake"}:
        hhmm = _extract_bedtime_hhmm(time_hint) or _extract_bedtime_hhmm(quote)
        item.schedule = ResolvedSchedule(
            resolved_date=None,
            resolved_time=hhmm,
            is_ambiguous=(hhmm is None),
        )
        if kind == "shift_bedtime":
            item.title = f"Сдвинуть отбой на {hhmm}" if hhmm else _capitalize_first(item.title or quote)
        else:
            if "без будильник" in quote.lower():
                item.category = "no_alarm"
            item.title = f"Подъём в {hhmm}" if hhmm else _capitalize_first(item.title or quote)
    elif kind == "task_delete":
        raw_td = _extract_task_delete_query(quote) or (item.title or quote).strip(" ,.?!\"'«»")
        item.title = _capitalize_first(raw_td) or _capitalize_first(quote)
    elif kind == "reminder_delete":
        m_rd = _REMINDER_DELETE_RE.search(quote)
        raw_rd = (m_rd.group(1) if m_rd else item.title or quote).strip(" ,.?!\"'«»")
        item.title = _capitalize_first(raw_rd) or _capitalize_first(quote)
    elif kind == "task":
        item.title = _capitalize_first(item.title or quote)
        if date_hint or _RELATIVE_DATE_MARKER_RE.search(quote.lower()):
            item.schedule = resolve_temporal_expression(
                date_hint=date_hint,
                time_hint=time_hint,
                raw_fragment=quote,
                now_utc=now_utc,
                tz_str=tz_str,
            )
    else:
        item.title = _capitalize_first(item.title or quote)

    item.kind = kind
    item.source_quote = quote
    return item


def _apply_guardrails(
    item: ParsedInboxItem,
    *,
    now_utc: datetime.datetime,
    tz_str: str,
    date_hint: str = "",
    time_hint: str = "",
) -> ParsedInboxItem:
    return _guardrail_single_item(
        item,
        now_utc=now_utc,
        tz_str=tz_str,
        date_hint=date_hint,
        time_hint=time_hint,
    )


def _dedupe_items(items: list[ParsedInboxItem]) -> list[ParsedInboxItem]:
    seen: set[tuple[str, str]] = set()
    out: list[ParsedInboxItem] = []
    for it in items:
        key = (it.kind, _MULTISPACE_RE.sub(" ", (it.title or "").strip().lower()))
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out


def _classify_control_clause(
    clause: str,
    now_utc: datetime.datetime,
    tz_str: str,
) -> Optional[list[ParsedInboxItem]]:
    if _ROLLOVER_RE.search(clause):
        return [
            _apply_guardrails(
                ParsedInboxItem(
                    kind="rollover_tasks",
                    title="Перенести незавершённые дела на завтра",
                    source_quote=clause,
                ),
                now_utc=now_utc,
                tz_str=tz_str,
            )
        ]

    m_shift = _SHIFT_BEDTIME_RE.search(clause)
    if m_shift:
        t_raw = next((g for g in m_shift.groups() if g), "")
        hhmm = _extract_bedtime_hhmm(t_raw)
        return [
            _apply_guardrails(
                ParsedInboxItem(
                    kind="shift_bedtime",
                    title=f"Сдвинуть отбой на {hhmm}" if hhmm else clause,
                    source_quote=clause,
                ),
                now_utc=now_utc,
                tz_str=tz_str,
                time_hint=hhmm or "",
            )
        ]

    m_wake_shift = _SHIFT_WAKE_RE.search(clause)
    if m_wake_shift:
        t_raw = next((g for g in (m_wake_shift.groups() or ()) if g), "")
        hhmm = _extract_bedtime_hhmm(t_raw) if t_raw else None
        return [
            _apply_guardrails(
                ParsedInboxItem(
                    kind="shift_wake",
                    title=f"Подъём в {hhmm}" if hhmm else clause,
                    source_quote=clause,
                ),
                now_utc=now_utc,
                tz_str=tz_str,
                time_hint=hhmm or "",
            )
        ]

    q_del = _extract_task_delete_query(clause)
    if q_del:
        return [
            _apply_guardrails(
                ParsedInboxItem(kind="task_delete", title=q_del, source_quote=clause),
                now_utc=now_utc,
                tz_str=tz_str,
            )
        ]

    m_rdel = _REMINDER_DELETE_RE.search(clause)
    if m_rdel:
        return [
            _apply_guardrails(
                ParsedInboxItem(kind="reminder_delete", title=m_rdel.group(1).strip(), source_quote=clause),
                now_utc=now_utc,
                tz_str=tz_str,
            )
        ]

    slot_toggles = _extract_pulse_slot_toggle_items(clause)
    if slot_toggles:
        return [
            _apply_guardrails(it, now_utc=now_utc, tz_str=tz_str)
            for it in slot_toggles
        ]

    if not _PULSE_NEG_RE.search(clause):
        # Сначала проверяем сложную фразу (напр. «проснулся и позавтракал») без конкретных блюд
        if not _MEAL_LOG_EXPLICIT_RE.search(clause):
            compound_hits: list[ParsedInboxItem] = []
            seen_slots: set[str] = set()
            for pat, slot_key, slot_label in _PULSE_COMPOUND_RULES:
                if pat.search(clause) and slot_key not in seen_slots:
                    seen_slots.add(slot_key)
                    compound_hits.append(
                        _apply_guardrails(
                            ParsedInboxItem(
                                kind="pulse_log",
                                title=slot_label,
                                source_quote=clause,
                                category=slot_key,
                            ),
                            now_utc=now_utc,
                            tz_str=tz_str,
                        )
                    )
            if len(compound_hits) >= 2:
                return compound_hits
        for pat, slot_key, slot_label in _PULSE_LOG_RULES:
            if pat.search(clause):
                return [
                    _apply_guardrails(
                        ParsedInboxItem(
                            kind="pulse_log",
                            title=slot_label,
                            source_quote=clause,
                            category=slot_key,
                        ),
                        now_utc=now_utc,
                        tz_str=tz_str,
                    )
                ]
    return None


def _classify_single_clause(
    clause: str,
    now_utc: datetime.datetime,
    tz_str: str,
) -> list[ParsedInboxItem]:
    ctrl_items = _classify_control_clause(clause, now_utc, tz_str)
    if ctrl_items is not None:
        return ctrl_items

    prof_item = _extract_profile_update_item(clause)
    if prof_item is not None:
        return [_apply_guardrails(prof_item, now_utc=now_utc, tz_str=tz_str)]

    exp_item = _extract_pantry_expiry(clause, now_utc, tz_str)
    if exp_item is not None:
        return [_apply_guardrails(exp_item, now_utc=now_utc, tz_str=tz_str)]

    if _CALENDAR_EVENT_TRIGGER_RE.search(clause) or (
        _IMPLICIT_APPT_DATE_RE.search(clause)
        and not _IMPLICIT_APPT_EXCLUDE_RE.search(clause)
        and not _REMINDER_TRIGGER_RE.search(clause)
    ):
        rng = _extract_time_range(clause)
        schedule = resolve_temporal_expression(
            date_hint="",
            time_hint=(rng[0] if rng else ""),
            raw_fragment=clause,
            now_utc=now_utc,
            tz_str=tz_str,
        )
        item = ParsedInboxItem(
            kind="calendar_event",
            title=_clean_calendar_event_title(clause, schedule.resolved_time),
            source_quote=clause,
            schedule=schedule,
            duration_minutes=_extract_duration_minutes(clause, 60),
        )
    elif _REMINDER_TRIGGER_RE.search(clause):
        schedule = resolve_temporal_expression(
            date_hint="",
            time_hint="",
            raw_fragment=clause,
            now_utc=now_utc,
            tz_str=tz_str,
        )
        item = ParsedInboxItem(
            kind="reminder",
            title=_clean_reminder_title(clause, schedule.resolved_time),
            source_quote=clause,
            schedule=schedule,
        )
    elif _IDEA_GUARDRAIL_RE.search(clause):
        item = ParsedInboxItem(kind="idea", title=_clean_idea_title(clause), source_quote=clause)
    elif _SHOPPING_REMOVE_RE.search(clause):
        item = ParsedInboxItem(
            kind="shopping_remove", title=_clean_shopping_remove_title(clause), source_quote=clause
        )
    elif _EXPENSE_TRIGGER_RE.search(clause):
        amt, cat, exp_title = _extract_expense_details(clause)
        if amt > 0:
            item = ParsedInboxItem(
                kind="expense", title=exp_title, source_quote=clause, amount=amt, category=cat
            )
        else:
            item = ParsedInboxItem(kind="diary", title=_capitalize_first(clause), source_quote=clause)
    elif _WORKOUT_LOG_RE.search(clause):
        item = ParsedInboxItem(kind="workout_log", title=_capitalize_first(clause), source_quote=clause)
    elif _WEIGHT_LOG_RE.search(clause):
        item = ParsedInboxItem(kind="weight_log", title=_capitalize_first(clause), source_quote=clause)
    elif _SHOPPING_TRIGGER_RE.search(clause):
        split_titles = _split_shopping_items(clause)
        if len(split_titles) > 1:
            return [
                _apply_guardrails(
                    ParsedInboxItem(
                        kind="shopping", title=st, source_quote=clause, quantity=1.0, unit="шт"
                    ),
                    now_utc=now_utc,
                    tz_str=tz_str,
                )
                for st in split_titles
            ]
        qty, unit = _extract_shopping_qty_unit(clause)
        item = ParsedInboxItem(
            kind="shopping",
            title=_clean_shopping_title(clause),
            source_quote=clause,
            quantity=qty,
            unit=unit,
        )
    elif (m_pr := _PANTRY_REMOVE_RE.search(clause)) is not None:
        tail_pr = next((g for g in m_pr.groups() if g), "")
        products = _split_pantry_products(tail_pr)
        if products:
            return [
                _apply_guardrails(
                    ParsedInboxItem(kind="pantry_remove", title=prod, source_quote=clause),
                    now_utc=now_utc,
                    tz_str=tz_str,
                )
                for prod in products
            ]
        item = ParsedInboxItem(kind="diary", title=_capitalize_first(clause), source_quote=clause)
    elif _MEAL_LOG_EXPLICIT_RE.search(clause):
        item = ParsedInboxItem(kind="meal_log", title=_capitalize_first(clause), source_quote=clause)
    elif (m_pa := _PANTRY_ADD_RE.search(clause)) is not None:
        tail_pa = next((g for g in m_pa.groups() if g), "")
        products_qty = _split_pantry_products_with_qty(tail_pa)
        if products_qty:
            return [
                _apply_guardrails(
                    ParsedInboxItem(
                        kind="pantry_add",
                        title=prod,
                        source_quote=clause,
                        quantity=qty,
                        unit=unit,
                    ),
                    now_utc=now_utc,
                    tz_str=tz_str,
                )
                for prod, qty, unit in products_qty
            ]
        item = ParsedInboxItem(kind="diary", title=_capitalize_first(clause), source_quote=clause)
    elif _DONE_TRIGGER_RE.search(clause) and not _DIARY_FEELING_RE.search(clause):
        item = ParsedInboxItem(kind="done", title=_capitalize_first(clause), source_quote=clause)
    elif (_DIARY_FEELING_RE.search(clause) or _SUPPORT_TRIGGER_RE.search(clause)) and not _EXPLICIT_OBLIGATION_RE.search(clause):
        item = ParsedInboxItem(kind="diary", title=_capitalize_first(clause), source_quote=clause)
    elif _TASK_TRIGGER_RE.search(clause) or _TASK_ACTION_START_RE.match(clause):
        if _LONG_HORIZON_IDEA_RE.search(clause) and not _IMMEDIATE_TASK_TIME_RE.search(clause):
            item = ParsedInboxItem(
                kind="idea",
                title=_clean_task_title(clause) or _clean_idea_title(clause),
                source_quote=clause,
            )
        else:
            item = ParsedInboxItem(kind="task", title=_clean_task_title(clause), source_quote=clause)
    else:
        item = ParsedInboxItem(kind="diary", title=_capitalize_first(clause), source_quote=clause)

    return [_apply_guardrails(item, now_utc=now_utc, tz_str=tz_str)]


_FULL_EXPIRY_MIXED_ACTION_RE = re.compile(
    r"(?iu)(?:\bнапомн\w*|\bв\s+календар\w*|\bпотратил\w*|\bкупил[аи]?\b|\bзадач\w*\b)"
)


def parse_inbox_fallback(
    raw_text: str,
    now_utc: datetime.datetime,
    tz_str: str,
) -> list[ParsedInboxItem]:
    """Детерминированный разбор смешанного сообщения без обращения к LLM."""
    raw_clean = (raw_text or "").strip()
    if raw_clean and not _FULL_EXPIRY_MIXED_ACTION_RE.search(raw_clean):
        if _EXPIRY_PROD_MARKER_RE.search(raw_clean) or _EXPIRY_UNTIL_MARKER_RE.search(raw_clean):
            full_exp = _extract_pantry_expiry(raw_clean, now_utc, tz_str)
            if full_exp is not None:
                return [_apply_guardrails(full_exp, now_utc=now_utc, tz_str=tz_str)]

    clauses = _split_clauses(raw_clean)
    if not clauses:
        return []

    # Склеиваем короткий заголовок смены планов ("планы у меня сменились") со следующей клаузой ("пиво не берем")
    # а также дату производства ("лаваш сделан 23, 11") со следующей клаузой срока ("3 дня")
    merged_clauses: list[str] = []
    idx = 0
    while idx < len(clauses):
        cur_c = clauses[idx]
        if (
            idx + 1 < len(clauses)
            and _PLAN_CHANGE_HEAD_RE.search(cur_c)
            and not _extract_task_delete_query(cur_c)
        ):
            merged_clauses.append(f"{cur_c}, {clauses[idx + 1]}")
            idx += 2
            continue
        if (
            idx + 1 < len(clauses)
            and _EXPIRY_PROD_MARKER_RE.search(cur_c)
            and _extract_shelf_life_days(cur_c) is None
            and _extract_shelf_life_days(clauses[idx + 1]) is not None
            and not _FULL_EXPIRY_MIXED_ACTION_RE.search(clauses[idx + 1])
        ):
            merged_clauses.append(f"{cur_c}, {clauses[idx + 1]}")
            idx += 2
            continue
        merged_clauses.append(cur_c)
        idx += 1

    items: list[ParsedInboxItem] = []
    for clause in merged_clauses:
        items.extend(_classify_single_clause(clause, now_utc, tz_str))
    return _dedupe_items(items)


_CHAT_REPLY_BY_PHRASE = {
    "привет": "Привет! Как ты сегодня? Расскажи, как проходит день — или просто поболтаем.",
    "ку": "Привет! Как ты? Я рядом.",
    "здарова": "Привет! Как день идёт?",
    "прив": "Привет! Как настроение сегодня?",
    "хелло": "Привет! Я рядом — как сам?",
    "приветик": "Привет! Как ты сегодня?",
    "хай": "Привет! Как проходит день?",
    "здравствуй": "Здравствуй! Как ты себя чувствуешь сегодня?",
    "здравствуйте": "Здравствуйте! Рада быть на связи. Как проходит день?",
    "хэллоу": "Привет! Как ты сегодня?",
    "хеллоу": "Привет! Как ты сегодня?",
    "доброе утро": "Доброе утро! Как спалось? Есть силы на сегодня или хочется мягкий старт?",
    "с добрым утром": "Доброе утро! Как спалось?",
    "добрый день": "Добрый день! Как проходит середина дня?",
    "добрый вечер": "Добрый вечер! Как прошёл день — удалось хоть немного выдохнуть?",
    "спокойной ночи": "Спокойной ночи! Пусть голова отдохнёт. Я рядом, если мысли не отпускают.",
    "спасибо": "Пожалуйста! Рада, что смогла помочь.",
    "спс": "Всегда пожалуйста! Я рядом.",
    "благодарю": "На здоровье! Обращайся в любой момент.",
    "спасибо большое": "Пожалуйста! Мне правда приятно быть полезной.",
    "огромное спасибо": "Пожалуйста! Всегда рада поддержать.",
    "большое спасибо": "Пожалуйста! Я рядом, если что понадобится.",
    "спасибо за совет": "Пожалуйста! Расскажи потом, как сработало.",
    "ок": "Хорошо, я рядом.",
    "окей": "Хорошо, я рядом.",
    "оки": "Договорились, я рядом.",
    "ага": "Ага, слышу тебя!",
    "угу": "Угу, я рядом!",
    "да": "Поняла тебя.",
    "конечно": "Хорошо, я рядом.",
    "именно": "Вот и договорились!",
    "понял": "Хорошо, я на связи.",
    "поняла": "Хорошо, я на связи.",
    "хорошо": "Хорошо, я рядом.",
    "ладно": "Ладно, договорились.",
    "ясно": "Поняла, я рядом.",
}

_QUERY_TODAY_RE = re.compile(
    r"(?iu)^(?:а\s+)?(?:покажи\s+|подскажи\s+|скажи\s+)?"
    r"(?:что\s+(?:у\s+меня\s+)?на\s+сегодня|"
    r"(?:какие\s+|какой\s+)?план(?:ы)?\s+на\s+сегодня|"
    r"что\s+запланировано\s+на\s+сегодня|"
    r"что\s+по\s+плану\s+на\s+сегодня|"
    r"какие\s+дела\s+на\s+сегодня)\b"
)

_QUERY_SHOPPING_RE = re.compile(
    r"(?iu)^(?:а\s+)?(?:покажи\s+|подскажи\s+|скажи\s+)?"
    r"(?:какие\s+(?:у\s+меня\s+)?покупки|"
    r"что\s+(?:мне\s+|нам\s+)?(?:надо\s+|нужно\s+)?купить|"
    r"список\s+покупок|"
    r"что\s+(?:есть\s+)?в\s+покупках)\b"
)

_QUERY_FOOD_RE = re.compile(
    r"(?iu)^(?:а\s+)?(?:покажи\s+|подскажи\s+|скажи\s+)?"
    r"(?:что\s+(?:бы\s+|можно\s+)?(?:приготовить|сготовить|поесть|покушать)|"
    r"что\s+(?:у\s+нас\s+)?на\s+(?:ужин|обед|завтрак))\b"
)

_COOKING_QUESTION_RE = re.compile(
    r"(?iu)(?:\b(?:замач\w*|замоч\w*|консервирован\w*|вар[ие]т\w*|сварить|тушить|жарить|печь|духовк\w*|"
    r"сколько\s+(?:минут|времени|варить|готовить|держать)|"
    r"как\s+(?:понять|готовить|варить|заменять|заменить)|"
    r"какая\s+(?:фасоль|чечевица|крупа|мука)|"
    r"(?:можно|надо|нужно)\s+(?:ли\s+)?(?:замачивать|замочить|заменить|добавить|пропустить))\b)"
)

_QUERY_DIARY_RE = re.compile(
    r"(?iu)(?:что\s+я\s+(?:писал[аи]?|говорил[аи]?|записывал[аи]?|отмечал[аи]?)\s+(?:про|о|об)\s+(.+)|"
    r"(?:найди|поищи|покажи)\s+в\s+дневнике(?:\s+(?:про|о|об))?\s*(.*)|"
    r"что\s+было\s+(?:в\s+дневнике\s+)?(?:про|о|об)\s+(.+))"
)

_QUERY_KARMA_RE = re.compile(
    r"(?iu)^(?:а\s+)?(?:покажи\s+|скажи\s+|подскажи\s+)?"
    r"(?:какая\s+(?:у\s+меня\s+)?карма|моя\s+карма|карма|мой\s+режим\s*(?:и\s+карма)?|"
    r"статус\s+карм\w*|сколько\s+(?:у\s+меня\s+)?карм\w*)\b"
)

_QUERY_PANTRY_RE = re.compile(
    r"(?iu)^(?:а\s+)?(?:покажи\s+|скажи\s+|подскажи\s+)?"
    r"(?:что\s+(?:у\s+нас\s+|у\s+меня\s+)?в\s+(?:холодильник\w*|кладовк\w*)|"
    r"(?:покажи\s+)?(?:мой\s+)?холодильник|что\s+(?:у\s+меня\s+)?есть\s+дома(?:\s+из\s+еды)?)\b"
)

_QUERY_ADVICE_RE = re.compile(
    r"(?iu)^(?:а\s+)?(?:дай\s+совет\w*|посоветуй(?:\s+что-?нибудь|\s+что\s+делать)?|"
    r"что\s+мне\s+(?:сейчас\s+)?делать|не\s+знаю,?\s+(?:за\s+что\s+взяться|что\s+делать))\b"
)

_QUERY_KBJU_RE = re.compile(
    r"(?iu)^(?:а\s+)?(?:покажи\s+|подскажи\s+|скажи\s+|глянь\s+)?"
    r"(?:сколько\s+(?:у\s+меня\s+)?(?:осталось\s+)?(?:калорий|ккал|кбжу|белка|жиров|углеводов)(?:\s+осталось|\s+на\s+сегодня|\s+добрать)?|"
    r"(?:что\s+)?(?:мне\s+)?(?:можно\s+)?(?:добрать|поесть)\s+по\s+(?:кбжу|белку|калориям)|"
    r"(?:мой|мои)\s+(?:кбжу|калории)(?:\s+на\s+сегодня)?)\b"
)

_QUERY_WARDROBE_RE = re.compile(
    r"(?iu)(?:что\s+(?:мне\s+|бы\s+)?надеть|ч[её]\s+надеть|во\s+что\s+одеться|"
    r"(?:собери|подбери|покажи)\s+(?:мне\s+)?(?:образ|лук|комплект\s+одежды)|"
    r"(?:покажи\s+|что\s+(?:у\s+меня\s+)?в\s+)?(?:мо[её]м\s+)?гардероб\w*)"
)

_QUERY_VAULT_RE = re.compile(
    r"(?iu)(?:^где\s+(?:у\s+нас\s+|у\s+меня\s+)?леж(?:ит|ат)\b|"
    r"^куда\s+(?:я\s+)?(?:дел[аи]?|убрал[аи]?|положил[аи]?)\b|"
    r"(?:что|какие)\s+(?:у\s+нас\s+|у\s+меня\s+)?(?:есть\s+)?в\s+аптечк\w*|"
    r"(?:что\s+(?:у\s+нас\s+)?есть|какие\s+таблетки)\s+от\s+(?:голов\w*|горл\w*|живот\w*|температур\w*|аллерги\w*|бол\w*)|"
    r"^что\s+подарить\b|^подар(?:ок|ки)\s+(?:для|папе|маме|жене|мужу|другу|подруге)\b|"
    r"куда\s+(?:бы\s+)?сходить\s+вдво[её]м|"
    r"^(?:покажи\s+)?(?:мои\s+)?анализ\w*\b|"
    r"^(?:какая\s+|когда\s+)?(?:гаранти\w*|подписк\w*|автопродлен\w*|поверк\w*\s+сч[её]тчик\w*))"
)

_QUERY_AGENT_RE = re.compile(
    r"(?iu)(?:\b(?:личный|мой)\s+агент\b|\bагент\s+дня\b|^\s*агент[\s,:]|"
    r"\b(?:что|чем)\s+(?:мне\s+)?сейчас\s+(?:нужно\s+|надо\s+)?(?:делать|заняться)\b|"
    r"\bкакой\s+(?:у\s+меня\s+)?сейчас\s+(?:блок|план)\b|"
    r"\b(?:составь|покажи|собери|распиши|пересобер[иь]|пересобрать|обнов[иь]|перепланируй)\s+(?:мне\s+)?(?:расписан\w*|план\b(?:\s+на\s+(?:остаток\s+дня|день|сегодня))?)\b|"
    r"\bпомоги\s+вкатиться\b)"
)
_AGENT_ADJUST_TRIGGER_RE = re.compile(
    r"(?iu)(?:(?:сдвин\w*|перенес\w*)\s+(?:всё|все|график|блоки|расписан\w*|остаток\w*).*\bна\s+(?:полчаса|час|\d+)\b|"
    r"\bсегодня\s+без\s+(?:трениров\w*|спорт\w*|уборк\w*|готовк\w*)\b|"
    r"(?:замен\w*|убер\w*|выкин\w*)\s+(?:трениров\w*|спорт\w*|уборк\w*|хобби|досуг\w*).*?\bна\s+отдых\w*|"
    r"(?:постав[иь]|добав[иь]|встав[иь])\s+в\s+(?:график|расписан\w*|агент\w*)\b.*\b(?:в|на)\s+\d{1,2}[:.]\d{2})"
)

_QUERY_CULTURE_RE = re.compile(
    r"(?iu)(?:культурн\w*\s+мероприяти\w*|афиш[ауе]|куда\s+(?:бы\s+)?сходить(?:\s+сегодня|\s+вечером|\s+на\s+выходных|\s+погулять)?(?!\s+вдво[её]м)|"
    r"какие\s+(?:выставк\w*|концерт\w*|спектакл\w*|лекци\w*)\s+(?:есть|идут)|"
    r"что\s+интересного\s+в\s+городе)"
)

_QUERY_MEAL_CHECK_THINK_RE = re.compile(
    r"(?iu)^(?:я\s+|а\s+)?(?:думаю|хочу|собираюсь|планирую)\s+"
    r"(?:сейчас\s+|вечером\s+|на\s+ночь\s+|на\s+ужин\s+|на\s+обед\s+)?"
    r"(?:съесть|выпить|заказать|взять(?:\s+поесть)?)\s+(.+)"
)

_QUERY_MEAL_CHECK_ASK_RE = re.compile(
    r"(?iu)^(?:а\s+)?(?:можно|стоит|норм|нормально|влезет|впишется)(?:\s+ли)?(?:\s+мне)?(?:\s+сейчас|\s+на\s+ночь|\s+на\s+ужин)?\s+"
    r"(?:съесть|выпить|заказать|взять)\s+(.+)"
)


_MEAL_CHECK_TAIL_STRIP_RE = re.compile(
    r"(?iu)(?:,?\s*(?:как\s+думаешь|стоит\s*(?:ли)?|норм\w*|можно\s*(?:ли)?|влезет\s*(?:ли)?|впишется\s*(?:ли)?|\?)+)+$"
)
_NON_WORD_SPACE_RE = re.compile(r"[^\w\s]+")
_TRAILING_PUNCT_RE = re.compile(r"[?!.,;:\s]+$")
_DIARY_QUERY_PUNCT_RE = re.compile(r"[?!.,;:\"'«»]+")


def _extract_meal_check_candidate(raw: str) -> Optional[str]:
    txt = (raw or "").strip()
    if not txt or _IDEA_GUARDRAIL_RE.search(txt):
        return None
    for pat in (_QUERY_MEAL_CHECK_THINK_RE, _QUERY_MEAL_CHECK_ASK_RE):
        m = pat.search(txt)
        if m:
            cand = _MEAL_CHECK_TAIL_STRIP_RE.sub("", m.group(1)).strip(" ,.?!\"'«»")
            if cand and len(cand) >= 2:
                return cand
    return None

_MORE_FOLLOWUP_RE = re.compile(
    r"(?iu)^(?:а\s+ещ[её]|ещ[её](?:\s+вариант\w*|\s+совет\w*)?|что\s+ещ[её]|"
    r"други[ех]\s+вариант\w*|другое|другой\s+совет|дальше|а\s+что\s+ещ[её]|"
    r"ещ[её]\s+что-?нибудь|ещ[её]\s+блюд\w*|покажи\s+ещ[её])$"
)

_FOOD_FILTER_FOLLOWUP_RE = re.compile(
    r"(?iu)^(?:без\s+\S+|побыстрее|быстрее|до\s+\d+\s*мин\w*)$"
)


_SHORTCUT_TTL_SEC = 20 * 60


def _is_turn_fresh_for_shortcut(
    turn: dict[str, Any],
    now_utc: Optional[datetime.datetime],
) -> bool:
    """Проверить, что ход диалога свежий (<= 20 мин) для быстрых food/recipe/yes/no шорткатов."""
    if now_utc is None:
        return True
    raw_ts = turn.get("ts")
    if raw_ts is None:
        return True
    ts_dt: Optional[datetime.datetime] = None
    if isinstance(raw_ts, datetime.datetime):
        ts_dt = raw_ts
    else:
        try:
            ts_dt = datetime.datetime.fromisoformat(str(raw_ts).strip().replace("Z", "+00:00"))
        except Exception:
            return True
    if ts_dt.tzinfo is None:
        ts_dt = ts_dt.replace(tzinfo=datetime.timezone.utc)
    else:
        ts_dt = ts_dt.astimezone(datetime.timezone.utc)
    now_norm = (
        now_utc.replace(tzinfo=datetime.timezone.utc)
        if now_utc.tzinfo is None
        else now_utc.astimezone(datetime.timezone.utc)
    )
    return (now_norm - ts_dt).total_seconds() <= _SHORTCUT_TTL_SEC


def _latest_assistant_query_type(
    recent_context: Optional[list[dict[str, Any]]],
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> Optional[str]:
    if not recent_context:
        return None
    for turn in reversed(recent_context):
        if turn.get("is_reply_context"):
            continue
        if turn.get("role") == "assistant":
            if not _is_turn_fresh_for_shortcut(turn, now_utc):
                return None
            meta = turn.get("meta") if isinstance(turn.get("meta"), dict) else {}
            qt = str(meta.get("query_type") or "").strip().lower()
            if qt in {"food", "shopping", "today", "calendar", "diary", "karma", "pantry", "advice"}:
                return qt
            return None
    return None


def _format_recent_context(recent_context: Optional[list[dict[str, Any]]]) -> str:
    if not recent_context:
        return ""
    lines = ["Недавний контекст диалога:"]
    for turn in recent_context[-4:]:
        if turn.get("is_reply_context"):
            role = "Сообщение HiDL, на которое отвечает пользователь"
            max_len = 400
        else:
            role = "Пользователь" if turn.get("role") == "user" else "HiDL"
            max_len = 180
        txt = _MULTISPACE_RE.sub(" ", str(turn.get("text") or "").strip())
        if not txt:
            continue
        if len(txt) > max_len:
            txt = txt[: max_len - 3] + "..."
        lines.append(f"- {role}: {txt}")
    return "\n".join(lines) if len(lines) > 1 else ""


_GRATITUDE_NORMS: frozenset[str] = frozenset(
    {
        "спасибо",
        "спс",
        "благодарю",
        "спасибо большое",
        "огромное спасибо",
        "большое спасибо",
        "спасибо за совет",
    }
)
_AFFIRMATIVE_FOLLOWUP_NORMS: frozenset[str] = frozenset(
    {
        "да",
        "конечно",
        "именно",
        "ага",
        "ага да",
        "да конечно",
        "да именно",
        "угу",
        "беру",
        "ок",
        "окей",
        "оки",
        "хорошо",
        "ладно",
        "давай",
        "согласен",
        "согласна",
        "подтверждаю",
        "точно",
        "верно",
        "абсолютно",
        "однозначно",
    }
)
_CHOICE_FOLLOWUP_RE = re.compile(
    r"(?iu)^(?:выбираю|беру|возьму|остановлюсь\s+на)\b(?:\s+.+)?$"
)
_NEGATIVE_FOLLOWUP_NORMS: frozenset[str] = frozenset(
    {
        "нет",
        "не",
        "неа",
        "нету",
        "не надо",
        "не нужно",
        "не стоит",
        "не хочу",
        "нет спасибо",
        "спасибо нет",
        "пока нет",
        "не сейчас",
    }
)
_OPEN_QUESTION_QT_SET: frozenset[str] = frozenset(
    {"food", "advice", "meal_check", "recipe_view", "agent", "wardrobe", "culture", "vault"}
)


def _normalize_chat_phrase(raw: str) -> str:
    norm = _NON_WORD_SPACE_RE.sub(" ", str(raw or "").lower().replace("ё", "е")).strip()
    return _MULTISPACE_RE.sub(" ", norm)


def _is_gratitude_chat(clean_text: str) -> bool:
    norm = _normalize_chat_phrase(clean_text)
    if not norm:
        return False
    return norm in _GRATITUDE_NORMS or norm.startswith("спасибо ") or norm.startswith("благодарю ")


def _is_affirmative_or_choice_followup(clean_text: str) -> bool:
    raw = str(clean_text or "").strip()
    if not raw or len(raw) > 80:
        return False
    norm = _normalize_chat_phrase(raw)
    if norm in _AFFIRMATIVE_FOLLOWUP_NORMS:
        return True
    return bool(_CHOICE_FOLLOWUP_RE.match(raw))


def _is_negative_followup(clean_text: str) -> bool:
    raw = str(clean_text or "").strip()
    if not raw or len(raw) > 60:
        return False
    norm = _normalize_chat_phrase(raw)
    return norm in _NEGATIVE_FOLLOWUP_NORMS


def _has_open_assistant_context(
    recent_context: Optional[list[dict[str, Any]]],
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> tuple[bool, str]:
    if not recent_context:
        return False, ""
    for turn in reversed(recent_context):
        if turn.get("role") != "assistant":
            continue
        if not turn.get("is_reply_context") and not _is_turn_fresh_for_shortcut(turn, now_utc):
            return False, ""
        meta = turn.get("meta") if isinstance(turn.get("meta"), dict) else {}
        qt = str(meta.get("query_type") or "").strip().lower()
        txt = str(turn.get("text") or "").strip()
        if qt in _OPEN_QUESTION_QT_SET:
            return True, qt
        if meta.get("open_question") or "?" in txt:
            eff_qt = qt if qt in VALID_QUERY_TYPES and qt != "none" else "advice"
            return True, eff_qt
        return False, ""
    return False, ""


def _match_deterministic_chat(clean_text: str) -> Optional[InboxParseResult]:
    """Быстрый разбор коротких приветствий и благодарностей без записи в дневник."""
    raw = (clean_text or "").strip()
    if not raw or len(raw) > 45:
        return None
    norm = _normalize_chat_phrase(raw)
    reply = _CHAT_REPLY_BY_PHRASE.get(norm)
    if reply is None and _is_gratitude_chat(raw):
        reply = "Пожалуйста! Рада, что смогла помочь."
    if reply is None:
        return None
    return InboxParseResult(
        items=[],
        used_llm=False,
        intent="chat",
        reply_text=reply,
        query_type="none",
    )


def _try_deterministic_intent(
    clean_text: str,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> Optional[InboxParseResult]:
    """Детерминированный роутинг приветствий, продолжений диалога и прямых вопросов."""
    raw = (clean_text or "").strip()
    if not raw:
        return None

    if _is_gratitude_chat(raw):
        chat_res = _match_deterministic_chat(raw)
        if chat_res is not None:
            return chat_res

    prev_qt = _latest_assistant_query_type(recent_context)
    has_open_ctx, open_qt = _has_open_assistant_context(recent_context)
    stripped_punct = _TRAILING_PUNCT_RE.sub("", raw).strip()
    if prev_qt and _MORE_FOLLOWUP_RE.fullmatch(stripped_punct):
        return InboxParseResult(
            items=[],
            used_llm=False,
            intent="query",
            query_type=prev_qt,
            query_term="more",
        )
    if prev_qt == "food" and _FOOD_FILTER_FOLLOWUP_RE.fullmatch(stripped_punct):
        return InboxParseResult(
            items=[],
            used_llm=False,
            intent="query",
            query_type="food",
            query_term=stripped_punct,
        )

    if has_open_ctx and _is_affirmative_or_choice_followup(raw):
        eff_qt = open_qt if open_qt in VALID_QUERY_TYPES and open_qt != "none" else "advice"
        return InboxParseResult(
            items=[],
            used_llm=False,
            intent="query",
            query_type=eff_qt,
            query_term=raw,
        )

    if has_open_ctx and _is_negative_followup(raw):
        return InboxParseResult(
            items=[],
            used_llm=False,
            intent="chat",
            reply_text="Хорошо, не буду! Если понадобится что-то другое — напиши.",
            query_type="none",
        )

    chat_res = _match_deterministic_chat(raw)
    if chat_res is not None:
        return chat_res

    is_food_query = bool(_QUERY_FOOD_RE.search(raw))
    is_cooking_q = bool(_COOKING_QUESTION_RE.search(raw))
    if not is_food_query and (
        is_cooking_q
        or (
            "?" in raw
            and prev_qt == "recipe_view"
            and not _TASK_TRIGGER_RE.search(raw)
            and not _SHOPPING_TRIGGER_RE.search(raw)
        )
    ):
        return InboxParseResult(items=[], used_llm=False, intent="query", query_type="advice", query_term=raw)

    if _AGENT_ADJUST_TRIGGER_RE.search(raw):
        return InboxParseResult(items=[], used_llm=False, intent="query", query_type="agent", query_term=raw)

    if len(_split_clauses(raw)) > 1:
        return None

    if _QUERY_CULTURE_RE.search(raw):
        return InboxParseResult(items=[], used_llm=False, intent="query", query_type="culture")
    if _QUERY_AGENT_RE.search(raw):
        return InboxParseResult(items=[], used_llm=False, intent="query", query_type="agent", query_term=raw)
    if _QUERY_CALENDAR_RE.search(raw):
        return InboxParseResult(items=[], used_llm=False, intent="query", query_type="calendar")
    if _QUERY_TODAY_RE.search(raw):
        return InboxParseResult(items=[], used_llm=False, intent="query", query_type="today")
    if _QUERY_KARMA_RE.search(raw):
        return InboxParseResult(items=[], used_llm=False, intent="query", query_type="karma")
    if _QUERY_PANTRY_RE.search(raw):
        return InboxParseResult(items=[], used_llm=False, intent="query", query_type="pantry")
    if _QUERY_WARDROBE_RE.search(raw):
        return InboxParseResult(items=[], used_llm=False, intent="query", query_type="wardrobe")
    if _QUERY_VAULT_RE.search(raw):
        return InboxParseResult(items=[], used_llm=False, intent="query", query_type="vault")
    meal_cand = _extract_meal_check_candidate(raw)
    if meal_cand:
        return InboxParseResult(items=[], used_llm=False, intent="query", query_type="meal_check", query_term=meal_cand)
    if _QUERY_KBJU_RE.search(raw):
        return InboxParseResult(items=[], used_llm=False, intent="query", query_type="kbju")
    if _QUERY_ADVICE_RE.search(raw):
        return InboxParseResult(items=[], used_llm=False, intent="query", query_type="advice", query_term=raw)
    if _QUERY_SHOPPING_RE.search(raw):
        return InboxParseResult(items=[], used_llm=False, intent="query", query_type="shopping")
    if is_cooking_q and not is_food_query:
        return InboxParseResult(items=[], used_llm=False, intent="query", query_type="advice", query_term=raw)
    if is_food_query:
        return InboxParseResult(items=[], used_llm=False, intent="query", query_type="food")
    if "?" in raw and prev_qt == "recipe_view":
        return InboxParseResult(items=[], used_llm=False, intent="query", query_type="advice", query_term=raw)
    m_diary = _QUERY_DIARY_RE.search(raw)
    if m_diary:
        term = next((g for g in m_diary.groups() if g and g.strip()), "") or ""
        term = _DIARY_QUERY_PUNCT_RE.sub(" ", term).strip()
        term = _MULTISPACE_RE.sub(" ", term)
        return InboxParseResult(
            items=[],
            used_llm=False,
            intent="query",
            query_type="diary",
            query_term=term,
        )
    return None


def parse_inbox_offline(
    clean_text: str,
    now_utc: datetime.datetime,
    tz_str: str,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> InboxParseResult:
    """Офлайн-разбор с поддержкой chat/query/support/capture без обращения к LLM."""
    det = _try_deterministic_intent(clean_text, recent_context=recent_context)
    if det is not None:
        return det

    items = parse_inbox_fallback(clean_text, now_utc, tz_str)
    if (
        items
        and all(it.kind == "diary" for it in items)
        and (_SUPPORT_TRIGGER_RE.search(clean_text) or is_sick_signal(clean_text))
        and not _EXPLICIT_OBLIGATION_RE.search(clean_text)
    ):
        return InboxParseResult(
            items=items,
            used_llm=False,
            intent="support",
            reply_text=(
                "Я рядом. Не обязательно справляться со всем сразу — сделай один спокойный вдох "
                "и дай себе немного бережности. Мысль я аккуратно сохранила."
            ),
        )
    return InboxParseResult(items=items, used_llm=False, intent="capture")


_KIND_ALIASES = {
    "задача": "task",
    "дело": "task",
    "напоминание": "reminder",
    "календарь": "calendar_event",
    "в календарь": "calendar_event",
    "событие": "calendar_event",
    "встреча": "calendar_event",
    "google calendar": "calendar_event",
    "покупка": "shopping",
    "покупки": "shopping",
    "список покупок": "shopping",
    "убрать из покупок": "shopping_remove",
    "удалить из покупок": "shopping_remove",
    "shopping_del": "shopping_remove",
    "в холодильник": "pantry_add",
    "холодильник": "pantry_add",
    "кладовка": "pantry_add",
    "убрать из холодильника": "pantry_remove",
    "срок годности": "pantry_expiry",
    "профиль": "profile_update",
    "активность": "profile_update",
    "слот пульса": "pulse_slot_toggle",
    "рецепт": "recipe_add",
    "recipe": "recipe_add",
    "съел": "meal_log",
    "еда": "meal_log",
    "кбжу": "meal_log",
    "приём пищи": "meal_log",
    "вес": "weight_log",
    "весы": "weight_log",
    "взвешивание": "weight_log",
    "тренировка": "workout_log",
    "спорт": "workout_log",
    "пульс": "pulse_log",
    "режим": "pulse_log",
    "перенос хвостов": "rollover_tasks",
    "перенести хвосты": "rollover_tasks",
    "сдвиг отбоя": "shift_bedtime",
    "перенести отбой": "shift_bedtime",
    "трата": "expense",
    "расход": "expense",
    "дневник": "diary",
    "мысль": "diary",
    "заметка": "diary",
    "идея": "idea",
    "сделано": "done",
    "выполнено": "done",
}

_INTENT_ALIASES = {
    "capture": "capture",
    "запись": "capture",
    "сохранение": "capture",
    "save": "capture",
    "query": "query",
    "вопрос": "query",
    "поиск": "query",
    "запрос": "query",
    "search": "query",
    "chat": "chat",
    "чат": "chat",
    "приветствие": "chat",
    "разговор": "chat",
    "smalltalk": "chat",
    "support": "support",
    "поддержка": "support",
    "помощь": "support",
}

_QUERY_TYPE_ALIASES = {
    "none": "none",
    "": "none",
    "нет": "none",
    "null": "none",
    "today": "today",
    "сегодня": "today",
    "план": "today",
    "план на сегодня": "today",
    "дела": "today",
    "calendar": "calendar",
    "календарь": "calendar",
    "расписание": "calendar",
    "встречи": "calendar",
    "события": "calendar",
    "shopping": "shopping",
    "покупки": "shopping",
    "список покупок": "shopping",
    "купить": "shopping",
    "food": "food",
    "еда": "food",
    "ужин": "food",
    "обед": "food",
    "завтрак": "food",
    "рецепт": "food",
    "рецепты": "food",
    "готовка": "food",
    "diary": "diary",
    "дневник": "diary",
    "записи": "diary",
    "заметки": "diary",
    "karma": "karma",
    "карма": "karma",
    "режим": "karma",
    "pantry": "pantry",
    "холодильник": "pantry",
    "кладовка": "pantry",
    "продукты": "pantry",
    "advice": "advice",
    "совет": "advice",
    "что делать": "advice",
    "meal_check": "meal_check",
    "примерка": "meal_check",
    "стоит ли есть": "meal_check",
    "kbju": "kbju",
    "кбжу": "kbju",
    "калории": "kbju",
    "agent": "agent",
    "агент": "agent",
    "продюсер": "agent",
    "culture": "culture",
    "культура": "culture",
    "афиша": "culture",
    "досуг": "culture",
}


def _normalize_intent(raw_intent: Any) -> str:
    val = str(raw_intent or "capture").strip().lower()
    mapped = _INTENT_ALIASES.get(val, val)
    return mapped if mapped in VALID_INTENTS else "capture"


def _normalize_query_type(raw_qt: Any) -> str:
    val = str(raw_qt or "none").strip().lower()
    mapped = _QUERY_TYPE_ALIASES.get(val, val)
    return mapped if mapped in VALID_QUERY_TYPES else "none"


def validate_and_normalize_llm_items(
    raw_items: Any,
    *,
    raw_text: str,
    now_utc: datetime.datetime,
    tz_str: str,
) -> list[ParsedInboxItem]:
    if not isinstance(raw_items, list):
        return []
    out: list[ParsedInboxItem] = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("kind") or "diary").strip().lower()
        kind = _KIND_ALIASES.get(kind, kind)
        if kind not in VALID_KINDS:
            kind = "diary"
        source_quote = str(entry.get("source_quote") or entry.get("title") or raw_text).strip()
        title = str(entry.get("title") or source_quote).strip()
        model_note = str(entry.get("model_note") or "").strip()
        date_hint = str(entry.get("date_hint") or "").strip()
        time_hint = str(entry.get("time_hint") or "").strip()

        raw_tags = entry.get("tags")
        tags = (
            [str(t).strip() for t in raw_tags if str(t).strip()][:6]
            if isinstance(raw_tags, list)
            else []
        )

        try:
            qty = float(entry.get("quantity") or 1.0)
            if qty <= 0:
                qty = 1.0
        except (TypeError, ValueError):
            qty = 1.0
        unit = str(entry.get("unit") or "шт").strip() or "шт"

        try:
            amount = float(str(entry.get("amount") or 0).replace(",", "."))
            if amount < 0:
                amount = 0.0
        except (TypeError, ValueError):
            amount = 0.0
        category = str(entry.get("category") or "").strip()
        try:
            dur_min = max(15, min(720, int(entry.get("duration_minutes") or 60)))
        except (TypeError, ValueError):
            dur_min = 60
        location = str(entry.get("location") or "").strip()

        item = ParsedInboxItem(
            kind=kind,
            title=title,
            source_quote=source_quote,
            model_note=model_note,
            tags=tags,
            quantity=qty,
            unit=unit,
            amount=amount,
            category=category,
            duration_minutes=dur_min,
            location=location,
        )
        out.append(
            _apply_guardrails(
                item,
                now_utc=now_utc,
                tz_str=tz_str,
                date_hint=date_hint,
                time_hint=time_hint,
            )
        )
    if any(it.kind == "meal_log" for it in out):
        out = [
            it for it in out
            if not (
                it.kind == "pulse_log"
                and (
                    it.category in {"breakfast", "lunch", "dinner"}
                    or (it.category == "wake" and "завтрак" in f"{it.title} {it.source_quote}".lower() and not _WAKE_COMPOUND_RE.search(it.source_quote))
                )
            )
        ]
    # Если пользователь в одной фразе сказал «проснулся и позавтракал/поел/выпил воды», не теряем Подъём.
    if (
        _WAKE_COMPOUND_RE.search(raw_text)
        and not _PULSE_NEG_RE.search(raw_text)
        and any(
            it.kind == "meal_log"
            or (it.kind == "pulse_log" and it.category in {"breakfast", "lunch", "dinner", "water"})
            for it in out
        )
        and not any(it.kind == "pulse_log" and it.category == "wake" for it in out)
    ):
        out.insert(
            0,
            ParsedInboxItem(
                kind="pulse_log",
                title="Подъём",
                source_quote=raw_text,
                category="wake",
            ),
        )
    return _dedupe_items(out)


def _filter_already_applied_items(
    items: list[ParsedInboxItem],
    already_applied: Optional[Sequence[str]],
) -> list[ParsedInboxItem]:
    if not already_applied:
        return items
    applied_slots: set[str] = set()
    for token in already_applied:
        t = str(token or "").strip().lower()
        if t.startswith("pulse_slot:") and "=" in t:
            slot = t.split("pulse_slot:", 1)[1].split("=", 1)[0].strip()
            if slot:
                applied_slots.add(slot)
    if not applied_slots:
        return items
    filtered: list[ParsedInboxItem] = []
    for it in items:
        if it.kind == "pulse_slot_toggle" and str(it.category or "").strip().lower() in applied_slots:
            continue
        if it.kind == "diary" and _extract_pulse_slot_toggle_items(it.source_quote or it.title):
            continue
        filtered.append(it)
    return filtered


async def analyze_inbox_text(
    raw_text: str,
    now_utc: datetime.datetime,
    tz_str: str,
    llm_client_instance: Optional[LLMClient] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
    user_context_block: str = "",
    already_applied: Optional[Sequence[str]] = None,
    food_vocab: Optional[Sequence[str]] = None,
) -> InboxParseResult:
    """Разобрать сообщение через настроенную LLM с отказоустойчивым fallback."""
    clean_text = (raw_text or "").strip()
    if not clean_text:
        return InboxParseResult(items=[], used_llm=False)

    if food_vocab:
        clean_text, _ = normalize_text_with_vocab(clean_text, food_vocab)

    # Короткие контекстные продолжения «А ещё?» обрабатываем мгновенно (только в пределах 20 мин).
    stripped_punct = _TRAILING_PUNCT_RE.sub("", clean_text).strip()
    prev_qt = _latest_assistant_query_type(recent_context, now_utc=now_utc)
    if prev_qt and _MORE_FOLLOWUP_RE.fullmatch(stripped_punct):
        return InboxParseResult(
            items=[],
            used_llm=False,
            intent="query",
            query_type=prev_qt,
            query_term="more",
        )
    if prev_qt == "food" and _FOOD_FILTER_FOLLOWUP_RE.fullmatch(stripped_punct):
        return InboxParseResult(
            items=[],
            used_llm=False,
            intent="query",
            query_type="food",
            query_term=stripped_punct,
        )

    has_open_ctx, open_qt = _has_open_assistant_context(recent_context, now_utc=now_utc)
    is_aff_or_choice = _is_affirmative_or_choice_followup(clean_text)
    if has_open_ctx and _is_negative_followup(clean_text):
        return InboxParseResult(
            items=[],
            used_llm=False,
            intent="chat",
            reply_text="Хорошо, не буду! Если захочешь что-то другое — скажи.",
            query_type="none",
        )

    client = llm_client_instance or default_llm_client
    if client.is_configured():
        local_now = _to_local_now(now_utc, tz_str)
        ctx_block = _format_recent_context(recent_context)
        parts = [f"Локальное время пользователя: {local_now.strftime('%d.%m.%Y %H:%M')} ({tz_str})."]
        if user_context_block and user_context_block.strip():
            parts.append(user_context_block.strip())
        if ctx_block:
            parts.append(ctx_block)
        if already_applied:
            parts.append(
                "Уже применено автоматически (не дублируй и НЕ сохраняй в diary): "
                + ", ".join(str(x) for x in already_applied)
            )
        parts.append(f"Сообщение:\n{clean_text}")
        user_prompt = "\n\n".join(parts)
        res = await client.complete_json(_INBOX_SYSTEM_PROMPT, user_prompt, temperature=0.35)
        if res.ok and isinstance(res.data, dict):
            intent = _normalize_intent(res.data.get("intent"))
            reply = str(res.data.get("reply") or "").strip()
            query_type = _normalize_query_type(res.data.get("query_type"))
            query_term = str(res.data.get("query_term") or "").strip()
            items = validate_and_normalize_llm_items(
                res.data.get("items"),
                raw_text=clean_text,
                now_utc=now_utc,
                tz_str=tz_str,
            )
            items = _filter_already_applied_items(items, already_applied)
            if query_type != "none" and intent == "capture" and not items:
                intent = "query"
            if (
                has_open_ctx
                and is_aff_or_choice
                and (not items or all(it.kind == "diary" for it in items))
            ):
                if reply:
                    intent = "chat"
                    items = []
                else:
                    intent = "query"
                    query_type = open_qt if open_qt in VALID_QUERY_TYPES and open_qt != "none" else "advice"
                    query_term = clean_text
                    items = []
            if (
                query_type == "food"
                and not _QUERY_FOOD_RE.search(clean_text)
                and (
                    _COOKING_QUESTION_RE.search(clean_text)
                    or ("?" in clean_text and _latest_assistant_query_type(recent_context) == "recipe_view")
                )
            ):
                intent = "query"
                query_type = "advice"
                query_term = clean_text
                items = []
            # Защита: вопрос "думаю/хочу съесть ..." никогда не должен молча логироваться как meal_log
            if (
                len(_split_clauses(clean_text)) <= 1
                and (_check_cand := _extract_meal_check_candidate(clean_text)) is not None
                and all(it.kind in {"meal_log", "pantry_remove", "diary"} for it in items)
            ):
                intent = "query"
                query_type = "meal_check"
                query_term = _check_cand
                items = []
            if intent != "capture" or items or reply or query_type != "none":
                return InboxParseResult(
                    items=items,
                    used_llm=True,
                    llm_provider=res.provider,
                    llm_model=res.model,
                    llm_raw_json=res.text,
                    llm_error=None,
                    intent=intent,
                    reply_text=reply,
                    query_type=query_type,
                    query_term=query_term,
                )
            llm_error = "empty_items"
        else:
            llm_error = res.error or "llm_failed"

        offline = parse_inbox_offline(clean_text, now_utc, tz_str, recent_context=recent_context)
        offline.items = _filter_already_applied_items(offline.items, already_applied)
        offline.llm_provider = res.provider
        offline.llm_model = res.model
        offline.llm_raw_json = res.text
        offline.llm_error = llm_error
        return offline

    if not (has_open_ctx and is_aff_or_choice):
        chat_hit = _match_deterministic_chat(clean_text)
        if chat_hit is not None:
            return chat_hit
    offline = parse_inbox_offline(clean_text, now_utc, tz_str, recent_context=recent_context)
    offline.items = _filter_already_applied_items(offline.items, already_applied)
    return offline
