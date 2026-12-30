"""Чистые временные/константные помощники планировщика (без aiogram и БД)."""

from __future__ import annotations

import datetime
import json
import os
from typing import Dict, Optional, Tuple

from utils.time import tzinfo_from_string

CARE_ITEMS_SPEC: Tuple[Tuple[str, int, str], ...] = (
    ("last_care_dentist", 180, "🦷 Давно не было стоматолога? Запишись на осмотр/чистку."),
    ("last_care_vision", 365, "👓 Проверь зрение, если давно не проверял(а)."),
    ("last_care_firstaid", 180, "🩹 Загляни в аптечку: сроки годности, что нужно докупить."),
    ("last_care_brush", 90, "🪥 Пора сменить щётку/насадку?"),
)

VAULT_KIND_ICONS: Dict[str, str] = {
    "medkit": "💊 Срок годности в аптечке",
    "warranty_sub": "🧾 Гарантия / подписка",
    "person_gift": "🎁 Важная дата / подарок",
    "health_doc": "🩺 Мед-документ / визит",
    "place": "🏠 Напоминание из Памяти дома",
    "couple_wish": "💑 Идея досуга",
}


def _hhmm_to_min(hhmm: str) -> Optional[int]:
    try:
        dt = datetime.datetime.strptime(hhmm, "%H:%M")
    except Exception:
        return None
    return dt.hour * 60 + dt.minute


def _min_to_hhmm(minutes: int) -> str:
    m = int(minutes) % (24 * 60)
    return f"{m // 60:02d}:{m % 60:02d}"


def _delta_minutes(current: int, target: int) -> int:
    diff = target - current
    if diff > 720:
        diff -= 1440
    if diff < -720:
        diff += 1440
    return diff


def _sleep_window_active(user: dict, now_utc: datetime.datetime) -> bool:
    if not user.get("sleep_mode_enabled"):
        return False
    sleep_start = user.get("sleep_target_sleep") or user.get("sleep_time") or "23:00"
    sleep_end = user.get("sleep_target_wake") or user.get("wake_up_time") or "08:00"
    start_min = _hhmm_to_min(sleep_start)
    end_min = _hhmm_to_min(sleep_end)
    if start_min is None or end_min is None:
        return False
    tzinfo = tzinfo_from_string(user.get("timezone", "UTC"))
    local_dt = now_utc.replace(tzinfo=datetime.timezone.utc).astimezone(tzinfo)
    local_min = local_dt.hour * 60 + local_dt.minute
    if start_min == end_min:
        return True
    if start_min < end_min:
        return start_min <= local_min < end_min
    return local_min >= start_min or local_min < end_min


def _write_heartbeat_file(hb_dir: str, payload: dict) -> None:
    hb_path = os.path.join(hb_dir, "bot_heartbeat.json")
    tmp_path = f"{hb_path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    os.replace(tmp_path, hb_path)


def in_evening_window(now_m: int, sleep_m: int, *, lead_start: int = 45, lead_end: int = 15) -> bool:
    """Проверить, попадает ли локальная минута в вечернее окно закрытия дня перед сном."""
    ev_start = (sleep_m - lead_start) % 1440
    ev_end = (sleep_m - lead_end) % 1440
    if ev_start <= ev_end:
        return ev_start <= now_m <= ev_end
    return now_m >= ev_start or now_m <= ev_end
