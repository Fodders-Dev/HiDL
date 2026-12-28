from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)
from utils.profile import is_karma_enabled, is_module_enabled, is_student_mode


def main_menu_keyboard(user: dict | None = None) -> ReplyKeyboardMarkup:
    if is_student_mode(user):
        rows = [
            [KeyboardButton(text="📅 Сегодня"), KeyboardButton(text="📚 Учёба / Desk")],
            [KeyboardButton(text="🔔 Напоминания"), KeyboardButton(text="☕ Кафе фокуса")],
            [KeyboardButton(text="😴 Сон и пауза"), KeyboardButton(text="⚙ Настройки")],
        ]
    else:
        btn_food_or_agent = (
            KeyboardButton(text="🍽 Еда и покупки")
            if is_module_enabled(user, "kitchen")
            else KeyboardButton(text="🧭 Мой день")
        )
        if is_karma_enabled(user):
            btn_mid = KeyboardButton(text="🌙 Сон и карма")
        elif is_module_enabled(user, "wellness"):
            btn_mid = KeyboardButton(text="🌙 Сон и ритм")
        else:
            btn_mid = KeyboardButton(text="🎯 План на день")
        rows = [
            [KeyboardButton(text="📅 Сегодня"), btn_food_or_agent],
            [btn_mid, KeyboardButton(text="🗓 Расписание")],
            [KeyboardButton(text="📓 Дневник"), KeyboardButton(text="⚙ Ещё")],
        ]
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        is_persistent=True,
    )


def more_menu_keyboard(user: dict | None = None) -> InlineKeyboardMarkup:
    """Спокойный компактный вход в «⚙ Ещё» (до 8 кнопок); остальное — в expanded."""
    btns: list[InlineKeyboardButton] = [
        InlineKeyboardButton(text="🧭 Мой день", callback_data="agent:hub"),
        InlineKeyboardButton(text="📅 План на день", callback_data="dplan:list"),
    ]
    if is_module_enabled(user, "family"):
        btns.append(InlineKeyboardButton(text="🏠 Наш дом (пара)", callback_data="hh:hub"))
    if is_module_enabled(user, "home"):
        btns.append(InlineKeyboardButton(text="🧹 Уборка и быт", callback_data="more:home"))
    btns.extend([
        InlineKeyboardButton(text="🔔 Напоминания", callback_data="rem:list"),
        InlineKeyboardButton(text="⚙ Настройки", callback_data="settings:main"),
        InlineKeyboardButton(text="⋯ Остальные разделы", callback_data="more:expand"),
        InlineKeyboardButton(text="🆘 Помощь сейчас", callback_data="help:menu"),
    ])
    rows = [btns[i : i + 2] for i in range(0, len(btns), 2)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def more_menu_expanded_keyboard(user: dict | None = None) -> InlineKeyboardMarkup:
    """Полный список включённых разделов «⚙ Ещё» с кнопкой свернуть."""
    btns: list[InlineKeyboardButton] = [
        InlineKeyboardButton(text="🧭 Мой день", callback_data="agent:hub"),
        InlineKeyboardButton(text="📅 План на день", callback_data="dplan:list"),
    ]
    if is_module_enabled(user, "family"):
        btns.append(InlineKeyboardButton(text="🏠 Наш дом (пара)", callback_data="hh:hub"))
    if is_module_enabled(user, "home"):
        btns.extend([
            InlineKeyboardButton(text="🧹 Уборка и быт", callback_data="more:home"),
            InlineKeyboardButton(text="👗 Гардероб", callback_data="wardrobe:hub"),
            InlineKeyboardButton(text="🧠 Память дома", callback_data="vault:hub"),
            InlineKeyboardButton(text="💰 Деньги", callback_data="more:money"),
        ])
    btns.append(InlineKeyboardButton(text="🔔 Напоминания", callback_data="rem:list"))
    if is_module_enabled(user, "wellness"):
        btns.extend([
            InlineKeyboardButton(text="💊 Витамины", callback_data="med:list"),
            InlineKeyboardButton(text="🏋️ Спорт", callback_data="more:sport"),
            InlineKeyboardButton(text="🤒 ЧП-пауза 24ч", callback_data="pulse:sick:prompt:more"),
        ])
    btns.extend([
        InlineKeyboardButton(text="📊 Итоги недели", callback_data="stats:week"),
        InlineKeyboardButton(text="☕ Кафе фокуса", callback_data="more:focus"),
        InlineKeyboardButton(text="🧩 Модули", callback_data="settings:modules"),
        InlineKeyboardButton(text="⚙ Настройки", callback_data="settings:main"),
        InlineKeyboardButton(text="💬 Написать автору", callback_data="fb:start"),
        InlineKeyboardButton(text="🆘 Помощь сейчас", callback_data="help:menu"),
    ])
    rows = [btns[i : i + 2] for i in range(0, len(btns), 2)]
    rows.append([InlineKeyboardButton(text="⬆️ Свернуть", callback_data="more:collapse")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def food_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🍳 Что приготовить сейчас?", callback_data="kitchen:quick_pick")],
            [
                InlineKeyboardButton(text="❄️ Холодильник", callback_data="kitchen:fridge"),
                InlineKeyboardButton(text="🛒 Покупки", callback_data="kitchen:shoplist"),
            ],
            [
                InlineKeyboardButton(text="📅 Меню на 3 дня", callback_data="kitchen:meal_plan"),
                InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today"),
            ],
            [
                InlineKeyboardButton(text="✨ ИИ-шеф", callback_data="kitchen:ai_chef"),
                InlineKeyboardButton(text="📖 Рецепты", callback_data="kitchen:recipes"),
            ],
            [
                InlineKeyboardButton(text="🛒 Докупить 1–2", callback_data="kitchen:almost_ready:0"),
                InlineKeyboardButton(text="📥 Импорт корзины", callback_data="kitchen:cart_import"),
            ],
            [
                InlineKeyboardButton(text="📥 Импорт рецепта", callback_data="kitchen:recipe_import"),
                InlineKeyboardButton(text="⬅️ В меню", callback_data="main:menu"),
            ],
        ]
    )


def money_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ Записать трату", callback_data="money:spent")],
            [
                InlineKeyboardButton(text="📊 Отчёт за неделю", callback_data="money:report"),
                InlineKeyboardButton(text="🗑 Последние траты", callback_data="money:history"),
            ],
            [
                InlineKeyboardButton(text="🎯 Лимиты", callback_data="money:cat"),
                InlineKeyboardButton(text="📅 Счета", callback_data="money:bills"),
            ],
            [
                InlineKeyboardButton(text="🏠 Общие траты", callback_data="money:household"),
                InlineKeyboardButton(text="⏳ До зарплаты", callback_data="money:payday"),
            ],
            [
                InlineKeyboardButton(text="💡 Советы", callback_data="money:tips"),
                InlineKeyboardButton(text="⬅️ Назад", callback_data="main:menu"),
            ],
        ]
    )


def home_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🧽 Уборка сейчас", callback_data="home:now")],
            [
                InlineKeyboardButton(text="📅 План на неделю", callback_data="home:week"),
                InlineKeyboardButton(text="🧽 Зона недели", callback_data="home:zones"),
            ],
            [
                InlineKeyboardButton(text="⚡ Быстрые дела", callback_data="home:quickmenu"),
                InlineKeyboardButton(text="📋 Все дела", callback_data="home:all"),
            ],
            [
                InlineKeyboardButton(text="🧴 Химия", callback_data="home:supplies"),
                InlineKeyboardButton(text="🫧 Запахи и стирка", callback_data="home:smell"),
            ],
            [
                InlineKeyboardButton(text="🏠 Наш дом", callback_data="hh:hub"),
                InlineKeyboardButton(text="⬅️ Назад", callback_data="main:menu"),
            ],
        ]
    )


def movement_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🫠 Микро-старт 3–5 мин", callback_data="fit:lazy")],
            [
                InlineKeyboardButton(text="🏋️ Тренировка дома", callback_data="fit:workout_menu"),
                InlineKeyboardButton(text="🚶 Прогулка", callback_data="move:short"),
            ],
            [
                InlineKeyboardButton(text="⚖ Весы и тело", callback_data="fit:body"),
                InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today"),
            ],
            [
                InlineKeyboardButton(text="📊 Прогресс", callback_data="fit:stats"),
                InlineKeyboardButton(text="🎯 Цель и коуч", callback_data="fit:coach_menu"),
            ],
            [
                InlineKeyboardButton(text="🧰 Инвентарь", callback_data="fit:gear"),
                InlineKeyboardButton(text="⏱ Фокус 20/10", callback_data="move:focus"),
            ],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data="main:menu")],
        ]
    )


def knowledge_keyboard(category: str, items: list) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=item["title"], callback_data=f"article:{item['id']}"
            )
        ]
        for item in items
    ]
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="main:menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)
