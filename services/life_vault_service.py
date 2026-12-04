"""Сервис «Память жизни» (Wave 3): Где лежит, Аптечка, Медкарта, Подарки, Гарантии/Подписки, Досуг пары."""

from __future__ import annotations

import base64
import datetime
import re
from typing import Any, Dict, List, Optional

from db import repositories as repo
from llm_client import LLMClient, client as default_llm_client
from services import calendar_service
from services.inbox_parser import resolve_temporal_expression
from utils.rows import rows_to_dicts
from utils.time import format_date_display, local_date_str, utc_now

VAULT_KIND_META: Dict[str, tuple[str, str, str]] = {
    "place": ("🏠", "Где лежит", "household"),
    "medkit": ("💊", "Аптечка", "household"),
    "health_doc": ("🩺", "Анализы и врачи", "personal"),
    "person_gift": ("🎁", "Близкие и подарки", "personal"),
    "warranty_sub": ("🧾", "Гарантии и подписки", "personal"),
    "couple_wish": ("💑", "Досуг пары", "household"),
}

_KIND_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("health_doc", ("анализ", "гемоглоб", "ферритин", "витамин d", "b12", "б12", "кров", "врач", "узи", "мрт", "терапевт", "рецепт врача", "выписк")),
    ("medkit", ("аптечк", "таблетк", "ибупрофен", "парацетамол", "нурофен", "от голов", "от горл", "пластыр", "капл", "мазь", "годен до", "лекарств")),
    ("warranty_sub", ("гаранти", "чек на ", "подписк", "автопродлен", "осаго", "каско", "страховк", "поверк", "счётчик", "счетчик", "аренда", "договор")),
    ("person_gift", ("подар", "любит ", "хочет ", "день рожден", "др ", "размер ", "папе", "маме", "другу", "подруге", "тане")),
    ("couple_wish", ("куда сходить", "фильм", "сериал", "ресторан", "кафе", "выставк", "концерт", "кино", "вдвоём", "вдвоем", "свидан")),
    ("place", ("где лежит", "убрал", "положил", "полк", "ящик", "шкаф", "кладовк", "папк", "паспорт", "переходник", "ключ", "чемодан")),
)

_VAULT_VISION_PROMPT = """Ты — ассистент «Памяти жизни» HiDL.
Определи тип записи по фото или тексту и извлеки структурированные данные строго в JSON:
{
  "kind": "place|medkit|health_doc|person_gift|warranty_sub|couple_wish",
  "title": "короткое название предмета/документа/места/идеи",
  "subject": "место хранения / имя человека / бренд / категория",
  "details": "ключевые детали, дозировки, показатели анализов, цена, заметки",
  "event_date": "YYYY-MM-DD если есть срок годности, конец гарантии, автопродление или дата рождения, иначе ''",
  "tags": ["тег1", "тег2"]
}"""


def infer_vault_kind_offline(raw_text: str, *, default: str = "place") -> str:
    low = f" {str(raw_text or '').casefold().replace('ё', 'е')} "
    for kind, kws in _KIND_RULES:
        if any(kw in low for kw in kws):
            return kind
    return default if default in VAULT_KIND_META else "place"


def _extract_event_date(
    raw_text: str,
    now_utc: Optional[datetime.datetime] = None,
    tz_str: str = "UTC",
) -> str:
    txt = str(raw_text or "")
    m_iso = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", txt)
    if m_iso:
        return m_iso.group(1)
    m_dmy = re.search(r"\b(\d{1,2})\.(\d{1,2})\.(20\d{2})\b", txt)
    if m_dmy:
        d, mo, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        try:
            return datetime.date(y, mo, d).isoformat()
        except ValueError:
            pass
    now = now_utc or utc_now()
    resolved = resolve_temporal_expression(None, None, txt, now, tz_str or "UTC")
    if resolved and resolved.resolved_date:
        return str(resolved.resolved_date)
    return ""


def parse_vault_input_offline(
    raw_text: str,
    *,
    kind_hint: str = "",
    tz_str: str = "UTC",
) -> Dict[str, Any]:
    clean = re.sub(r"\s+", " ", str(raw_text or "").strip())
    kind = kind_hint if kind_hint in VAULT_KIND_META else infer_vault_kind_offline(clean)
    event_date = _extract_event_date(clean, tz_str=tz_str)

    # Отделяем явные префиксы вида "Где лежит: ..." или "В аптечку: ...", НЕ ломая словосочетания вроде "Гарантия на ноутбук"
    body = re.sub(
        r"^(?:(?:где\s+лежит|в\s+аптечк\w*|запомн[иь])(?:\s*[:—\-]|(?=\s+))|(?:аптечка|анализ\w*|подарок|гарантия|подписка|куда\s+сходить)\s*(?::|—|->))\s*",
        "",
        clean,
        flags=re.IGNORECASE,
    ).strip() or clean

    title = body[:90]
    subject = ""
    details = body if len(body) > 90 else ""
    if " — " in body:
        head, tail = body.split(" — ", 1)
        title = head.strip()[:90]
        details = tail.strip()[:500]
    elif " -> " in body:
        head, tail = body.split(" -> ", 1)
        title = head.strip()[:90]
        subject = tail.strip()[:80]
    elif kind == "place":
        m_loc = re.search(r"\b(?:в|на)\s+([а-яёa-z0-9\s\-]{3,45})$", body, flags=re.IGNORECASE)
        if m_loc:
            subject = m_loc.group(0).strip()

    tags = [w.strip(".,!?:;()\"'") for w in body.split() if len(w.strip(".,!?:;()\"'")) >= 4][:6]
    return {
        "kind": kind,
        "title": title or VAULT_KIND_META[kind][1],
        "subject": subject,
        "details": details,
        "event_date": event_date,
        "tags": tags,
        "meta": {},
    }


async def parse_vault_input(
    *,
    raw_text: str = "",
    image_bytes: Optional[bytes] = None,
    image_mime: str = "image/jpeg",
    kind_hint: str = "",
    tz_str: str = "UTC",
    llm_client_instance: Optional[LLMClient] = None,
) -> Dict[str, Any]:
    """Распознать фото/запись для Памяти жизни (Vision + офлайн fallback)."""
    offline = parse_vault_input_offline(raw_text, kind_hint=kind_hint, tz_str=tz_str)
    client = llm_client_instance or default_llm_client
    if not image_bytes or not client.is_configured():
        return {"ok": True, "used_llm": False, "entry": offline}

    b64 = base64.b64encode(image_bytes).decode("ascii")
    data_url = f"data:{image_mime};base64,{b64}"
    prompt = "Разбери фото для Памяти жизни HiDL."
    if kind_hint in VAULT_KIND_META:
        prompt += f"\nОжидаемый раздел: {kind_hint} ({VAULT_KIND_META[kind_hint][1]})."
    if raw_text.strip():
        prompt += f"\nПодпись пользователя: {raw_text.strip()}"

    res = await client.complete_json(
        _VAULT_VISION_PROMPT,
        prompt,
        temperature=0.1,
        max_tokens=500,
        image_data_urls=[data_url],
    )
    if res.ok and isinstance(res.data, dict) and str(res.data.get("title") or "").strip():
        d = res.data
        k = kind_hint if kind_hint in VAULT_KIND_META else str(d.get("kind") or offline["kind"]).strip().lower()
        if k not in VAULT_KIND_META:
            k = offline["kind"]
        ev_date = str(d.get("event_date") or offline["event_date"] or "").strip()
        if ev_date and not re.match(r"^\d{4}-\d{2}-\d{2}$", ev_date):
            ev_date = _extract_event_date(ev_date, tz_str=tz_str)
        return {
            "ok": True,
            "used_llm": True,
            "entry": {
                "kind": k,
                "title": str(d.get("title")).strip()[:100],
                "subject": str(d.get("subject") or offline["subject"]).strip()[:80],
                "details": str(d.get("details") or offline["details"]).strip()[:600],
                "event_date": ev_date,
                "tags": d.get("tags") if isinstance(d.get("tags"), list) else offline["tags"],
                "meta": {},
            },
        }
    return {"ok": True, "used_llm": False, "entry": offline}


async def answer_vault_query(
    db,
    user: Dict[str, Any],
    raw_text: str,
) -> Dict[str, Any]:
    """Ответить на вопрос «где лежит / что в аптечке / что подарить / куда сходить / анализы»."""
    uid = int(user["id"])
    low = str(raw_text or "").casefold().replace("ё", "е")
    kind_filter: Optional[str] = None
    if any(w in low for w in ("аптечк", "от голов", "от горл", "таблет", "лекарств")):
        kind_filter = "medkit"
    elif any(w in low for w in ("подар", "любит", "подарить")):
        kind_filter = "person_gift"
    elif any(w in low for w in ("куда сходить", "досуг", "выходн", "фильм", "кафе")):
        kind_filter = "couple_wish"
    elif any(w in low for w in ("анализ", "врач", "ферритин", "витамин", "медкарт")):
        kind_filter = "health_doc"
    elif any(w in low for w in ("гаранти", "подписк", "страховк", "чек")):
        kind_filter = "warranty_sub"

    # Убираем служебные слова вопроса, чтобы искать по сути запроса
    q_clean = re.sub(
        r"(?iu)\b(?:где|у нас|у меня|лежит|лежат|куда|дел|убрал|положил|что|есть|в|из|от|по|на|для|подарить|может|подскажи|напомни)\b",
        " ",
        raw_text or "",
    )
    q_clean = re.sub(r"\s+", " ", q_clean).strip(" ?!.,")
    hits = await repo.search_life_vault_items(db, uid, q_clean or raw_text, kind=kind_filter, limit=5)
    if not hits and kind_filter is not None:
        hits = await repo.list_life_vault_items(db, uid, kind=kind_filter, limit=6)

    if not hits:
        return {
            "found": False,
            "items": [],
            "top_file_id": "",
            "kind_hint": kind_filter or "place",
            "text": (
                "🧠 В «Памяти дома» пока нет записи по этому запросу.\n"
                "Можешь просто сфоткать полку/чек/упаковку или надиктовать, где лежит или что запомнить!"
            ),
        }

    lines = ["🧠 <b>Нашла в Памяти жизни:</b>\n"]
    top_fid = ""
    for idx, it in enumerate(hits, 1):
        emoji, lbl, _ = VAULT_KIND_META.get(it["kind"], ("📌", "Запись", "personal"))
        if not top_fid and it.get("telegram_file_id"):
            top_fid = str(it["telegram_file_id"])
        sub = f" · <i>{it['subject']}</i>" if it.get("subject") else ""
        det = f" — {it['details'][:140]}" if it.get("details") else ""
        dt_s = f" (дата: {format_date_display(it['event_date'])})" if it.get("event_date") else ""
        lines.append(f"{idx}. {emoji} <b>{it['title']}</b>{sub}{det}{dt_s}")

    return {
        "found": True,
        "items": hits,
        "top_file_id": top_fid,
        "kind_hint": hits[0]["kind"],
        "text": "\n".join(lines),
    }


async def build_couple_weekend_ideas(
    db,
    user: Dict[str, Any],
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Сверить календари пары и полку досуга, чтобы найти общие свободные окна."""
    now = now_utc or utc_now()
    tz = str(user.get("timezone") or "UTC")
    uid = int(user["id"])
    hid = await repo.get_or_create_household(db, uid)
    members = rows_to_dicts(await repo.list_household_members(db, hid))
    if not members:
        members = [user]

    base_d = datetime.date.fromisoformat(local_date_str(now, tz))
    days = [(base_d + datetime.timedelta(days=i)).isoformat() for i in range(4)]
    busy_by_day: Dict[str, List[str]] = {d: [] for d in days}

    for m in members:
        evs = await calendar_service.get_unified_events_range(db, int(m["id"]), days[0], days[-1])
        for ev in evs:
            d = str(ev.get("event_date") or "")
            if d not in busy_by_day:
                continue
            if ev.get("is_all_day"):
                busy_by_day[d].append("весь день")
            else:
                st = str(ev.get("start_time") or "")
                en = str(ev.get("end_time") or "")
                if st >= "18:00" or datetime.date.fromisoformat(d).weekday() >= 5:
                    busy_by_day[d].append(f"{st}–{en}")

    free_windows: List[str] = []
    for d in days:
        wd = datetime.date.fromisoformat(d).weekday()
        d_disp = format_date_display(d)
        if not busy_by_day[d]:
            tag = "выходной" if wd >= 5 else "свободный вечер с 19:00"
            free_windows.append(f"• {d_disp}: <b>{tag}</b>")
        else:
            free_windows.append(f"• {d_disp}: занято {', '.join(busy_by_day[d][:2])}")

    wishes = await repo.list_life_vault_items(db, uid, kind="couple_wish", limit=8)
    return {
        "members_count": len(members),
        "windows": free_windows,
        "wishes": wishes,
    }


async def build_doctor_prep_summary(db, user: Dict[str, Any]) -> Dict[str, Any]:
    """Собрать личную выжимку к врачу строго из health_doc пользователя и заметок о самочувствии."""
    uid = int(user["id"])
    docs = await repo.list_life_vault_items(
        db, uid, kind="health_doc", include_household=False, limit=15
    )
    notes = rows_to_dicts(await repo.list_journal_entries(db, uid, limit=25))
    health_notes = [
        n for n in notes
        if any(
            kw in str(n.get("user_text") or "").casefold().replace("ё", "е")
            for kw in ("болит", "голова", "устал", "спина", "горло", "сон", "давлен", "витамин", "анализ", "врач")
        )
    ][:5]
    return {
        "docs": docs,
        "notes": health_notes,
    }
