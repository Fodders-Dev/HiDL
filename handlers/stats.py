import datetime
from collections import defaultdict
from typing import Optional

from aiogram import Router, types
from aiogram.filters import Command

from config import get_owner_telegram_id
from db import repositories as repo
from keyboards.common import main_menu_keyboard
from services import analytics_service, pulse_service, weekly_review_service
from utils.sender import clamp_telegram_text, safe_edit
from utils.time import local_date_str, utc_now
from utils.tone import tone_message
from utils.time import format_date_display
from utils.user import ensure_user
from utils.texts import gentle_streak
from utils.affirmations import random_affirmation_text

router = Router()


def _aggregate(rows):
    by_date = defaultdict(lambda: {"done": 0, "total": 0})
    for row in rows:
        r = dict(row)
        date = r["routine_date"] if "routine_date" in r.keys() else r["reminder_date"]
        status = r["status"]
        count = r["cnt"]
        by_date[date]["total"] += count
        if status == "done":
            by_date[date]["done"] += count
    return by_date


def _streak(by_date, today_str: str) -> int:
    """Count consecutive days backwards where all tasks done (done==total>0)."""
    streak = 0
    today = datetime.date.fromisoformat(today_str)
    while True:
        day = today - datetime.timedelta(days=streak)
        day_str = day.isoformat()
        stats = by_date.get(day_str)
        if not stats:
            break
        if stats["total"] == 0 or stats["done"] < stats["total"]:
            break
        streak += 1
    return streak


@router.message(Command("stats"))
async def stats(
    message: types.Message,
    db,
    tg_user_id: int | None = None,
    tg_full_name: str | None = None,
) -> None:
    uid_tg = tg_user_id if tg_user_id is not None else (message.from_user.id if message.from_user else message.chat.id)
    uname = tg_full_name if tg_full_name is not None else (message.from_user.full_name if message.from_user else "Друг")
    user = await ensure_user(db, uid_tg, uname)

    now_utc = utc_now()
    local_today = local_date_str(now_utc, user["timezone"])
    d_today = datetime.date.fromisoformat(local_today)
    week_start = d_today - datetime.timedelta(days=d_today.weekday())  # Monday
    days_in_week = d_today.weekday() + 1

    routine_rows = await repo.routine_stats(db, user["id"], days=days_in_week)
    custom_rows = await repo.custom_stats(db, user["id"], days=days_in_week)

    routine_by_date = _aggregate(routine_rows)
    custom_by_date = _aggregate(custom_rows)

    def lines(by_date, label):
        if not by_date:
            return [f"{label}: нет данных на этой неделе."]
        out = []
        for date in sorted(by_date.keys(), reverse=True):
            d = by_date[date]
            out.append(f"{format_date_display(date)}: {d['done']}/{d['total']}")
        return out

    routine_streak = _streak(routine_by_date, local_today)
    custom_streak = _streak(custom_by_date, local_today)

    routine_summary = lines(routine_by_date, "Рутины")
    custom_summary = lines(custom_by_date, "Свои напоминания")

    routine_total = sum(v["total"] for v in routine_by_date.values())
    routine_done = sum(v["done"] for v in routine_by_date.values())
    custom_total = sum(v["total"] for v in custom_by_date.values())
    custom_done = sum(v["done"] for v in custom_by_date.values())
    today_points = await repo.points_today(db, user["id"], local_date=local_today)
    points_week = await repo.points_week(db, user["id"], local_today)
    home_cnt, home_pts = await repo.home_stats_since(db, user["id"], week_start.isoformat())
    user_full = await repo.get_user(db, user["id"])
    points_month = user_full["points_month"]
    points_total = user_full["points_total"]

    achievements = []
    if routine_streak >= 3:
        achievements.append("🔥 Стрик рутин 3+ дней")
    if routine_streak >= 7:
        achievements.append("🏅 Стрик рутин 7+ дней")
    if custom_done >= 5:
        achievements.append("✅ Свои напоминания: 5+ выполнено за неделю")
    if (routine_done + custom_done) >= 10:
        achievements.append("🎯 10+ задач закрыто за неделю")

    text = (
        "Статистика за неделю:\n\n"
        f"Рутины: {routine_done}/{routine_total} (стрик полных дней: {routine_streak})\n"
        + "\n".join(routine_summary)
        + "\n\n"
        f"Свои напоминания: {custom_done}/{custom_total} (стрик: {custom_streak})\n"
        + "\n".join(custom_summary)
    )
    text += f"\n\nОчки: сегодня - {today_points}, за неделю - {points_week}, за месяц - {points_month}, всего - {points_total}"
    text += f"\nДом: за неделю {home_cnt} дел, очков {home_pts}. "
    if home_cnt == 0:
        text += "Если не до уборки — нормально. Можно начать с одного пункта."
    elif home_cnt < 4:
        text += "Даже пара дел в неделю — это движение, квартира уже легче дышит."
    else:
        text += "Отличный темп — квартира точно благодарит."
    text += "\n\n" + gentle_streak(routine_streak)
    if achievements:
        text += "\n\nАчивки:\n" + "\n".join(f"- {a}" for a in achievements)
    tone = "neutral"
    wellness = await repo.get_wellness(db, user["id"])
    if wellness:
        tone = wellness["tone"]
    if points_week < 10:
        tone = "soft"
    elif points_week > 40:
        tone = "pushy"
    # Иногда добавляем аффирмацию поддержки
    extra = None
    if points_week < 10 or routine_streak <= 1:
        extra = random_affirmation_text("self_worth")
    elif routine_streak >= 7:
        extra = random_affirmation_text("motivation")
    if extra:
        text += f"\n\n<i>{extra}</i>"
    await message.answer(tone_message(tone, text), reply_markup=main_menu_keyboard())


@router.callback_query(lambda c: c.data == "stats:view")
async def stats_view(callback: types.CallbackQuery, db) -> None:
    await stats(
        callback.message,
        db,
        tg_user_id=callback.from_user.id,
        tg_full_name=callback.from_user.full_name,
    )
    await callback.answer()


@router.message(Command("weekly_report"))
async def weekly_report(message: types.Message, db) -> None:
    """Алиас на единые итоги недели (/week)."""
    await cmd_week(message, db)


def _weekly_review_keyboard(
    *,
    has_stale: bool = False,
    mod_kitchen: bool = True,
    student: bool = False,
    most_ignored_slot: Optional[str] = None,
) -> types.InlineKeyboardMarkup:
    rows: list[list[types.InlineKeyboardButton]] = [
        [
            types.InlineKeyboardButton(text="🧭 План на завтра", callback_data="agent:tomorrow"),
            types.InlineKeyboardButton(text="📈 Статистика", callback_data="stats:view"),
        ]
    ]
    slot_key = str(most_ignored_slot or "").strip().lower()
    if slot_key:
        slot_label = pulse_service.SLOT_TITLES.get(slot_key, slot_key)
        rows.append([
            types.InlineKeyboardButton(
                text=f"🔕 Отключить «{slot_label}»",
                callback_data=f"pulse:slot_off:{slot_key}",
            )
        ])
    action_row: list[types.InlineKeyboardButton] = []
    if has_stale:
        action_row.append(
            types.InlineKeyboardButton(text="🧹 Разобрать висяки", callback_data="dplan:stale_triage:0")
        )
    if mod_kitchen and not student:
        action_row.append(
            types.InlineKeyboardButton(text="🔄 Ревизия холодильника", callback_data="kitchen:fridge_audit:0")
        )
    if action_row:
        rows.append(action_row)
    rows.append([
        types.InlineKeyboardButton(text="🧭 Мой день", callback_data="agent:hub"),
        types.InlineKeyboardButton(text="⬅️ Меню", callback_data="main:menu"),
    ])
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("week"))
async def cmd_week(message: types.Message, db) -> None:
    user = dict(await ensure_user(db, message.from_user.id, message.from_user.full_name))
    res = await weekly_review_service.build_weekly_review(db, user)
    kb = _weekly_review_keyboard(
        has_stale=bool(res.get("has_stale")),
        mod_kitchen=bool(res.get("mod_kitchen")),
        student=(user.get("profile_mode") == "student"),
        most_ignored_slot=res.get("most_ignored_slot") or res.get("ignored_slot"),
    )
    await message.answer(
        clamp_telegram_text(str(res["text_html"])),
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(lambda c: c.data == "stats:week")
async def stats_week_cb(callback: types.CallbackQuery, db) -> None:
    user = dict(await ensure_user(db, callback.from_user.id, callback.from_user.full_name))
    res = await weekly_review_service.build_weekly_review(db, user)
    kb = _weekly_review_keyboard(
        has_stale=bool(res.get("has_stale")),
        mod_kitchen=bool(res.get("mod_kitchen")),
        student=(user.get("profile_mode") == "student"),
        most_ignored_slot=res.get("most_ignored_slot") or res.get("ignored_slot"),
    )
    await safe_edit(
        callback.message,
        clamp_telegram_text(str(res["text_html"])),
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(Command("admin_stats"))
async def cmd_admin_stats(message: types.Message, db) -> None:
    """Владелец-only аналитика удержания DAU/WAU/D2/D7 и модулей."""
    owner_id = get_owner_telegram_id()
    uid_tg = int(getattr(getattr(message, "from_user", None), "id", 0) or 0)
    if not owner_id or uid_tg != owner_id:
        return
    report = await analytics_service.build_retention_report(db)
    text = analytics_service.format_retention_report(report, use_html=True)
    await message.answer(clamp_telegram_text(text), parse_mode="HTML")
