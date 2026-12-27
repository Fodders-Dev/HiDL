import datetime
import html
import re

from aiogram import Router, types
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

import llm_client
from utils.menu_match import match_menu_label
from utils.mom_tips import pick_tip, find_tip_by_tag, get_tip
from db import repositories as repo
from keyboards.common import main_menu_keyboard
from utils.nl_parser import parse_command
from utils.sender import safe_edit
from utils.texts import register_text
from utils.time import local_date_str, utc_now
from utils.tone import tone_message, tone_ack
from services import context_builder
from services.knowledge import get_knowledge_service

router = Router()

EXTRA_TIPS = {
    "laundry_symbols": {
        "id": "laundry_symbols",
        "title": "Символы стирки, коротко",
        "body": [
            "Тазик с числом — стирка при этой температуре.",
            "Перечёркнутый тазик — нельзя стирать.",
            "Рука в тазике — ручная стирка.",
            "Треугольник — отбеливание (перечёркнут — нельзя).",
            "Кружок в квадрате — сушка в барабане, точки — температура.",
            "Утюг с точками — температура глажки (3 точки — горячо).",
        ],
    },
    "laundry_drawer": {
        "id": "laundry_drawer",
        "title": "Куда сыпать/лить в стиралке",
        "body": [
            "Отсек I (иногда «1») — предстирка, почти никогда не нужен.",
            "Отсек II (иногда «2») — основной порошок/гель, сюда клади дозу.",
            "Цветочек/звёздочка — кондиционер, не переливай (до метки).",
            "Капсулы — сразу в барабан, не в лоток.",
            "Не пересыпай: лучше меньше, чем комки порошка.",
        ],
    },
    "laundry_programs": {
        "id": "laundry_programs",
        "title": "Режимы стиралки, коротко",
        "body": [
            "Хлопок/Повседневный 40°: тёмные/цветные вещи без белого.",
            "Синтетика/Деликатная 30–40°: смешанные вещи, меньше отжим.",
            "Постельное/Полотенца 60°: если есть силы — горячее, но не каждый раз.",
            "Быстрая стирка: лёгко загрязнённые вещи, не перегружай барабан.",
            "Отжим/Полоскание отдельно: если надо добить воду или освежить.",
        ],
    },
    "low_energy": {
        "id": "low_energy",
        "title": "Если совсем нет сил",
        "body": [
            "Выбери одну вещь: вынести мусор или помыть 3 тарелки.",
            "Попей воды, умойся, открой окно на 5 минут.",
            "Сложи одежду/вещи в одну корзину — разберёшь позже.",
            "Съешь что-то простое: банан, йогурт, тост с яйцом.",
            "Не ругай себя: маленький шаг лучше нуля.",
        ],
    },
    "clean_shortcuts": {
        "id": "clean_shortcuts",
        "title": "Быстрые лайфхаки по уборке",
        "body": [
            "Раковина: сода + уксус, через 5 мин кипяток — запахи уходят.",
            "Ванна/раковина: посыпь пемолюкс/соду, сбрызни — пусть поработает, потом смой.",
            "Плита: сбрызни средством и оставь на 5–10 мин, потом протри тёплой тряпкой.",
            "Полы: сначала сухо собрать мусор/крошки, потом влажной салфеткой по пятнам.",
            "Кухонный стол/скамья: протри сверху и подручные ручки — сразу видно результат.",
        ],
    },
}


class AskMomLaundry(StatesGroup):
    item = State()
    dirt = State()


class AskMomCook(StatesGroup):
    ingredients = State()
    profile = State()


class AskMomFree(StatesGroup):
    question = State()


def ask_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🤯 Не знаю, с чего начать", callback_data="ask:start:panic")],
            [InlineKeyboardButton(text="🧺 Стирка и одежда", callback_data="ask:start:laundry")],
            [InlineKeyboardButton(text="🍳 Кухня и готовка", callback_data="ask:start:cook")],
            [InlineKeyboardButton(text="🧹 Уборка и порядок", callback_data="ask:start:cleaning")],
            [InlineKeyboardButton(text="💰 Деньги и счета", callback_data="ask:start:money")],
            [InlineKeyboardButton(text="🏠 Квартира/переезд", callback_data="ask:start:home")],
            [InlineKeyboardButton(text="❤️‍🩹 Здоровье/энергия", callback_data="ask:start:health")],
            [InlineKeyboardButton(text="✍️ Свой вопрос", callback_data="ask:start:free")],
        ]
    )


async def start_cook_flow(message: types.Message, state: FSMContext) -> None:
    await state.set_state(AskMomCook.profile)
    await message.answer(
        "Выбери профиль питания:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="Обычный", callback_data="cookprof:omnivore"),
                    InlineKeyboardButton(text="Вегетарианец", callback_data="cookprof:vegetarian"),
                    InlineKeyboardButton(text="Веган", callback_data="cookprof:vegan"),
                ]
            ]
        ),
    )


_ASK_STOP_WORDS = {
    "как", "что", "где", "когда", "почему", "зачем", "кто", "чем", "можно", "ли",
    "надо", "нужно", "если", "или", "для", "про", "при", "без", "под", "над",
    "через", "после", "мне", "меня", "мой", "моя", "моё", "мои", "это", "тут",
    "уже", "ещё", "еще", "очень", "просто", "быстро", "помоги", "подскажи",
}


def _find_best_mom_tip(question: str) -> dict | None:
    tokens = [
        tok
        for tok in re.findall(r"[а-яёa-z0-9-]+", (question or "").lower())
        if len(tok) >= 4 and tok not in _ASK_STOP_WORDS
    ]
    if not tokens:
        return None
    return find_tip_by_tag(" ".join(tokens))


@router.message(Command("ask_mom"))
@router.message(StateFilter(None), lambda m: match_menu_label(m.text, {"спросить маму", "спроси маму"}))
async def ask_mom_entry(message: types.Message, state: FSMContext, db=None) -> None:
    await state.clear()
    raw = (message.text or "").strip()
    if match_menu_label(raw, {"спросить маму", "спроси маму"}):
        text = ""
    else:
        text = re.sub(r"^/ask_mom(?:@\S+)?", "", raw, flags=re.IGNORECASE).strip()

    if not text:
        await message.answer(
            "Мама на связи. Я могу подсказать по быту или просто поддержать. Выбери тему:",
            reply_markup=ask_menu_keyboard(),
        )
        return

    if llm_client.client.is_configured():
        await handle_question(message, text, db=db, tg_user_id=message.from_user.id if message.from_user else None)
        return

    tip = _find_best_mom_tip(text)
    if tip:
        await message.answer(_tip_to_text(tip), reply_markup=_tip_actions_kb(tip.get("id")))
        return
    await handle_question(message, text, db=db, tg_user_id=message.from_user.id if message.from_user else None)


def _tip_to_text(tip: dict) -> str:
    items = tip.get("body") or tip.get("tips") or []
    lines = [f"{tip.get('title','Совет')}:"] + [f"• {b}" for b in items]
    return "\n".join(lines)


def _tip_actions_kb(tip_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🧠 Ещё совет", callback_data=f"ask:more:{tip_id}"),
                InlineKeyboardButton(text="🔔 Напомнить", callback_data=f"ask:reminder:{tip_id}"),
            ]
        ]
    )


@router.callback_query(lambda c: c.data and c.data.startswith("ask:reminder:"))
async def ask_make_reminder(callback: types.CallbackQuery, db) -> None:
    _, _, tip_id = callback.data.split(":")
    tip = get_tip(tip_id)
    user = await repo.get_user_by_telegram_id(db, callback.from_user.id)
    if not user:
        await callback.answer("Нужно пройти /start", show_alert=True)
        return
    today = local_date_str(utc_now(), user["timezone"])
    # ставим напоминание на завтра утром
    reminder_time = "10:00"
    last_sent = today  # чтобы первое ушло завтра
    await repo.create_custom_reminder(
        db,
        user_id=user["id"],
        title=tip.get("title", "Совет"),
        reminder_time=reminder_time,
        frequency_days=7,
    )
    await repo.add_points(db, user["id"], 1, local_date=today)
    await callback.message.answer(
        tone_ack("soft", f"Сделала напоминание: {tip.get('title','Совет')} в {reminder_time} раз в 7 дней."),
        reply_markup=main_menu_keyboard(),
    )
    await callback.answer("Создала напоминание")


async def handle_question(
    message: types.Message,
    question: str,
    db=None,
    tg_user_id: int | None = None,
) -> None:
    q_low = (question or "").lower()
    tip = _find_best_mom_tip(question) or (EXTRA_TIPS.get("laundry_symbols") if "знач" in q_low else None)
    if not tip:
        # дополнительные словари
        for key in ("laundry_drawer", "low_energy"):
            if key in q_low:
                tip = EXTRA_TIPS[key]
                break
    if not tip:
        for tag, manual_tip in EXTRA_TIPS.items():
            if tag in q_low:
                tip = manual_tip
                break
    if not tip and "сил" in q_low:
        tip = EXTRA_TIPS["low_energy"]

    ks = get_knowledge_service()
    kb_results = ks.search(question) if not tip else []

    if llm_client.client.is_configured():
        ctx_block = ""
        eff_tg_id = tg_user_id if tg_user_id is not None else (message.from_user.id if message.from_user else None)
        if db is not None and eff_tg_id is not None:
            try:
                user = await repo.get_user_by_telegram_id(db, int(eff_tg_id))
                if user:
                    snapshot = await context_builder.build_user_day_snapshot(db, dict(user))
                    ctx_block = context_builder.format_context_for_llm(snapshot)
            except Exception:
                ctx_block = ""

        grounding_parts: list[str] = []
        if ctx_block:
            grounding_parts.append(ctx_block)
        if tip:
            grounding_parts.append("Подходящая шпаргалка (перескажи своими словами, тепло и по делу):\n" + _tip_to_text(tip))
        elif kb_results:
            grounding_parts.append("Справка из базы знаний (адаптируй по-человечески):\n" + kb_results[0])
        grounding_parts.append(f"Вопрос пользователя:\n{question}")

        sys_prompt = (
            "Ты — HiDL в разделе «Спроси маму»: тёплая, практичная и живая личная спутница. "
            "Отвечай по-русски в женском роде, бережно и конкретно, без нотаций, стыда и медицинских отписок на обычную усталость. "
            "Если в контексте дня или дневника есть что-то уместное — бережно учти. "
            "Дай короткий живой ответ (2–5 предложений) с понятным следующим шагом; если человек делится переживанием — можно задать 1 тёплый конкретный вопрос."
        )
        res = await llm_client.client.complete_text(
            sys_prompt,
            "\n\n".join(grounding_parts),
            temperature=0.4,
            max_tokens=360,
        )
        if res.ok and (res.text or "").strip():
            reply_kb = _tip_actions_kb(tip["id"]) if tip and tip.get("id") and tip.get("id") not in EXTRA_TIPS else ask_menu_keyboard()
            await message.answer(html.escape(res.text.strip()), reply_markup=reply_kb)
            return

    if tip:
        reply_kb = _tip_actions_kb(tip["id"]) if tip.get("id") and tip.get("id") not in EXTRA_TIPS else ask_menu_keyboard()
        await message.answer(_tip_to_text(tip), reply_markup=reply_kb)
        return

    if kb_results:
        await message.answer(kb_results[0], reply_markup=ask_menu_keyboard())
        return

    await message.answer(
        "Сейчас не смогла дотянуться до живого ответа, но вот темы, где у меня есть готовые шпаргалки:",
        reply_markup=ask_menu_keyboard(),
    )


@router.callback_query(lambda c: c.data and c.data.startswith("ask:start"))
async def ask_start(callback: types.CallbackQuery, state: FSMContext) -> None:
    _, _, kind = callback.data.split(":")
    if kind == "panic":
        await state.clear()
        await callback.message.answer(
            "Давай выберем одно простое:\n"
            "1) Вынеси мусор.\n"
            "2) Попей воды/перекусить что-то простое.\n"
            "3) Умойся/почисти зубы.\n"
            "Сделай любой пункт — это уже победа. Потом вернись за следующим.",
            reply_markup=main_menu_keyboard(),
        )
    elif kind == "laundry":
        await state.set_state(AskMomLaundry.item)
        await callback.message.answer(
            "Разберёмся со стиркой, без паники.\n"
            "Выбери, что примерно стираем, а я подскажу режим и как засыпать средство.\n"
            "Если хочешь сначала понять значки на стиралке — жми «Символы/лоток».",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="Тёмные повседневные", callback_data="ask:laundry:item:dark")],
                    [InlineKeyboardButton(text="Светлые/белые", callback_data="ask:laundry:item:light")],
                    [InlineKeyboardButton(text="Постельное", callback_data="ask:laundry:item:bed")],
                    [InlineKeyboardButton(text="Полотенца", callback_data="ask:laundry:item:towel")],
                    [InlineKeyboardButton(text="🧾 Символы/лоток", callback_data="ask:laundry:help")],
                ]
            ),
        )
    elif kind == "cleaning":
        await state.clear()
        # Сначала попробуем из Базы Знаний
        ks = get_knowledge_service()
        kb_tip = ks.get_random_cleaning_tip()
        if kb_tip:
            await callback.message.answer(kb_tip, reply_markup=main_menu_keyboard())
        else:
            await send_tip(callback.message, "уборка")
            extra = EXTRA_TIPS.get("clean_shortcuts")
            if extra:
                await callback.message.answer(_tip_to_text(extra), reply_markup=main_menu_keyboard())
    elif kind == "cook":
        await start_cook_flow(callback.message, state)
    elif kind == "odor":
        await state.clear()
        await send_tip(callback.message, "запахи")
    elif kind == "money":
        await state.clear()
        await send_tip(callback.message, "money")
    elif kind == "home":
        await state.clear()
        await send_tip(callback.message, "home")
    elif kind == "health":
        await state.clear()
        # Попробуем из Базы Знаний self-care
        ks = get_knowledge_service()
        kb_tip = ks.get_self_care_tip()
        if kb_tip:
            await callback.message.answer(kb_tip, reply_markup=main_menu_keyboard())
        else:
            await send_tip(callback.message, "health")
    elif kind == "free":
        await state.set_state(AskMomFree.question)
        await callback.message.answer(
            "Напиши свой вопрос текстом — помогу разобрать шаг за шагом.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="ask:cancel")]]
            ),
        )
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data == "ask:cancel")
async def ask_cancel(callback: types.CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await safe_edit(
        callback.message,
        "Мама на связи. Я могу подсказать по быту или просто поддержать. Выбери тему:",
        reply_markup=ask_menu_keyboard(),
    )
    await callback.answer()


@router.message(AskMomFree.question, lambda m: m.text and not m.text.startswith("/"))
async def ask_free_question_input(message: types.Message, state: FSMContext, db=None) -> None:
    q = (message.text or "").strip()
    if q.lower() in {"отмена", "отменить", "назад"}:
        await state.clear()
        await message.answer("Отменила. Если что — я рядом.", reply_markup=main_menu_keyboard())
        return
    await state.clear()
    await handle_question(message, q, db=db, tg_user_id=message.from_user.id if message.from_user else None)


@router.callback_query(lambda c: c.data and c.data.startswith("ask:odor:"))
async def ask_odor(callback: types.CallbackQuery) -> None:
    kind = callback.data.split(":")[2]
    if kind == "wash":
        text = (
            "Запах в стиралке — коротко:\n"
            "• Протри резинку дверцы (там вода и грязь).\n"
            "• Пустая стирка 60° с 50–100 мл уксуса/спецсредства.\n"
            "• Почисти фильтр снизу.\n"
            "• Держи дверцу и лоток приоткрытыми, не пересыпай порошок."
        )
    elif kind == "kitchen":
        text = (
            "Запах на кухне/в раковине:\n"
            "• Вымой посуду, убери остатки еды.\n"
            "• Пролей слив: кипяток + 1–2 ст.л. соды, через 5 мин уксус, потом снова кипяток.\n"
            "• Протри/замени тряпки и губки.\n"
            "• Вынеси мусор, протри ведро.\n"
            "• Проветри 5–10 минут."
        )
    elif kind == "room":
        text = (
            "Запах в комнате:\n"
            "• Проветривание 5–10 минут (если можно — сквозняк).\n"
            "• Мусор вынести, ведро протереть.\n"
            "• Встряхни плед/одежду, убери в стирку то, что пахнет.\n"
            "• Пройди пылесосом/влажной тряпкой по проходам.\n"
            "• Если сыро — дай высохнуть: приоткрытые окна или тёплый обогрев на чуть-чуть."
        )
    else:
        text = (
            "Запах в ванной/туалете:\n"
            "• Ершик с чистящим средством по унитазу (и под ободком).\n"
            "• Слив: кипяток + сода + уксус, потом снова кипяток.\n"
            "• Пол/коврик протереть и высушить.\n"
            "• Проверить вентиляцию: листок должен притягиваться.\n"
            "• Оставь дверь приоткрытой для проветривания."
        )
    await callback.message.answer(text, reply_markup=main_menu_keyboard())
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data == "ask:laundry:help")
async def ask_laundry_help(callback: types.CallbackQuery) -> None:
    for key in ("laundry_symbols", "laundry_drawer", "laundry_programs"):
        tip = EXTRA_TIPS.get(key)
        if tip:
            await callback.message.answer(_tip_to_text(tip), reply_markup=main_menu_keyboard())
    await callback.answer("Подсказки по стиралке")


@router.callback_query(lambda c: c.data and c.data.startswith("cookprof:"))
async def cook_profile(callback: types.CallbackQuery, state: FSMContext, db) -> None:
    _, profile = callback.data.split(":")
    await state.update_data(profile=profile)
    from utils.user import ensure_user

    user = await ensure_user(db, callback.from_user.id, callback.from_user.full_name)
    await repo.upsert_wellness(db, user["id"], meal_profile=profile)
    await state.set_state(AskMomCook.ingredients)
    await callback.message.answer(
        "Напиши, что у тебя есть (через запятую). Пример: макароны, помидор, яйца.\n"
        "Если лень перечислять — отправь любое слово, пришлю базовую шпаргалку с временем варки/жарки.",
        reply_markup=main_menu_keyboard(),
    )
    await callback.answer()


def cook_suggestion(ingredients_text: str, profile: str = "omnivore") -> str:
    ing = ingredients_text.lower()
    have = set([w.strip() for w in ing.replace(",", " ").split() if w.strip()])

    def has_any(words):
        return any(w in ing for w in words)

    # Быстрая шпаргалка, если почти ничего не названо
    if len(have) <= 1:
        protein = (
            "фасоль/нут/тофу"
            if profile == "vegan"
            else "яйца/творог/сыр/бобовые"
            if profile == "vegetarian"
            else "яйцо/тунец/фасоль/сыр/тофу"
        )
        return (
            "Базовый конструктор:\n"
            "1) Основа: макароны/рис/гречка/картошка. Доведи до готовности.\n"
            "2) Овощи: обжарь всё, что есть (лук/морковь/перец/заморозка).\n"
            f"3) Белок: {protein} — добавь к овощам.\n"
            "4) Соедини с основой, соль/перец. Соусы: соевый, сметана или масло.\n\n"
            "Шпаргалка по времени:\n"
            "• Макароны: кипящая вода, соль, 8–12 мин, помешивай.\n"
            "• Рис: промыть, вода 1:2, кипятить 5 мин, затем 10–15 мин на малом огне.\n"
            "• Гречка: вода 1:2, после закипания 15–20 мин на малом огне.\n"
            "• Картошка: кубиками жарить 10–15 мин; варить 15–20 мин.\n"
            "• Яйца: всмятку 5–6 мин, вкрутую 8–10 мин.\n"
            "• Пельмени: в кипящую воду, после всплытия 7–10 мин.\n"
            "• Жарка без прилипания: разогрей сковородку, чуть масла, не перегружай, помешивай.\n"
        )

    if has_any(["макарон", "паста"]) and has_any(["томат", "помидор"]):
        return "Паста с томатом: обжарь лук/чеснок, добавь томаты, соль/перец, провари 10 минут. Смешай с макаронами. Добавь белок по профилю."
    if has_any(["рис"]) and has_any(["яйц", "куриц", "тофу", "фасоль", "нут"]):
        return "Рис+белок: обжарь лук/морковь, добавь белок (яйца/курица/тофу/фасоль), потом готовый рис, соевый соус. 10–12 минут."
    if has_any(["картош", "картоф"]):
        return "Картошка: нарежь, обжарь 10–15 мин. Добавь лук/морковь и белок (яйца/тофу/фасоль/курица). Соль, перец, зелень."

    return "Собери набор из основы+овощей+белка. Если сомневаешься — напиши подробнее, подскажу конкретнее."


async def send_tip(message: types.Message, category: str, tip_id: str | None = None) -> None:
    tip = get_tip(tip_id) if tip_id else pick_tip(category)
    if not tip:
        await message.answer("Пока нет готового совета на эту тему. Спроси текстом — отвечу по ситуации.", reply_markup=ask_menu_keyboard())
        return
    lines = [f"{tip.get('title','Совет')}:"]
    for b in tip.get("tips", []):
        lines.append(f"• {b}")
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Сделать делом", callback_data=f"ask:do:{tip['id']}"),
                InlineKeyboardButton(text="🔁 Напоминать", callback_data=f"ask:rem:{tip['id']}"),
            ],
            [InlineKeyboardButton(text="➕ Ещё совет", callback_data=f"ask:more:{tip.get('category','') or category}")],
            [InlineKeyboardButton(text="Назад к темам", callback_data="ask:back")],
        ]
    )
    await message.answer("\n".join(lines), reply_markup=kb)


@router.message(AskMomCook.ingredients, lambda m: m.text and not m.text.startswith("/"))
async def ask_cook(message: types.Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    if raw.lower() in {"отмена", "отменить"}:
        await state.clear()
        await message.answer("Отменила.", reply_markup=main_menu_keyboard())
        return
    data = await state.get_data()
    profile = data.get("profile", "omnivore")
    suggestion = cook_suggestion(raw, profile=profile)
    await state.clear()
    await message.answer(suggestion, reply_markup=main_menu_keyboard())


@router.callback_query(lambda c: c.data and c.data.startswith("ask:tip:"))
async def ask_tip_more(callback: types.CallbackQuery) -> None:
    _, _, category = callback.data.split(":")
    await send_tip(callback.message, category)
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data == "ask:back")
async def ask_back(callback: types.CallbackQuery) -> None:
    await callback.message.answer(
        "Выбери тему или задай вопрос текстом. Я отвечу по‑маминому.",
        reply_markup=ask_menu_keyboard(),
    )
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("ask:more:"))
async def ask_more(callback: types.CallbackQuery) -> None:
    val = callback.data.split(":")[2]
    tip = get_tip(val)
    category = str(tip.get("category") or val) if tip else val
    await send_tip(callback.message, category)
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("ask:do:"))
async def ask_do(callback: types.CallbackQuery, db) -> None:
    tip_id = callback.data.split(":")[2]
    tip = get_tip(tip_id)
    if not tip:
        await callback.answer("Нет такого совета", show_alert=True)
        return
    user = await repo.get_user_by_telegram_id(db, callback.from_user.id)
    if not user:
        await callback.answer(register_text(), show_alert=True)
        return
    await repo.create_custom_reminder(db, user["id"], tip.get("title", "Дело по дому"), "12:00", 1)
    await callback.message.answer("Добавила как дело на сегодня (напомню в течение дня).", reply_markup=main_menu_keyboard())
    await callback.answer("Записала")


@router.callback_query(lambda c: c.data and c.data.startswith("ask:rem:"))
async def ask_rem(callback: types.CallbackQuery, db) -> None:
    tip_id = callback.data.split(":")[2]
    tip = get_tip(tip_id)
    if not tip:
        await callback.answer("Нет такого совета", show_alert=True)
        return
    user = await repo.get_user_by_telegram_id(db, callback.from_user.id)
    if not user:
        await callback.answer(register_text(), show_alert=True)
        return
    if not tip.get("can_create_reminder", False):
        await callback.answer("Эту штуку лучше делать по настроению, без напоминаний.", show_alert=True)
        return
    await repo.create_custom_reminder(db, user["id"], tip.get("title", "Совет по дому"), "11:00", 7)
    await callback.message.answer("Буду напоминать раз в неделю. Отменить можно в «Напоминания».", reply_markup=main_menu_keyboard())
    await callback.answer("Добавлено")


@router.callback_query(lambda c: c.data and c.data.startswith("ask:laundry:item"))
async def ask_laundry_item(callback: types.CallbackQuery, state: FSMContext) -> None:
    current_state = await state.get_state()
    if current_state != AskMomLaundry.item.state:
        await callback.answer()
        return
    _, _, _, item = callback.data.split(":")
    await state.update_data(item=item)
    await state.set_state(AskMomLaundry.dirt)
    await callback.message.answer(
        "Насколько грязные?",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="Немного", callback_data="ask:laundry:dirt:light"),
                    InlineKeyboardButton(text="Сильно", callback_data="ask:laundry:dirt:hard"),
                ]
            ]
        ),
    )
    await callback.answer()


@router.callback_query(lambda c: c.data and c.data.startswith("ask:laundry:dirt"))
async def ask_laundry_dirt(callback: types.CallbackQuery, state: FSMContext) -> None:
    current_state = await state.get_state()
    if current_state != AskMomLaundry.dirt.state:
        await callback.answer()
        return
    _, _, _, dirt = callback.data.split(":")
    data = await state.get_data()
    item = data.get("item", "dark")
    await state.clear()
    modes = {
        "dark": "Синтетика/Деликатная 30–40°, отжим 600–800.",
        "light": "Хлопок/Повседневный 40°, отжим 800–1000. Если вещь нежная — Синтетика 30–40°.",
        "bed": "Хлопок 40–60°, отжим 800–1000. Если боишься линьки — 40°.",
        "towel": "Хлопок 60°, отжим 800–1000. Если новые/яркие — первые разы 40°.",
    }
    dirt_text = "Сильно грязные — можно добавить предствирку или замочить на 20–30 минут." if dirt == "hard" else "Обычная стирка без замачивания."
    load = "Барабан не больше 2/3, застёжки застегнуть, вещи встряхнуть."
    powder = (
        "Лоток: «II» — порошок/гель, «I» — только если есть предствирка, цветок — кондиционер. "
        "Если лотка нет — налей гель в колпачок и положи в барабан."
    )
    symbols = "Если не знаешь, что нажать: выбери Синтетику/Деликатную 30–40°, отжим 600–800 — самый безопасный режим."
    text = (
        "Стираем бережно, без стресса:\n"
        f"Режим: {modes.get(item, modes['dark'])}\n"
        f"{dirt_text}\n"
        f"{load}\n"
        f"{powder}\n"
        f"{symbols}\n"
        "Порошок: 1 мерный колпак или по инструкции, не пересыпай.\n"
        "После стирки: достань сразу, встряхни и развесь. Не держи в барабане."
    )
    await callback.message.answer(text, reply_markup=main_menu_keyboard())
    await callback.answer()


@router.message(
    StateFilter(AskMomCook.profile, AskMomLaundry.item, AskMomLaundry.dirt),
    lambda m: bool(m.text and not m.text.startswith("/")),
)
async def ask_mom_inline_fallback_text(message: types.Message, state: FSMContext, db) -> None:
    await state.clear()
    from handlers.inbox import handle_free_text_inbox

    await handle_free_text_inbox(message, db)
