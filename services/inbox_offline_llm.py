"""Офлайн-разбор, детерминированные интенты и LLM-анализ для inbox_parser."""

from __future__ import annotations

import datetime
import re
from typing import TYPE_CHECKING, Any, Optional, Sequence

from services.inbox_cleaners import (
    _CALENDAR_EVENT_TRIGGER_RE,
    _DIARY_FEELING_RE,
    _DONE_TRIGGER_RE,
    _EXPENSE_TRIGGER_RE,
    _EXPLICIT_OBLIGATION_RE,
    _IDEA_GUARDRAIL_RE,
    _IMMEDIATE_TASK_TIME_RE,
    _IMPLICIT_APPT_DATE_RE,
    _IMPLICIT_APPT_EXCLUDE_RE,
    _LONG_HORIZON_IDEA_RE,
    _MEAL_LOG_EXPLICIT_RE,
    _MULTISPACE_RE,
    _PANTRY_ADD_RE,
    _PANTRY_REMOVE_RE,
    _PLAN_CHANGE_HEAD_RE,
    _PULSE_LOG_RULES,
    _PULSE_NEG_RE,
    _REMINDER_DELETE_RE,
    _REMINDER_TRIGGER_RE,
    _ROLLOVER_RE,
    _SHIFT_BEDTIME_RE,
    _SHIFT_WAKE_RE,
    _SHOPPING_REMOVE_RE,
    _SHOPPING_TRIGGER_RE,
    _SUPPORT_TRIGGER_RE,
    _TASK_ACTION_START_RE,
    _TASK_TRIGGER_RE,
    _WEIGHT_LOG_RE,
    _WORKOUT_LOG_RE,
    _capitalize_first,
    _clean_calendar_event_title,
    _clean_idea_title,
    _clean_reminder_title,
    _clean_shopping_remove_title,
    _clean_shopping_title,
    _clean_task_title,
    _extract_expense_details,
    _extract_shopping_qty_unit,
    _extract_task_delete_query,
    _split_clauses,
    _split_pantry_products,
    _split_pantry_products_with_qty,
    _split_shopping_items,
)
from services.inbox_guardrails import (
    _PULSE_COMPOUND_RULES,
    _apply_guardrails,
    _dedupe_items,
    _filter_already_applied_items,
    _normalize_intent,
    _normalize_query_type,
    validate_and_normalize_llm_items,
)
from services.inbox_signals import (
    InboxParseResult,
    ParsedInboxItem,
    VALID_QUERY_TYPES,
    _EXPIRY_PROD_MARKER_RE,
    _EXPIRY_UNTIL_MARKER_RE,
    _extract_bedtime_hhmm,
    _extract_pantry_expiry,
    _extract_profile_update_item,
    _extract_pulse_slot_toggle_items,
    _extract_shelf_life_days,
    is_sick_signal,
    normalize_text_with_vocab,
)
from services.inbox_temporal import (
    _extract_duration_minutes,
    _extract_time_range,
    _to_local_now,
    resolve_temporal_expression,
)

if TYPE_CHECKING:
    from llm_client import LLMClient


def _hub():
    import services.inbox_parser as _mod
    return _mod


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

_QUERY_CALENDAR_RE = re.compile(
    r"(?iu)^(?:а\s+)?(?:покажи\s+|подскажи\s+|скажи\s+|глянь\s+)?"
    r"(?:что\s+(?:у\s+меня\s+)?в\s+(?:google\s+|гугл\s+)?календар\w*|"
    r"какие\s+(?:у\s+меня\s+)?(?:встречи|события|планы\s+в\s+календаре)|"
    r"(?:мой\s+)?(?:google\s+|гугл\s+)?календарь|"
    r"(?:мо[её]\s+)?расписание(?:\s+на\s+\S+)?)\b"
)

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
    return (now_norm - ts_dt).total_seconds() <= _hub()._SHORTCUT_TTL_SEC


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

    client = llm_client_instance or _hub().default_llm_client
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
