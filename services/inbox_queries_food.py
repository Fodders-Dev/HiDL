"""Запросы еды, покупок, холодильника, КБЖУ и примерки блюд."""

from __future__ import annotations

import datetime
import re
from typing import TYPE_CHECKING, Any, Optional

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from services.inbox_dialog import _load_recent_context, _normalize_utc, _persist_dialog_turns
from services.inbox_formatting import _esc
from services.inbox_parser import InboxParseResult
from utils.pantry import format_quantity
from utils.profile import is_student_mode
from utils.rows import rows_to_dicts
from utils.texts import ru_stem
from utils.time import format_date_display, local_date_str

if TYPE_CHECKING:
    from llm_client import LLMClient

_EXCLUDED_TERM_RE = re.compile(r"(?iu)\bбез\s+([а-яёa-z-]+)")
_IDEA_LINE_NUM_PREFIX_RE = re.compile(r"^\s*\d+[\).]\s*")
_IDEA_NAME_SPLIT_RE = re.compile(r"[·—–-]")
_SHOPPING_GAP_QUERY_RE = re.compile(
    r"(?iu)(?:не\s+хвата|чего\s+(?:нет|мало)|докупить|на\s+(?:пару|ближайш\w+)\s+дн|заш[её]л\w*\s+в\s+магазин)"
)

_KBJU_STATUS_ONLY_RE = re.compile(
    r"^\s*(?:покажи\s+)?(?:мой\s+|мои\s+)?(?:кбжу|калории|норм[уа]\s+кбжу)(?:\s+на\s+сегодня)?\s*[?!.]*\s*$"
    r"|^\s*сколько\s+(?:у\s+меня\s+)?(?:калорий|ккал|белка|жиров|углеводов|кбжу)\s+осталось(?:\s+на\s+сегодня)?\s*[?!.]*\s*$"
    r"|^\s*(?:что|сколько)\s+(?:мне\s+)?(?:можно\s+)?добрать\s+по\s+(?:белку|кбжу|калориям)\s*[?!.]*\s*$"
)

_KBJU_COACHING_KEYWORDS = (
    "толсте",
    "похуде",
    "надо есть",
    "нужно есть",
    "нельзя",
    "можно ли",
    "если будет",
    "если перее",
    "почему",
    "зачем",
    "объясни",
    "как работа",
    "что значит",
    "дефицит",
    "профицит",
    "поддержан",
    "базовый обмен",
    "минимум",
    "максимум",
    "или это",
    "сжиг",
)


def _hub():
    import services.inbox_service as _mod
    return _mod


def _latest_food_meta(recent_context: list[dict[str, Any]]) -> dict[str, Any]:
    for turn in reversed(recent_context):
        if turn.get("role") == "assistant":
            meta = turn.get("meta") if isinstance(turn.get("meta"), dict) else {}
            if meta.get("query_type") == "food":
                return meta
    return {}


def _extract_excluded_terms(text: str) -> list[str]:
    terms: list[str] = []
    for m in _EXCLUDED_TERM_RE.finditer(text or ""):
        raw = m.group(1).strip().lower()
        if len(raw) >= 3:
            terms.append(ru_stem(raw) or raw)
    return terms


def _recipe_matches_exclusion(recipe: dict[str, Any], excluded_stems: list[str]) -> bool:
    if not excluded_stems:
        return False
    parts = [str(recipe.get("title") or ""), str(recipe.get("desc") or "")]
    for ing in recipe.get("ingredients") or []:
        if isinstance(ing, dict):
            parts.append(str(ing.get("name") or ""))
    haystack = " ".join(parts).lower()
    return any(stem in haystack for stem in excluded_stems)


async def _render_food_suggestions_with_meta(
    db,
    user: dict[str, Any],
    *,
    raw_text: str = "",
    more: bool = False,
    query_term: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    record_history: bool = True,
) -> tuple[str, InlineKeyboardMarkup, dict[str, Any]]:
    """Подобрать 3 неповторяющихся рецепта под профиль питания (с LLM-идеями, когда каталог исчерпан)."""
    from handlers import kitchen

    h = _hub()
    now = _normalize_utc(now_utc)
    uid = int(user["id"])
    recent = await _load_recent_context(db, uid, now)
    prev_meta = _latest_food_meta(recent)

    q_lower = f"{raw_text} {query_term}".lower()
    is_more = bool(
        more
        or query_term.strip().lower() == "more"
        or "ещ" in q_lower
        or "друг" in q_lower
        or "дальше" in q_lower
        or "без " in q_lower
        or "быстр" in q_lower
    )

    already_ids: list[str] = list(prev_meta.get("shown_recipe_ids") or []) if is_more else []
    already_titles: list[str] = list(prev_meta.get("shown_titles") or []) if is_more else []

    profile = await kitchen._get_meal_profile(db, uid)
    tag_pref = (
        "breakfast"
        if "завтрак" in q_lower
        else "lunch"
        if "обед" in q_lower
        else "dinner"
        if "ужин" in q_lower
        else (prev_meta.get("tag_pref") if is_more else None)
    )
    excluded = _extract_excluded_terms(f"{raw_text} {query_term}")
    fast_only = any(w in q_lower for w in ("побыстрее", "быстрее", "до 15", "до 20"))
    max_fast_min = 20 if ("побыстрее" in q_lower or "быстрее" in q_lower) else 30
    energy = (
        "low"
        if (fast_only or any(w in q_lower for w in ("нет сил", "лень", "устал")))
        else ("shop" if "докупить" in q_lower else "normal")
    )

    sug_res = await h.kitchen_ai.suggest_meals_now(
        db,
        user,
        energy=energy,
        meal_slot=tag_pref,
        exclude_ids=already_ids,
        excluded_terms=excluded,
        limit=(50 if fast_only else 3),
        now_utc=now,
    )
    candidates_info = list(sug_res["suggestions"])
    if fast_only:
        candidates_info = [
            s for s in candidates_info if int(s["recipe"].get("time_minutes") or 999) <= max_fast_min
        ][:3]
    else:
        candidates_info = candidates_info[:3]

    total_allowed = sum(
        1
        for r in kitchen.load_recipes()
        if kitchen._recipe_allowed_for_profile(r, profile)
        and (not excluded or not _recipe_matches_exclusion(r, excluded))
    )

    btn_rows: list[list[InlineKeyboardButton]] = []
    new_meta: dict[str, Any] = {
        "query_type": "food",
        "tag_pref": tag_pref,
        "shown_recipe_ids": list(already_ids),
        "shown_titles": list(already_titles),
    }

    if candidates_info:
        header = (
            "🍳 <b>Ещё подходящие варианты:</b>"
            if is_more
            else (
                f"🍳 <b>Что приготовить ({_esc(sug_res['meal_slot_label'])}, дома {int(sug_res['pantry_count'])} поз.):</b>"
                if sug_res.get("pantry_count")
                else "🍳 <b>Быстрые варианты (до 30 мин):</b>"
            )
        )
        lines = [header]
        for idx, item in enumerate(candidates_info, 1):
            r = item["recipe"]
            t = int(r.get("time_minutes") or 0)
            desc = (r.get("desc") or "").strip()
            title = str(r.get("title") or "Рецепт")
            rid = str(r.get("id") or "")
            have = item.get("have") or []
            missing = item.get("missing") or []

            line = f"{idx}. <b>{_esc(title)}</b> · {t} мин"
            if desc:
                line += f" — {_esc(desc)}"
            lines.append(line)

            if not missing:
                lines.append("   ✅ <i>Всё нужное есть дома</i>")
            elif have:
                have_str = ", ".join(_esc(h["name"]) for h in have[:2])
                miss_str = ", ".join(_esc(m["name"]) for m in missing[:3])
                if len(missing) > 3:
                    miss_str += f" и ещё {len(missing) - 3}"
                lines.append(f"   ✅ дома: {have_str} · 🛒 докупить: {miss_str}")
            elif sug_res.get("pantry_count"):
                miss_str = ", ".join(_esc(m["name"]) for m in missing[:3])
                lines.append(f"   🛒 докупить: {miss_str}")

            short_title = title[:20] + ("…" if len(title) > 20 else "")
            action_btn = (
                InlineKeyboardButton(
                    text=f"🛒 Докупить ({len(missing)})",
                    callback_data=f"kitchen:add_miss:{rid}:2",
                )
                if missing
                else InlineKeyboardButton(
                    text="✅ Приготовил",
                    callback_data=f"kitchen:cook_fast:{rid}:2",
                )
            )
            btn_rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🍳 {short_title} · {t}м",
                        callback_data=f"kitchen:cook_view:{rid}:2:all:0",
                    ),
                    action_btn,
                ]
            )
            if rid and rid not in new_meta["shown_recipe_ids"]:
                new_meta["shown_recipe_ids"].append(rid)
            if title and title not in new_meta["shown_titles"]:
                new_meta["shown_titles"].append(title)
        text = "\n".join(lines)
        btn_rows.append(
            [
                InlineKeyboardButton(text="🔄 Ещё варианты", callback_data="kitchen:more_food"),
                InlineKeyboardButton(text="📅 Меню на 3 дня", callback_data="kitchen:meal_plan"),
            ]
        )
    else:
        client = llm_client_instance or h.default_llm_client
        if client.is_configured():
            diet_desc = (
                "строго веганские (без мяса, рыбы, яиц и молочных продуктов)"
                if profile == "vegan"
                else "вегетарианские (без мяса и рыбы)"
                if profile == "vegetarian"
                else "обычные домашние"
            )
            meal_word = {"breakfast": "завтрак", "lunch": "обед", "dinner": "ужин"}.get(
                tag_pref or "", "приём пищи"
            )
            avoid_list = ", ".join(already_titles[-12:])
            excl_note = f" Без: {', '.join(excluded)}." if excluded else ""
            sys_prompt = (
                "Ты кулинарный помощник HiDL. Предложи ровно 3 простых домашних блюда по-русски "
                "в формате короткого нумерованного списка (1., 2., 3.) на 2 порции, время готовки до 30 минут, "
                "по 1 строке на блюдо (Название · время — короткая суть). Без лишнего вступления и мед. советов."
            )
            usr_prompt = (
                f"Подбери 3 идеи на {meal_word}. Питание: {diet_desc}.{excl_note}\n"
                + (f"Не повторяй эти блюда: {avoid_list}." if avoid_list else "")
            )
            res = await client.complete_text(sys_prompt, usr_prompt, temperature=0.5, max_tokens=320)
            if res.ok and res.text.strip():
                raw_ideas = res.text.strip()
                for line in raw_ideas.splitlines():
                    cleaned = _IDEA_LINE_NUM_PREFIX_RE.sub("", line).strip()
                    name_part = _IDEA_NAME_SPLIT_RE.split(cleaned, maxsplit=1)[0].strip(" *•_")
                    if name_part and name_part not in new_meta["shown_titles"]:
                        new_meta["shown_titles"].append(name_part)
                text = f"🍳 <b>Новые идеи:</b>\n{_esc(raw_ideas)}"
                btn_rows.append(
                    [
                        InlineKeyboardButton(text="🔄 Ещё варианты", callback_data="kitchen:more_food"),
                        InlineKeyboardButton(text="📅 Меню на 3 дня", callback_data="kitchen:meal_plan"),
                    ]
                )
            else:
                new_meta["shown_recipe_ids"] = []
                text = "🍳 Варианты из книги рецептов закончились — можешь начать круг заново или открыть всю книгу."
                btn_rows.append(
                    [
                        InlineKeyboardButton(text="🔄 Показать сначала", callback_data="kitchen:more_food"),
                        InlineKeyboardButton(text="📅 Меню на 3 дня", callback_data="kitchen:meal_plan"),
                    ]
                )
        else:
            new_meta["shown_recipe_ids"] = []
            text = (
                f"🍳 Все подходящие рецепты из книги ({total_allowed}) уже показаны — "
                "можешь открыть всю книгу или начать круг заново."
            )
            btn_rows.append(
                [
                    InlineKeyboardButton(text="🔄 Показать сначала", callback_data="kitchen:more_food"),
                    InlineKeyboardButton(text="📅 Меню на 3 дня", callback_data="kitchen:meal_plan"),
                ]
            )

    btn_rows.append(
        [
            InlineKeyboardButton(text="📖 Все рецепты", callback_data="kitchen:recipes"),
            InlineKeyboardButton(text="⬅️ Меню", callback_data="main:menu"),
        ]
    )
    kb = InlineKeyboardMarkup(inline_keyboard=btn_rows)

    if record_history:
        await _persist_dialog_turns(
            db,
            uid,
            [
                ("user", raw_text or ("Ещё варианты блюд" if is_more else "Что приготовить?"), None),
                ("assistant", text, new_meta),
            ],
            now_utc=now,
        )

    return text, kb, new_meta


async def render_food_suggestions(
    db,
    user: dict[str, Any],
    *,
    raw_text: str = "",
    more: bool = False,
    query_term: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    record_history: bool = True,
) -> tuple[str, InlineKeyboardMarkup]:
    """Подобрать 3 неповторяющихся рецепта под профиль питания."""
    text, kb, _ = await _render_food_suggestions_with_meta(
        db,
        user,
        raw_text=raw_text,
        more=more,
        query_term=query_term,
        llm_client_instance=llm_client_instance,
        now_utc=now_utc,
        record_history=record_history,
    )
    return text, kb


def _latest_advice_ids(recent_context: Optional[list[dict[str, Any]]]) -> set[str]:
    out: set[str] = set()
    for turn in recent_context or []:
        if turn.get("role") == "assistant":
            meta = turn.get("meta") if isinstance(turn.get("meta"), dict) else {}
            for cid in meta.get("shown_advice_ids") or []:
                if cid:
                    out.add(str(cid))
    return out


def _is_kbju_coaching_question(raw_text: str) -> bool:
    """Отличить содержательный вопрос тренеру про калории/вес от короткого запроса карточки КБЖУ."""
    clean = str(raw_text or "").strip().lower().replace("ё", "е")
    if not clean:
        return False
    if _KBJU_STATUS_ONLY_RE.match(clean):
        return False
    if any(kw in clean for kw in _KBJU_COACHING_KEYWORDS):
        return True
    if "?" in clean and len(clean.split()) >= 6 and "сколько" not in clean:
        return True
    return False


async def _render_query_pantry(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    h = _hub()
    items = rows_to_dicts(await h.repo.list_pantry_items(db, user["id"]))
    if not items:
        text = (
            "❄️ <b>Холодильник</b>\nПока пусто. Можешь просто написать или надиктовать: "
            "«купил тофу, гречку и огурцы»."
        )
    else:
        lines = [f"❄️ <b>В холодильнике сейчас ({len(items)}):</b>"]
        for idx, it in enumerate(items[:20], 1):
            qty_s = format_quantity(it.get("amount"), it.get("unit"))
            exp = f" · до {format_date_display(it['expires_at'])}" if it.get("expires_at") else ""
            lines.append(f"{idx}. {_esc(it.get('name'))} ({_esc(qty_s)}){exp}")
        text = "\n".join(lines)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🍳 Что приготовить?", callback_data="kitchen:quick_pick"),
                InlineKeyboardButton(text="❄️ Открыть холодильник", callback_data="kitchen:fridge"),
            ],
            [InlineKeyboardButton(text="⬅️ Меню", callback_data="main:menu")],
        ]
    )
    return text, kb, {"query_type": "pantry"}


async def _render_query_shopping(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    from handlers import kitchen

    h = _hub()
    items = rows_to_dicts(await h.repo.list_shopping_items(db, user["id"], scope="household"))
    gap_query = bool(_SHOPPING_GAP_QUERY_RE.search(raw_text or ""))
    lines: list[str] = []
    if gap_query and not is_student_mode(user):
        now = now_utc or h.utc_now()
        tz = user.get("timezone") or "UTC"
        d_today = local_date_str(now, tz)
        pantry = rows_to_dicts(await h.repo.list_pantry_items(db, int(user["id"])))
        expired = [
            str(p.get("name") or "")
            for p in pantry
            if p.get("expires_at") and str(p["expires_at"]) <= d_today and p.get("name")
        ]
        plan_view = await h.kitchen_ai.get_meal_plan_view(
            db, user, days=2, start_date=d_today, auto_generate=False, now_utc=now
        )
        missing_names: list[str] = []
        seen_miss: set[str] = set()
        for m in plan_view.get("missing_shopping") or []:
            nm = str(m.get("name") or "").strip()
            key = nm.casefold()
            if nm and key not in seen_miss:
                seen_miss.add(key)
                missing_names.append(nm)
        lines.append("🛍 <b>Что стоит докупить в магазине (на 2 дня):</b>")
        if missing_names:
            lines.append("• 📅 По меню не хватает: " + ", ".join(_esc(x) for x in missing_names[:10]))
        if expired:
            lines.append(f"• ❌ Истекло / обновить ({len(expired)}): " + ", ".join(_esc(x) for x in expired[:6]))
        if not missing_names and not expired:
            lines.append("• ✅ По ближайшему меню и свежести холодильника всё ок.")
        lines.append("")

    if not items:
        if lines:
            lines.append("🛒 <b>Список покупок</b> сейчас пуст — можешь надиктовать, что взять.")
        else:
            lines.append("🛒 <b>Список покупок</b>\nПока пусто. Можешь просто написать или надиктовать, что купить.")
        text = "\n".join(lines)
    else:
        bought_cnt = sum(1 for i in items if i.get("is_bought"))
        lines.append(f"🛒 <b>Список покупок</b> (всего: {len(items)}, отмечено: {bought_cnt}):")
        for idx, it in enumerate(items[:15], 1):
            mark = "✅" if it.get("is_bought") else "⭕️"
            lines.append(
                f"{idx}. {mark} {_esc(it['item_name'])} ({_esc(format_quantity(it.get('quantity'), it.get('unit')))})"
            )
        text = "\n".join(lines)
    return text, kitchen.shopping_list_keyboard(items, scope="household"), {"query_type": "shopping"}


async def _render_query_food(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    return await _render_food_suggestions_with_meta(
        db,
        user,
        raw_text=raw_text,
        more=(parsed.query_term.strip().lower() == "more"),
        query_term=parsed.query_term,
        llm_client_instance=llm_client_instance,
        now_utc=now_utc,
        record_history=False,
    )


async def _render_query_kbju(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    h = _hub()
    if is_student_mode(user):
        return (
            "В режиме «Ученик» подсчёт калорий отключён — ориентируйся на спокойный ритм и самочувствие.",
            None,
            {"query_type": "kbju"},
        )
    if _is_kbju_coaching_question(raw_text):
        reply_html, _meta = await h.advice_service.build_situational_advice_reply(
            db,
            user,
            user_text=raw_text,
            reply_context=reply_context,
            recent_context=recent_context,
            llm_client_instance=llm_client_instance,
            now_utc=now_utc,
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today"),
                    InlineKeyboardButton(text="⚖ Тело и весы", callback_data="fit:body"),
                ]
            ]
        )
        return reply_html, kb, {"query_type": "advice", "routed_from": "kbju"}
    from handlers import nutrition

    txt, kb = await nutrition.render_kbju_card(db, user, now_utc=now_utc)
    return txt, kb, {"query_type": "kbju"}


async def _render_query_meal_check(
    db,
    user: dict[str, Any],
    parsed: InboxParseResult,
    raw_text: str,
    *,
    reply_context: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    now_utc: Optional[datetime.datetime] = None,
    recent_context: Optional[list[dict[str, Any]]] = None,
) -> tuple[str, Optional[InlineKeyboardMarkup], dict[str, Any]]:
    h = _hub()
    if is_student_mode(user):
        return (
            "В режиме «Ученик» мы не считаем калории. Ешь спокойно по голоду и настроению — всё ок!",
            None,
            {"query_type": "meal_check"},
        )
    now = now_utc or h.utc_now()
    tz = user.get("timezone") or "UTC"
    local_date = local_date_str(now, tz)
    cand = (parsed.query_term or raw_text).strip()
    chk = await h.fitness_nutrition.evaluate_meal_check(
        db,
        user,
        cand,
        now_utc=now,
        llm_client_instance=llm_client_instance,
    )
    if not chk.get("ok"):
        return (
            "Не совсем поняла блюдо для примерки — назови чуть конкретнее (например: «пицца 2 куска» или «блин в Теремке»).",
            None,
            {"query_type": "meal_check"},
        )
    dish = chk["dish"]
    pid = await h.repo.create_pending_meal_clarification(
        db,
        int(user["id"]),
        0,
        local_date,
        cand,
        str(dish["title"]),
        str(dish.get("meal_slot") or "snack"),
        dish,
        "",
        status="check",
        source="meal_check",
        auto_commit_minutes=60,
        now_utc=now,
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Съел(а)", callback_data=f"kbju:pcommit:{pid}:1"),
                InlineKeyboardButton(text="🍽 Полпорции", callback_data=f"kbju:pcommit:{pid}:0.5"),
            ],
            [
                InlineKeyboardButton(text="❌ Не буду", callback_data=f"kbju:pdrop:{pid}"),
                InlineKeyboardButton(text="🔥 Мой КБЖУ", callback_data="kbju:today"),
            ],
            [
                InlineKeyboardButton(text="🧊 Что из холодильника?", callback_data="kitchen:quick_pick"),
            ],
        ]
    )
    return chk["advice_html"], kb, {"query_type": "meal_check", "pending_id": pid}
