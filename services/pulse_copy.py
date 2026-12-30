"""Чистые константы, метаданные и текстовые билдеры «Пульса дня» (без aiogram и БД)."""

from __future__ import annotations

import datetime
import html
import json
from typing import Any, Dict, Optional, Tuple

from services import karma_service
from utils.profile import is_karma_enabled, is_student_mode

SLOT_TITLES: Dict[str, str] = {
    "wake": "Подъём",
    "breakfast": "Завтрак",
    "lunch": "Обед",
    "afternoon": "День и вода",
    "dinner": "Ужин",
    "winddown": "Вечерний финиш",
    "bedtime": "Отбой",
}

SLOT_DEFAULT_REWARDS: Dict[str, int] = {
    "wake": 5,
    "breakfast": 4,
    "lunch": 4,
    "afternoon": 4,
    "dinner": 4,
    "winddown": 4,
    "bedtime": 5,
}

IGNORE_PENALTY = -5
SKIP_PENALTY = -2

OVERLAP_COLLAPSE_MINUTES = 45
AUTO_QUIET_DAYS = 3
AUTO_QUIET_MIN_IGNORED = 4
AUTO_QUIET_PAUSE_DAYS = 7

SLOT_MAX_AGE: Dict[str, datetime.timedelta] = {
    "wake": datetime.timedelta(hours=4),
    "breakfast": datetime.timedelta(hours=3, minutes=30),
    "lunch": datetime.timedelta(hours=3, minutes=30),
    "dinner": datetime.timedelta(hours=3, minutes=30),
    "afternoon": datetime.timedelta(hours=4),
    "winddown": datetime.timedelta(hours=3),
    "bedtime": datetime.timedelta(hours=5),
}
DEFAULT_SLOT_MAX_AGE = datetime.timedelta(hours=6)

SLOT_STEP_MINUTES: Dict[str, Tuple[int, int, int]] = {
    "wake": (30, 40, 50),
    "breakfast": (30, 35, 40),
    "lunch": (30, 35, 40),
    "dinner": (30, 35, 40),
    "bedtime": (15, 20, 20),
}
DEFAULT_STEP_MINUTES: Tuple[int, int, int] = (20, 20, 20)

SUGGEST_DISABLE_SLOTS = frozenset({"breakfast", "lunch", "dinner", "afternoon", "winddown"})


def _load_meta(checkin: Dict[str, Any]) -> Dict[str, Any]:
    raw = checkin.get("meta_json")
    if not raw:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _extract_open_thread(portrait_text: str, max_len: int = 120) -> str:
    """Извлечь первую незакрытую нить из секции «Открытые нити:» портрета пользователя."""
    raw = str(portrait_text or "").strip()
    if not raw:
        return ""
    in_section = False
    for line in raw.splitlines():
        clean = line.strip()
        if not clean:
            continue
        low = clean.lower().replace("*", "").strip()
        if low.startswith("открытые нити"):
            in_section = True
            _, sep, tail = clean.partition(":")
            if sep:
                tail_clean = tail.strip(" \t•-*—–")
                if tail_clean and not tail_clean.lower().startswith(("пока нет", "нет")):
                    return (
                        tail_clean[:max_len].rstrip()
                        if len(tail_clean) <= max_len
                        else tail_clean[: max_len - 1].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
                    )
            continue
        if in_section:
            if low.endswith(":") and not clean.startswith(("-", "•", "*")):
                break
            item = clean.lstrip("•-*—– ").strip()
            if not item or item.lower().startswith(("пока нет", "нет")):
                continue
            if len(item) > max_len:
                cut = item[: max_len - 1].rstrip()
                item = (cut.rsplit(" ", 1)[0].rstrip(" ,;:-") or cut) + "…"
            return item
    return ""


def _effective_tone(
    wellness: Optional[Dict[str, Any]],
    user: Optional[Dict[str, Any]],
) -> str:
    """Определить рабочий стиль общения (soft / neutral / pushy)."""
    if is_student_mode(user):
        return "soft"
    raw = str((dict(wellness) if wellness else {}).get("tone") or "soft").strip().lower()
    if raw in {"soft", "neutral", "pushy"}:
        return raw
    return "soft"


def _build_pulse_slot_text(
    checkin: Dict[str, Any],
    karma_state: Dict[str, Any],
    *,
    level: int,
    is_snooze_reminder: bool,
    context: Optional[Dict[str, Any]],
    user: Optional[Dict[str, Any]],
    wellness: Optional[Dict[str, Any]] = None,
) -> str:
    slot_key = str(checkin.get("slot_key") or "")
    domain = str(checkin.get("domain") or "tasks")
    meta = _load_meta(checkin)
    score = int(karma_state.get("score") if karma_state.get("score") is not None else 70)
    mode = karma_service.get_karma_mode(score, user)
    if is_student_mode(user):
        level = 1
    mode_code = mode["code"]
    tone = _effective_tone(wellness, user)
    # В «Режиме спасения» и режиме ученика всегда держим тёплый бережный голос.
    is_direct = tone == "pushy" and mode_code != "alarm" and not is_student_mode(user)
    ctx = context or {}
    debt_note = "" if is_student_mode(user) else karma_service.domain_debt_callout(karma_state, domain=domain)

    karma_on = is_karma_enabled(user) if user is not None else True
    header_badge = f"{mode['emoji']} Карма {score}/100" if karma_on else ""
    badge_suffix = f" ({header_badge})" if header_badge else ""
    pending_titles = ctx.get("pending_titles") or []
    pending_count = int(ctx.get("pending_count") or 0)
    unbought_count = int(ctx.get("unbought_count") or 0)
    open_thread = "" if is_student_mode(user) else str(ctx.get("open_thread") or "").strip()

    if is_snooze_reminder:
        base_title = html.escape(str(meta.get("title") or SLOT_TITLES.get(slot_key, "Дело")))
        if is_direct:
            return (
                f"⏰ <b>Напоминаю по переносу: {base_title}</b>{badge_suffix}\n"
                "Время пришло — давай закроем это сейчас или честно перенесём на другой момент."
            )
        return (
            f"⏰ <b>Напоминаю по переносу: {base_title}</b>{badge_suffix}\n"
            "Как будешь готов — сделай маленький шаг или перенеси, если сейчас не до этого."
        )

    if slot_key == "wake":
        if level == 1:
            if not karma_on or tone == "soft" or is_student_mode(user):
                if mode_code == "alarm":
                    intro = "☀️ <b>Доброе утро.</b> Как спалось? Не нужно спасать весь день сразу — можно просто написать пару слов."
                else:
                    intro = "☀️ <b>Доброе утро.</b> Как спалось — бодро или тяжко? Можно просто надиктовать пару слов."
            elif mode_code == "proud":
                intro = "☀️ <b>Доброе утро!</b> Держишь хороший ритм — начинаем день спокойно, со стакана воды."
            elif mode_code == "alarm":
                intro = "☀️ <b>Доброе утро.</b> Сейчас не нужно спасать весь день сразу — просто вода, умывание и один спокойный шаг."
            elif is_direct:
                intro = "☀️ <b>Доброе утро!</b> Подъём: вода, зубы и сразу в ритм — давай закроем утро чётко."
            else:
                intro = "☀️ <b>Доброе утро!</b> Как спалось? Начни мягко: стакан воды, зубы и пару минут без спешки."
            lines = [intro]
            if karma_on and mode_code != "alarm":
                lines.append(f"{header_badge} · {mode['label']}")
            if open_thread:
                lines.append(f"Кстати, вчера в голове крутилось: «{html.escape(open_thread)}» — как это сегодня?")
            # На карточку подъёма не тащим чужие вчерашние игноры — только сон, если карма включена.
            if karma_on and debt_note and int(karma_state.get("sleep_debt") or 0) >= 2 and mode_code != "alarm":
                lines.append(f"💬 {html.escape(debt_note)}")
            if pending_titles:
                shown = ", ".join(html.escape(t) for t in pending_titles[:3])
                lines.append(f"📌 В плане: {shown}")
            planned_bf = ctx.get("planned_breakfast")
            if isinstance(planned_bf, dict) and planned_bf.get("title"):
                t_bf = int(planned_bf.get("time_minutes") or 10)
                lines.append(f"🥣 Завтрак по плану: <b>{html.escape(str(planned_bf['title']))}</b> ({t_bf} мин)")
            return "\n".join(lines)
        if level == 2:
            if is_direct:
                return (
                    f"☀️ <b>Просыпайся — утренний чек-ин ждёт.</b>{badge_suffix}\n"
                    "Вода, умыться и отметка в один тап, чтобы день не размазался."
                )
            return (
                f"☀️ <b>Просыпайся потихоньку</b> — утренний чек-ин ещё без отметки.{badge_suffix}\n"
                "Пара глотков воды и кнопка ниже, когда вылезешь из-под одеяла."
            )
        if is_direct:
            return (
                f"🌅 <b>Подъём, последнее напоминание на утро.</b>{badge_suffix}\n"
                "Нажми кнопку, если уже на ногах, или перенеси — иначе слот уйдёт в пропуск."
            )
        return (
            f"🌤 <b>Утро уже в разгаре</b> — просто проверяю, всё ли в порядке.{badge_suffix}\n"
            "Если ещё отдыхаешь или спишь, можно пропустить; если уже встал — отметься, и пойдём дальше."
        )

    if slot_key == "breakfast":
        if level == 1:
            intro = (
                "🥣 <b>Время завтрака.</b> Поешь нормально с утра, чтобы хватило сил до обеда."
                if is_direct
                else "🥣 <b>Время завтрака!</b> Закинь что-нибудь простое — хоть тост, йогурт или кашу, чтобы голове было легче."
            )
            lines = [intro, header_badge]
            planned_bf = ctx.get("planned_meal")
            if isinstance(planned_bf, dict) and planned_bf.get("title"):
                t_bf = int(planned_bf.get("time_minutes") or 10)
                lines.append(f"🥣 По плану на завтрак: <b>{html.escape(str(planned_bf['title']))}</b> ({t_bf} мин)")
            if debt_note and mode_code != "alarm":
                lines.append(f"💬 {html.escape(debt_note)}")
            return "\n".join(lines)
        if level == 2:
            if is_direct:
                return (
                    f"🥣 <b>Напоминаю про завтрак.</b> ({header_badge})\n"
                    "Если уже поел — отметь, если нет — выдели 10 минут на еду."
                )
            return (
                f"🥣 <b>Мягко напоминаю про завтрак</b> ({header_badge})\n"
                "Если уже удалось перекусить — отметь или занеси в КБЖУ в один тап."
            )
        if is_direct:
            return (
                f"🥣 <b>Закрываем утренний слот завтрака.</b> ({header_badge})\n"
                "Отметься сейчас или перенеси, если поешь позже."
            )
        return (
            f"🥣 <b>Не забудь про завтрак</b> — если сегодня не до него, можно спокойно пропустить. ({header_badge})\n"
            "Главное — не оставаться совсем голодным до вечера."
        )

    if slot_key == "lunch":
        if level == 1:
            intro = (
                "🍽 <b>Обед.</b> Закрой перерыв на еду, чтобы не провалиться по энергии к вечеру."
                if is_direct
                else "🍲 <b>Обед!</b> Получилось поесть или пока закрутился?"
            )
            lines = [intro, header_badge]
            planned_lunch = ctx.get("planned_meal")
            if isinstance(planned_lunch, dict) and planned_lunch.get("title"):
                t_lu = int(planned_lunch.get("time_minutes") or 20)
                lines.append(f"🍽 По плану на обед: <b>{html.escape(str(planned_lunch['title']))}</b> ({t_lu} мин)")
            if debt_note and mode_code != "alarm":
                lines.append(f"💬 {html.escape(debt_note)}")
            return "\n".join(lines)
        if level == 2:
            if is_direct:
                return (
                    f"🍽 <b>Обед ещё не отмечен.</b> ({header_badge})\n"
                    "На голодный желудок всё идёт тяжелее — поешь или честно перенеси слот."
                )
            return (
                f"🍲 <b>Небольшое напоминание про обед</b> ({header_badge})\n"
                "Даже быстрый перекус уже выручит. Можно отметить или сдвинуть на попозже."
            )
        if is_direct:
            return (
                f"🍽 <b>Последнее напоминание по обеду.</b> ({header_badge})\n"
                "Отметь, поел или нет — если обычно не обедаешь, слот лучше отключить в настройках сна."
            )
        return (
            f"🍲 <b>Обеденный слот скоро закроется.</b> ({header_badge})\n"
            "Если не до еды сейчас — можно пропустить. А если вообще не обедаешь, скажи мне, отключим это напоминание."
        )

    if slot_key == "afternoon":
        if level == 1:
            intro = (
                "💧 <b>Дневная сверка:</b> стакан воды прямо сейчас и проверь главное дело."
                if is_direct
                else "💧 <b>Дневная пауза:</b> выпей пару глотков воды и глянь, как вообще идёт день."
            )
            lines = [intro, header_badge]
            if pending_titles:
                lines.append("📋 <b>Открытые дела:</b>")
                for t in pending_titles[:3]:
                    lines.append(f"• {html.escape(t)}")
                if len(pending_titles) > 3:
                    lines.append(f"<i>…и ещё {len(pending_titles) - 3} в плане дня</i>")
            return "\n".join(lines)
        if level == 2:
            if is_direct:
                return (
                    f"💧 <b>Вода и сверка дня ждут отметки.</b> ({header_badge})\n"
                    "Сделай паузу на минуту: вода и один понятный шаг по плану."
                )
            return (
                f"💧 <b>Середина дня — маленькая передышка.</b> ({header_badge})\n"
                "Попей воды, потянись. Если сил мало — просто выбери одно дело или пропусти слот."
            )
        if is_direct:
            return (
                f"💧 <b>Закрываем дневную сверку.</b> ({header_badge})\n"
                "Отметь статус или перенеси, если сейчас занят."
            )
        return (
            f"💧 <b>Дневной чек-ин скоро закроется.</b> ({header_badge})\n"
            "Если сейчас запарка — ничего страшного, береги себя и просто двигайся дальше."
        )

    if slot_key == "dinner":
        if level == 1:
            intro = (
                "🍽 <b>Ужин.</b> Поешь нормально вечером, чтобы не срываться ночью."
                if is_direct
                else "🥗 <b>Время ужина.</b> Что сегодня на вечер — уже есть идея или подсказать что-то простое?"
            )
            lines = [intro, header_badge]
            planned_dinner = ctx.get("planned_meal")
            if isinstance(planned_dinner, dict) and planned_dinner.get("title"):
                t_din = int(planned_dinner.get("time_minutes") or 20)
                lines.append(f"🍽 По плану на ужин: <b>{html.escape(str(planned_dinner['title']))}</b> ({t_din} мин)")
            if unbought_count:
                lines.append(f"🛒 В списке покупок сейчас пунктов: {unbought_count}.")
            if debt_note and mode_code != "alarm":
                lines.append(f"💬 {html.escape(debt_note)}")
            return "\n".join(lines)
        if level == 2:
            if is_direct:
                return (
                    f"🍽 <b>Напоминаю про ужин.</b> ({header_badge})\n"
                    "Закрой ужин сейчас или перенеси на удобное время."
                )
            return (
                f"🥗 <b>Мягко напоминаю про ужин</b> ({header_badge})\n"
                "Даже лёгкая сборка за 5 минут уже будет заботой о себе."
            )
        if is_direct:
            return (
                f"🍽 <b>Последнее напоминание по ужину.</b> ({header_badge})\n"
                "Отметься сейчас или пропусти, чтобы слот не висел."
            )
        return (
            f"🥗 <b>Вечерний слот ужина скоро закроется.</b> ({header_badge})\n"
            "Если уже поел — отметь, если сегодня не хочется или не успеваешь — можно спокойно пропустить."
        )

    if slot_key == "winddown":
        if pending_count:
            top_list = "\n".join(f"• {html.escape(t)}" for t in pending_titles[:3])
            more = f"\n<i>…и ещё {pending_count - 3}</i>" if pending_count > 3 else ""
            tail_line = (
                f"\n📌 Незакрытых дел на сегодня (<b>{pending_count}</b>):\n"
                f"{top_list}{more}\nМожно спокойно перекинуть хвосты на завтра в один клик."
            )
        else:
            tail_line = "\n✅ Хвостов в плане дня нет — хороший финиш."
        if level == 1:
            return (
                f"🌇 <b>За час до отбоя — плавно сворачиваем день.</b> ({header_badge})\n"
                f"Зубы, тёплый свет и без новых задач на ночь.{tail_line}"
            )
        if level == 2:
            if is_direct:
                return (
                    f"🌇 <b>До сна меньше часа — пора закругляться.</b> ({header_badge})\n"
                    f"Перенеси остаток на завтра и готовься ко сну.{tail_line}"
                )
            return (
                f"🌇 <b>До сна меньше часа.</b> ({header_badge})\n"
                f"Можно выдохнуть, перекинуть хвосты на завтра и потихоньку в ванную.{tail_line}"
            )
        if is_direct:
            return (
                f"🌙 <b>Закрываем день перед сном.</b> ({header_badge})\n"
                f"Отложи рабочие дела и перенеси хвосты на завтра.{tail_line}"
            )
        return (
            f"🌙 <b>Пора постепенно отпускать день.</b> ({header_badge})\n"
            f"Всё недоделанное спокойно подождёт до утра.{tail_line}"
        )

    if slot_key == "bedtime":
        if level == 1:
            if mode_code == "proud":
                intro = "🌙 <b>Пора спать.</b> Хороший день позади — отложи телефон и отдохни."
            elif mode_code == "alarm":
                intro = "🌙 <b>Пора в кровать.</b> Сегодня было непросто — лучшее, что можно сделать сейчас, просто дать себе выспаться."
            elif is_direct:
                intro = "🌙 <b>Отбой.</b> Ставь телефон на зарядку подальше от подушки и отдыхай."
            else:
                intro = "🌙 <b>Пора отдыхать.</b> Поставь телефон на зарядку — завтра всё будет проще на свежую голову."
            lines = [intro, header_badge]
            if debt_note and mode_code != "alarm":
                lines.append(f"💬 {html.escape(debt_note)}")
            return "\n".join(lines)
        if level == 2:
            if is_direct:
                return (
                    f"🌙 <b>Засиделся — пора спать.</b> ({header_badge})\n"
                    "Лишний час в экране завтра ударит по силам. Отмечай отбой и ложись."
                )
            return (
                f"🌙 <b>Всё ещё не спится?</b> ({header_badge})\n"
                "Отложи экран на зарядку — если в голове крутятся мысли, просто скинь их мне до утра."
            )
        if is_direct:
            return (
                f"🌙 <b>Поздновато уже — пора выключать свет.</b> ({header_badge})\n"
                "Отметь отбой или честно перенеси, если ещё не ложишься."
            )
        return (
            f"🌙 <b>Уже поздно — береги завтрашние силы.</b> ({header_badge})\n"
            "Если не спится, можно просто полежать в темноте без ленты. Я закрою этот слот."
        )

    title = html.escape(str(meta.get("title") or "Чек-ин"))
    return (
        f"🔔 <b>{title}</b> ({header_badge})\n"
        "Проверяем статус — можно закрыть сейчас или честно перенести."
    )
