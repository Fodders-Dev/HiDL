"""Текущий/следующий блок, пошаговые плейбуки и подбор культурного досуга."""

from __future__ import annotations

import datetime
import re
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from llm_client import LLMClient
from services.day_agent_windows import (
    KIND_LABELS,
    _free_windows,
    _from_min,
    _now_local_min,
    _round_up_5,
    _to_min,
    _to_rel_min,
    _user_equipment,
)
from utils.rows import rows_to_dicts
from utils.time import local_date_str


def _hub():
    import services.day_agent_service as _mod

    return _mod


def get_current_and_next_block(
    blocks: Sequence[Dict[str, Any]],
    now_local_hhmm: str,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], int]:
    """Определить текущий/следующий активный блок и сколько минут до его конца/старта."""
    if not blocks:
        return None, None, 0
    now_m = _to_min(now_local_hhmm, 12 * 60)
    has_evening = any(_to_min(b.get("start_time")) >= 18 * 60 for b in blocks)
    has_post_midnight = any(
        _to_min(b.get("start_time")) < 6 * 60
        or _to_min(b.get("end_time")) <= _to_min(b.get("start_time"))
        for b in blocks
    )
    if has_evening and has_post_midnight and now_m < 6 * 60:
        now_m += 24 * 60

    def _bounds(b: Dict[str, Any]) -> Tuple[int, int]:
        s_m = _to_min(b.get("start_time"))
        e_m = _to_min(b.get("end_time"))
        if has_evening and s_m < 6 * 60:
            s_m += 24 * 60
            e_m += 24 * 60
        elif e_m <= s_m:
            e_m += 24 * 60
        return s_m, e_m

    ordered = sorted(blocks, key=lambda b: (_bounds(b)[0], int(b.get("sort_order") or 0), int(b.get("id") or 0)))

    in_prog = next((b for b in ordered if b.get("status") == "in_progress"), None)
    if in_prog:
        nxt = next((b for b in ordered if int(b["id"]) != int(in_prog["id"]) and b.get("status") == "planned"), None)
        _, in_end = _bounds(in_prog)
        mins_left = max(0, in_end - now_m)
        return in_prog, nxt, mins_left

    active_planned = None
    upcoming = None
    for b in ordered:
        if b.get("status") != "planned":
            continue
        s_m, e_m = _bounds(b)
        if s_m <= now_m < e_m:
            active_planned = b
            break
        if s_m > now_m and upcoming is None:
            upcoming = b

    if active_planned:
        s_m, e_m = _bounds(active_planned)
        nxt = next(
            (b for b in ordered if b.get("status") == "planned" and int(b["id"]) != int(active_planned["id"]) and _bounds(b)[0] >= s_m),
            None,
        )
        return active_planned, nxt, max(0, e_m - now_m)

    if upcoming:
        u_s, _ = _bounds(upcoming)
        nxt = next(
            (b for b in ordered if b.get("status") == "planned" and int(b["id"]) != int(upcoming["id"]) and _bounds(b)[0] >= u_s),
            None,
        )
        return upcoming, nxt, max(0, u_s - now_m)

    return None, None, 0


def _build_offline_playbook(
    user: Dict[str, Any],
    block: Dict[str, Any],
    *,
    recipe: Optional[Dict[str, Any]] = None,
    pantry_names: Sequence[str] = (),
) -> Dict[str, Any]:
    hub = _hub()
    kind = str(block.get("block_kind") or "task").lower()
    title = str(block.get("title") or "Дело")
    dur = int(block.get("duration_min") or 30)
    src_id = str(block.get("source_id") or "")

    if kind == "meal":
        if recipe:
            ings = [str(i.get("name") or "") for i in (recipe.get("ingredients") or []) if i.get("name")]
            steps_raw = [str(s).strip() for s in (recipe.get("steps") or []) if str(s or "").strip()]
            first_ing = ", ".join(ings[:4]) if ings else "базовые продукты из холодильника"
            return {
                "start_step": f"Поставь воду/сковороду и выложи на стол: {first_ing}.",
                "steps": steps_raw[:4] or [
                    f"Отмерь ингредиенты ({first_ing}).",
                    "Приготовь по шагам карточки без параллельной уборки.",
                    "Положи порцию на тарелку и зафиксируй приём пищи в КБЖУ.",
                ],
                "watch_out": "Не отвлекайся на телефон во время готовки и не забудь отметить порцию после еды.",
                "done_criteria": "Блюдо готово и съедено спокойно, КБЖУ и списание продуктов отмечены.",
                "action_hint": f"Рецепт на ~{int(recipe.get('time_minutes') or dur)} мин готов к запуску.",
                "cta_type": "recipe",
                "cta_payload": str(recipe.get("id") or src_id),
            }
        sample = ", ".join(pantry_names[:4]) if pantry_names else "быстрые продукты из холодильника"
        return {
            "start_step": f"Открой холодильник и посмотри на 2 мин: {sample}.",
            "steps": [
                "Выбери один быстрый вариант через «Открыть рецепт / Что приготовить» (без сложной готовки).",
                "Собери на столе все нужные продукты до включения плиты.",
                "Спокойно поешь без экрана или запиши порцию в КБЖУ.",
            ],
            "watch_out": "Не затягивай выбор дольше 3 минут — на голодную голову легко сорваться на лишние перекусы.",
            "done_criteria": "Организм получил нормальную еду и воду, пищевой слот закрыт.",
            "action_hint": "Подберём быстрое блюдо из того, что уже есть дома.",
            "cta_type": "recipe",
            "cta_payload": src_id,
        }

    if kind == "workout":
        equip = _user_equipment(user)
        plan = hub.fitness_nutrition._build_offline_workout(equip, duration_min=min(30, max(10, dur)))  # noqa: SLF001
        exercises = list(plan.get("exercises") or [])[:4]
        steps = [
            f"{ex.get('name')} — {ex.get('sets_reps')} (отдых ~{ex.get('rest_sec', 45)}с)"
            for ex in exercises
        ] or [
            "Суставная разминка шеи, плеч и спины — 2 минуты.",
            "Основной комплекс в комфортном темпе 10–20 минут.",
            "Плавная растяжка и стакан воды в конце.",
        ]
        return {
            "start_step": "Надень удобную одежду, налей стакан воды и включи 2-минутную разминку.",
            "steps": steps,
            "watch_out": "Темп вторичен: дыши ровно и останавливайся сразу при резком дискомфорте в суставах.",
            "done_criteria": "Кровь разогнана, выполнена хотя бы базовая программа или прогулка — отмечай ✅.",
            "action_hint": f"Набор адаптирован под твоё оборудование: {', '.join(equip) if equip else 'без инвентаря'}.",
            "cta_type": "workout",
            "cta_payload": "home10" if dur <= 15 else "home20",
        }

    if kind == "chore":
        steps = hub.antiparalysis_service.suggest_unstick_steps(title)
        return {
            "start_step": "Поставь таймер ровно на 15–20 минут и забери только эту одну зону.",
            "steps": steps,
            "watch_out": "Не начинай генеральную уборку всей квартиры — делаем строго заявленный блок до звонка таймера.",
            "done_criteria": "Таймер закончился или базовая чистота в этой точке наведена.",
            "action_hint": "Можно запустить короткую фокус-сессию на время уборки.",
            "cta_type": "focus",
            "cta_payload": "",
        }

    if kind == "leisure":
        return {
            "start_step": f"Отложи рабочие чаты на {dur} мин и открой всё нужное для: {title}.",
            "steps": [
                "Выдели 2 минуты на переключение: поставь телефон в беззвучный режим или «Не беспокоить».",
                f"Погрузись в «{title}» без цели показать результат или быть «продуктивным».",
                "За 5 минут до конца мягко заверши главу/сессию и зафиксируй приятный момент.",
            ],
            "watch_out": "Не подменяй настоящее увлечение бесконечным скроллингом ленты.",
            "done_criteria": f"Честно посвятил себе {dur} мин и перезагрузил голову.",
            "action_hint": "Если хочется выйти в город — загляни в подборку культуры и досуга.",
            "cta_type": "culture",
            "cta_payload": "",
        }

    if kind == "rest":
        return {
            "start_step": "Убери яркий экран, приглуши свет и налей тёплый чай/воду.",
            "steps": [
                "Выпиши любые тревожные мысли на завтра в План дня, чтобы не крутить их в голове.",
                "Сделай 5 глубоких выдохов (вдох 4с — выдох 6с), сними напряжение с плеч.",
                "Подготовь воду и спокойный переход ко сну.",
            ],
            "watch_out": "Не открывай рабочие задачи и новости перед самым сном.",
            "done_criteria": "Голова разгружена, вечер плавно завершён.",
            "action_hint": "Можно настроить цели по сну в Пульсе.",
            "cta_type": "none",
            "cta_payload": "",
        }

    if kind == "culture":
        return {
            "start_step": "Проверь за 2 минуты адрес, вход/билет и удобный маршрут туда.",
            "steps": [
                "Сверь точное время начала/сеанса на сайте площадки или в Афише.",
                "Выходи с запасом 15–20 минут, взяв воду и зарядку/наушники по дороге.",
                "После выхода оставь в дневнике 1 короткое впечатление.",
            ],
            "watch_out": "Уточни актуальное расписание площадки до выхода, чтобы не упереться в закрытые двери.",
            "done_criteria": "Событие посещено или перенесено в конкретный день досуга.",
            "action_hint": "Подборка всегда под рукой в разделе «Культура и досуг».",
            "cta_type": "culture",
            "cta_payload": "",
        }

    if kind == "event":
        return {
            "start_step": "За 5 минут до начала открой заметки/ссылку встречи и выпиши 1 главный вопрос.",
            "steps": [
                "Проверь звук, связь или дорогу, чтобы зайти без спешки.",
                "Веди короткие 3-строчные тезисы по ходу встречи: решение -> кто делает -> срок.",
                "Сразу после конца закинь возникшие дела в чат HiDL, чтобы ничего не потерять.",
            ],
            "watch_out": "Не переходи в следующий блок без 3-минутной выгрузки договорённостей.",
            "done_criteria": "Событие прошло, ключевые итоги зафиксированы.",
            "action_hint": "На время встречи можно открыть фокус-поддержку.",
            "cta_type": "focus",
            "cta_payload": "",
        }

    if kind == "routine":
        note = str((block.get("playbook") or {}).get("context_note") or "").strip()
        return {
            "start_step": note or "Умойся, почисти зубы, выпей стакан воды и дай себе спокойно проснуться без телефона.",
            "steps": [
                "Стакан воды и умывание без лент новостей.",
                "Чистка зубов и базовые сборы без параллельного разбора дел.",
                "Быстро взгляни на первый рабочий блок в /agent после подъёма.",
            ],
            "watch_out": "Не открывай рабочие задачи и тяжёлые переписки в первые 30–40 минут после пробуждения.",
            "done_criteria": "Спокойно проснулся, умылся и готов к первому блоку дня.",
            "action_hint": "После этого блока начнутся дела из твоего плана.",
            "cta_type": "none",
            "cta_payload": "",
        }

    # Default: task (дело из плана / фокус-работа / учёба)
    note = str((block.get("playbook") or {}).get("context_note") or "").strip()
    steps = hub.antiparalysis_service.suggest_unstick_steps(title)
    return {
        "start_step": note or steps[0],
        "steps": [
            note or steps[0],
            f"Работай одним куском {min(dur, 45)} минут без переключения на мессенджеры и почту.",
            steps[1] if len(steps) > 1 else "Закрой один проверяемый результат (черновик, отправку, фиксацию).",
            "Сделай короткую самопроверку и перенеси остаток (если он остался) на следующий слот.",
        ],
        "watch_out": "Главная ловушка — перфекционизм и 5 открытых вкладок. Сначала рабочий черновик, потом полировка.",
        "done_criteria": f"По задаче «{title[:48]}» есть конкретный завершённый артефакт или отправленный результат.",
        "action_hint": "Включи таймер «Кафе фокуса» — так проще не слиться на середине.",
        "cta_type": "focus",
        "cta_payload": "",
    }


async def get_or_build_playbook(
    db,
    user: Dict[str, Any],
    block: Dict[str, Any],
    *,
    llm_client_instance: Optional[LLMClient] = None,
    refresh: bool = False,
) -> Dict[str, Any]:
    """Получить (или сгенерировать и закешировать) пошаговый плейбук блока."""
    hub = _hub()
    uid = int(user["id"])
    existing_pb = dict(block.get("playbook") or {})
    context_note = str(existing_pb.get("context_note") or "").strip()
    if existing_pb.get("start_step") and existing_pb.get("steps") and not refresh:
        return existing_pb

    kind = str(block.get("block_kind") or "task").lower()
    recipe = None
    pantry_names: List[str] = []
    if kind == "meal":
        src_id = str(block.get("source_id") or "")
        all_recipes = await hub.kitchen_ai.load_recipes_for_user(db, uid)
        if src_id:
            recipe = next((r for r in all_recipes if str(r.get("id") or "") == src_id), None)
        pantry_rows = rows_to_dicts(await hub.repo.list_pantry_items(db, uid))
        pantry_names = [str(p.get("name") or "") for p in pantry_rows if p.get("name")]

    pb = hub._build_offline_playbook(user, block, recipe=recipe, pantry_names=pantry_names)
    if context_note:
        pb["context_note"] = context_note

    client = llm_client_instance or hub.default_llm_client
    should_enrich = kind in {"task", "chore", "leisure", "culture"}
    if should_enrich and client.is_configured():
        prompt = (
            f"Блок расписания: {block.get('start_time')}–{block.get('end_time')} ({block.get('duration_min')} мин)\n"
            f"Тип: {KIND_LABELS.get(kind, kind)}\n"
            f"Название: {block.get('title')}\n"
            + (f"Контекст дня: {context_note}\n" if context_note else "")
            + "Составь конкретный и спокойный план: с чего вкатиться за 2 минуты, "
            "3–4 точных шага до 100% результата, на что обратить внимание и критерий готово."
        )
        sys_prompt = (
            "Ты спокойный и практичный помощник HiDL. Верни СТРОГО JSON:\n"
            '{"start_step":"...", "steps":["...","...","..."], "watch_out":"...", "done_criteria":"..."}'
        )
        res = await client.complete_json(sys_prompt, prompt, temperature=0.25, max_tokens=450)
        if res.ok and isinstance(res.data, dict):
            d = res.data
            if str(d.get("start_step") or "").strip():
                pb["start_step"] = str(d["start_step"]).strip()[:220]
            if isinstance(d.get("steps"), list):
                cleaned_steps = [str(x).strip() for x in d["steps"] if str(x or "").strip()][:5]
                if cleaned_steps:
                    pb["steps"] = cleaned_steps
            if str(d.get("watch_out") or "").strip():
                pb["watch_out"] = str(d["watch_out"]).strip()[:220]
            if str(d.get("done_criteria") or "").strip():
                pb["done_criteria"] = str(d["done_criteria"]).strip()[:220]

    await hub.repo.update_agent_block(db, uid, int(block["id"]), playbook=pb)
    return pb


_MD_PAREN_CITATION_RE = re.compile(r"\s*\(\s*\[[^\]]*\]\(https?://[^)\s]*(?:\)|$)\s*\)?")
_MD_DOMAIN_LINK_RE = re.compile(r"\s*\[[^\]\s]+\.[a-z]{2,}\]\(https?://[^)\s]*(?:\)|$)", re.IGNORECASE)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(https?://[^)\s]*(?:\)|$)")
_BARE_URL_RE = re.compile(r"\s*\(?https?://\S+\)?")
_EMPTY_PARENS_RE = re.compile(r"\s*\(\s*\)")
_WS_COLLAPSE_RE = re.compile(r"\s+")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([.,;:!?])")


def _clean_culture_text(value: Any, max_len: int) -> str:
    """Убирает markdown-цитаты/URL веб-поиска и обрезает текст по границе слова."""
    text = str(value or "").strip()
    if not text:
        return ""
    text = _MD_PAREN_CITATION_RE.sub("", text)
    text = _MD_DOMAIN_LINK_RE.sub("", text)
    text = _MD_LINK_RE.sub(r"\1", text)
    text = _BARE_URL_RE.sub("", text)
    text = _EMPTY_PARENS_RE.sub("", text)
    text = _WS_COLLAPSE_RE.sub(" ", text)
    text = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", text).strip()
    if len(text) > max_len:
        cut = text[: max(1, max_len - 1)]
        last_sp = cut.rfind(" ")
        if last_sp >= max_len // 2:
            cut = cut[:last_sp]
        cut = cut.rstrip(" ,;:-—([")
        text = f"{cut}…"
    return text


def _clean_culture_picks(raw_items: Any, slot_hint: str) -> List[Dict[str, Any]]:
    picks: List[Dict[str, Any]] = []
    if not isinstance(raw_items, list):
        return picks
    for raw_it in raw_items[:3]:
        if not isinstance(raw_it, dict) or not _clean_culture_text(raw_it.get("title"), 140):
            continue
        picks.append(
            {
                "title": _clean_culture_text(raw_it.get("title"), 140),
                "category": _clean_culture_text(raw_it.get("category") or "культура", 45) or "культура",
                "duration_min": max(30, min(240, int(raw_it.get("duration_min") or 90))),
                "suggested_slot": _clean_culture_text(raw_it.get("suggested_slot") or slot_hint, 100) or slot_hint,
                "why": _clean_culture_text(raw_it.get("why"), 240),
                "how_to_go": _clean_culture_text(raw_it.get("how_to_go"), 240),
                "check_note": _clean_culture_text(
                    raw_it.get("check_note") or "Сверь точное время на сайте площадки.", 160
                ),
            }
        )
    return picks


async def suggest_cultural_events(
    db,
    user: Dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
    exclude_titles: Optional[Sequence[str]] = None,
    user_request: str = "",
    llm_client_instance: Optional[LLMClient] = None,
    web_search_fn: Optional[Callable[[str, str], Awaitable[Any]]] = None,
    use_web: bool = True,
) -> Dict[str, Any]:
    """Подобрать 3 культурные и досуговые идеи под город, интересы и свободные окна пользователя."""
    hub = _hub()
    uid = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    now = now_utc or hub.utc_now()
    local_date = local_date_str(now, tz)
    profile = await hub.repo.get_or_create_agent_profile(db, uid)
    city = str(profile.get("city") or "Москва")
    interests = list(profile.get("culture_interests") or ["выставки", "кино", "театр", "концерты", "лекции"])
    hobbies = list(profile.get("hobbies") or [])
    excluded = {str(x).strip().casefold() for x in (exclude_titles or []) if str(x or "").strip()}
    req_low = str(user_request or "").casefold()
    wants_weekend = any(w in req_low for w in ("выходн", "суббот", "воскрес", "уикенд"))
    wants_unusual = any(w in req_low for w in ("необыч", "оригиналь", "редк", "иммерсив", "секрет", "атмосфер"))

    # Учитываем ВСЕ занятые слоты дня (включая workout, meal, chore, leisure), чтобы не наслаиваться на спорт/ужин
    blocks = await hub.repo.list_agent_blocks(db, uid, local_date)
    wake_str, sleep_str, _ = hub.pulse_service.get_effective_schedule(user, local_date)
    wake_m = _to_min(wake_str, 8 * 60)
    sleep_m = _to_min(sleep_str, 23 * 60)
    if sleep_m <= wake_m:
        sleep_m += 24 * 60
    busy = []
    for b in blocks:
        if b.get("block_kind") == "rest":
            continue
        bs = _to_rel_min(b["start_time"], wake_m, sleep_m, 0)
        be = _to_rel_min(b["end_time"], wake_m, sleep_m, 0)
        if be <= bs:
            be += 24 * 60
        busy.append((bs, be))
    now_m = _now_local_min(now, tz)
    min_start_today = max(wake_m, 14 * 60, _round_up_5(now_m) + 15)
    if min_start_today >= sleep_m - 60:
        min_start_today = max(wake_m, 14 * 60)
    free_today = _free_windows(min_start_today, sleep_m, busy)
    big_free = [w for w in free_today if (w[1] - w[0]) >= 60]
    if big_free:
        w0 = big_free[0]
        slot_hint = f"сегодня {_from_min(w0[0])}–{_from_min(min(w0[0] + 120, w0[1]))}"
    else:
        slot_hint = "воскресенье 16:00–18:00" if wants_weekend else "ближайший свободный вечер 19:00–21:00"

    couple_wishes = await hub.repo.list_life_vault_items(db, uid, kind="couple_wish", status="active")
    wish_hint = ", ".join(str(w.get("title") or "") for w in couple_wishes[:3] if w.get("title"))

    catalog = [
        {
            "title": f"Вечерняя выставка или иммерсивная галерея ({city})",
            "category": "выставки",
            "duration_min": 90,
            "suggested_slot": slot_hint,
            "why": "Даёт визуальную перезагрузку без спешки и экранов.",
            "how_to_go": "Выбери одну постоянную или текущую экспозицию в центре — достаточно 1.5 часов и аудиогида.",
            "check_note": "Точные часы работы и билеты лучше перепроверить на сайте площадки или Афише.",
        },
        {
            "title": f"Авторское кино / ретроспектива в уютном зале ({city})",
            "category": "кино",
            "duration_min": 120,
            "suggested_slot": "воскресенье 18:00–20:00" if wants_weekend else slot_hint,
            "why": "Готовый сценарий переключения вечером, если хочется отдохнуть головой.",
            "how_to_go": "Возьми вечерний сеанс после основного ужина и отключи уведомления на 2 часа.",
            "check_note": "Проверь расписание сеансов на сегодня перед выходом.",
        },
        {
            "title": f"Виниловый бар, джаз-клуб или ночной планетарий ({city})",
            "category": "концерты/лекции",
            "duration_min": 90,
            "suggested_slot": "суббота 20:00–21:30" if wants_weekend else "выходные 18:00–19:30",
            "why": "Необычный камерный формат с живой атмосферой вместо стандартного кино.",
            "how_to_go": "Выбери один формат под настроение: джаз/квартет, вечерний лекторий или ночной сеанс под куполом.",
            "check_note": "Уточни наличие мест и время входа на странице площадки.",
        },
        {
            "title": f"Иммерсивный спектакль или лабораторная сцена ({city})",
            "category": "театр",
            "duration_min": 110,
            "suggested_slot": "воскресенье 19:00–20:50" if wants_weekend else "пятница/суббота 19:30",
            "why": "Живые эмоции и чёткая смена обстановки после рабочей недели.",
            "how_to_go": "Для камерных сцен и малых залов обычно хватает билетов за 1–2 дня.",
            "check_note": "Сверь точный адрес сцены и время начала спектакля.",
        },
        {
            "title": f"Вечерняя архитектурная экскурсия по дворам/крышам ({city})",
            "category": "прогулка",
            "duration_min": 90,
            "suggested_slot": "суббота 15:00–16:30" if wants_weekend else "суббота 15:00–16:15",
            "why": "Нестандартный маршрут с историями города вместо обычной прогулки.",
            "how_to_go": "Возьми горячий напиток с собой и подбери тёплую одежду в /wardrobe.",
            "check_note": "Уточни точку сбора группы перед выходом.",
        },
    ]

    interest_cf = {i.casefold() for i in interests}
    filtered = [c for c in catalog if c["title"].casefold() not in excluded]
    filtered.sort(
        key=lambda c: (
            0 if (wants_unusual and c["category"] in {"концерты/лекции", "театр", "прогулка"}) else 1,
            0 if c["category"].casefold() in interest_cf else 1,
        )
    )
    picks = filtered[:3] if filtered else catalog[:3]

    client = llm_client_instance or hub.default_llm_client
    live_afisha = False
    if use_web and (web_search_fn is not None or client.is_configured()):
        web_sys = (
            "Ты культурный консьерж HiDL с доступом к свежему веб-поиску афиши города. "
            "Найди 3 реальных актуальных культурных/досуговых события (выставки, театр, концерты, кинопоказы, лекции, экскурсии). "
            "Верни СТРОГО JSON без Markdown: "
            '{"items":[{"title":"Название (Площадка)","category":"...","duration_min":90,"suggested_slot":"...","why":"...","how_to_go":"...","check_note":"Сверь билеты и точное время на сайте площадки."}]}'
        )
        web_prompt = (
            f"Город: {city}. Дата/ориентир: {local_date}. "
            f"Запрос: {user_request or 'актуальная афиша и интересные события'}. "
            f"Интересы: {', '.join(interests)}. Свободное окно: {slot_hint}. "
            + (f"Не предлагай: {', '.join(sorted(excluded))}. " if excluded else "")
            + ("Сделай акцент на необычных/камерных форматах. " if wants_unusual else "")
            + ("Распредели варианты на выходные (суббота/воскресенье). " if wants_weekend else "")
            + "НЕ вставляй URL-ссылки, пиши реальные названия выставок/спектаклей/концертов и напоминай сверить расписание."
        )
        try:
            if web_search_fn is not None:
                web_res = await web_search_fn(web_sys, web_prompt)
                raw_list = (
                    web_res.get("items")
                    if isinstance(web_res, dict)
                    else getattr(web_res, "data", {}).get("items")
                    if isinstance(getattr(web_res, "data", None), dict)
                    else web_res
                )
                web_picks = _clean_culture_picks(raw_list, slot_hint)
            else:
                web_res = await client.search_web_json(web_sys, web_prompt, max_tokens=650, timeout_sec=12.0)
                web_picks = (
                    _clean_culture_picks(web_res.data.get("items"), slot_hint)
                    if web_res.ok and isinstance(web_res.data, dict)
                    else []
                )
            if web_picks:
                picks = web_picks
                live_afisha = True
        except Exception:
            live_afisha = False

    if not live_afisha and client.is_configured():
        prompt = (
            f"Город: {city}\n"
            f"Запрос пользователя: {user_request or 'подборка досуга и культуры'}\n"
            f"Культурные интересы: {', '.join(interests)}\n"
            f"Хобби: {', '.join(hobbies)}\n"
            f"Свободное окно сегодня (без наложения на спорт и дела): {slot_hint}\n"
            f"Идеи пользователя из Досуга пары: {wish_hint or 'нет'}\n"
            f"Исключить названия: {', '.join(sorted(excluded)) or 'нет'}\n"
            "Предложи 3 конкретных, реалистичных культурных/досуговых формата в этом городе. "
            + ("Обязательно предложи НЕОБЫЧНЫЕ, камерные или нетипичные форматы (не банальные музеи/крупные кинотеатры, а иммерсив, джаз/винил, ночной планетарий, инди-лаборатория, прогулка по скрытым дворам). " if wants_unusual else "")
            + ("Распредели варианты на оба выходных дня (суббота и воскресенье) в разные окна. " if wants_weekend else "")
            + "НЕ выдумывай URL-ссылки, конкретные цены и несуществующие названия текущих выставок; честно укажи совет сверить расписание площадки."
        )
        sys_prompt = (
            "Ты культурный консьерж HiDL. Верни СТРОГО JSON:\n"
            '{"items":[{"title":"...", "category":"...", "duration_min":90, "suggested_slot":"...", "why":"...", "how_to_go":"...", "check_note":"..."}]}'
        )
        res = await client.complete_json(sys_prompt, prompt, temperature=0.4, max_tokens=600)
        if res.ok and isinstance(res.data, dict):
            llm_picks = _clean_culture_picks(res.data.get("items"), slot_hint)
            if llm_picks:
                picks = llm_picks

    return {
        "city": city,
        "slot_hint": slot_hint,
        "interests": interests,
        "live_afisha": live_afisha,
        "items": picks,
    }
