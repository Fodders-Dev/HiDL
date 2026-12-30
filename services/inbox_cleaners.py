"""Очистка заголовков, извлечение количеств/трат и разбиение сложных фраз для inbox_parser."""

from __future__ import annotations

import re
from typing import Optional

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

_DONE_TRIGGER_RE = re.compile(
    r"(?iu)(?:\bуже\s+(?:сделал|купил|оплатил|помыл|убрал|приготовил|позвонил|отправил)[аи]?\b|"
    r"^(?:сделал|выполнил|закрыл|доделал|помыл|убрал|оплатил|приготовил|вынес|позвонил|"
    r"отправил|сходил|проверил|купил|поел|поспал|встал)[аи]?\b)"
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

_SHOPPING_UNINFLECTED_U = {"тофу", "рагу", "азу", "тирамису", "кешью", "меню", "барбекю", "фондю"}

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


def _capitalize_first(text: str) -> str:
    clean = _MULTISPACE_RE.sub(" ", (text or "").strip(" ,.;:-"))
    if not clean:
        return ""
    return clean[0].upper() + clean[1:]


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
