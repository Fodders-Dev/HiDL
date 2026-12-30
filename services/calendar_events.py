"""Единый CRUD, поиск, свободные слоты и запросы занятости событий календаря."""

from __future__ import annotations

import datetime
import secrets
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from config import GoogleCalendarSettings
from services.calendar_gcal import (
    _GCAL_API_GETTER,
    _GCAL_API_PATCHER,
    _GCAL_API_POSTER,
    _OAUTH_EXCHANGER,
)
from services.calendar_ics import _naive_utc
from utils.texts import ru_stem
from utils.time import local_date_str, parse_hhmm, tzinfo_from_string


def _hub():
    import services.calendar_service as _mod

    return _mod


async def create_unified_event(
    db,
    user: Dict[str, Any],
    *,
    title: str,
    event_date: str,
    start_time: str,
    end_time: str,
    location: str = "",
    description: str = "",
    category: str = "manual",
    push_to_google: bool = True,
    poster: Optional[_GCAL_API_POSTER] = None,
    token_exchanger: Optional[_OAUTH_EXCHANGER] = None,
    settings: Optional[GoogleCalendarSettings] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Создать событие (в Google Calendar по OAuth, либо локально в schedule_events)."""
    hub = _hub()
    now = _naive_utc(now_utc)
    user_id = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    clean_title = (title or "").strip() or "Событие"

    conns = await hub.repo.list_user_calendar_connections(db, user_id, enabled_only=True)
    oauth_conn = next((c for c in conns if c.get("provider") == "google_oauth"), None)
    cfg = settings or hub.get_gcal_settings()

    google_error = ""
    if push_to_google and oauth_conn and (poster is not None or cfg.oauth_configured or oauth_conn.get("access_token")):
        try:
            access_token = await hub._ensure_valid_google_token(
                db, oauth_conn, settings=cfg, token_exchanger=token_exchanger, now_utc=now
            )
            if not access_token:
                raise RuntimeError("Нет access_token Google")
            st_t = parse_hhmm(start_time) or datetime.time(9, 0)
            en_t = parse_hhmm(end_time) or datetime.time(10, 0)
            d_obj = datetime.date.fromisoformat(event_date)
            tzinfo = tzinfo_from_string(tz)
            st_iso = datetime.datetime.combine(d_obj, st_t, tzinfo).isoformat()
            en_iso = datetime.datetime.combine(d_obj, en_t, tzinfo).isoformat()
            cal_id = str(oauth_conn.get("calendar_id") or "primary").strip() or "primary"
            api_post = poster or hub._default_gcal_post
            body: Dict[str, Any] = {
                "summary": clean_title,
                "start": {"dateTime": st_iso},
                "end": {"dateTime": en_iso},
            }
            if location:
                body["location"] = location.strip()
            if description:
                body["description"] = description.strip()
            if "/" in tz:
                body["start"]["timeZone"] = tz
                body["end"]["timeZone"] = tz

            created = await api_post(
                f"https://www.googleapis.com/calendar/v3/calendars/{cal_id}/events",
                access_token,
                body,
            )
            google_event_id = str(created.get("id") or "").strip()
            ext_uid = str(created.get("iCalUID") or google_event_id or f"gcal_{secrets.token_hex(6)}")
            cached = await hub.repo.upsert_single_calendar_event(
                db,
                user_id,
                "google_oauth",
                {
                    "external_uid": ext_uid,
                    "event_date": event_date,
                    "start_time": st_t.strftime("%H:%M"),
                    "end_time": en_t.strftime("%H:%M"),
                    "is_all_day": 0,
                    "title": clean_title,
                    "location": location.strip(),
                    "description": description.strip(),
                    "is_busy": 1,
                },
            )
            return {
                "ok": True,
                "storage": "google_oauth",
                "google_synced": True,
                "google_event_id": google_event_id,
                "google_error": "",
                "event": cached,
            }
        except Exception as exc:  # noqa: BLE001
            google_error = f"Google Calendar недоступен ({exc.__class__.__name__}), сохранила локально."

    ev_id = await hub.repo.create_schedule_event(
        db,
        user_id=user_id,
        event_date=event_date,
        start_time=start_time,
        end_time=end_time,
        title=clean_title,
        category=category,
        source="manual",
    )
    return {
        "ok": True,
        "storage": "local",
        "google_synced": False,
        "google_event_id": "",
        "google_error": google_error,
        "event": {
            "id": ev_id,
            "source": "manual",
            "event_date": event_date,
            "start_time": start_time,
            "end_time": end_time,
            "is_all_day": 0,
            "title": clean_title,
            "location": location.strip(),
            "description": description.strip(),
            "is_busy": 1,
        },
    }


def _fmt_utc_iso_z(dt: Optional[datetime.datetime]) -> str:
    if dt is None:
        return ""
    return _naive_utc(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


def _event_row_to_utc_pair(
    row: Dict[str, Any], tz_str: str
) -> Tuple[Optional[datetime.datetime], Optional[datetime.datetime]]:
    ev_date_raw = str(row.get("event_date") or "").strip()
    if not ev_date_raw:
        return None, None
    try:
        d_obj = datetime.date.fromisoformat(ev_date_raw[:10])
    except ValueError:
        return None, None
    tzinfo = tzinfo_from_string(tz_str or "UTC")
    if row.get("is_all_day"):
        s_local = datetime.datetime.combine(d_obj, datetime.time(0, 0), tzinfo)
        e_local = s_local + datetime.timedelta(days=1)
        return _naive_utc(s_local), _naive_utc(e_local)
    st_t = parse_hhmm(str(row.get("start_time") or "09:00")) or datetime.time(9, 0)
    en_t = parse_hhmm(str(row.get("end_time") or ""))
    s_local = datetime.datetime.combine(d_obj, st_t, tzinfo)
    if en_t is None:
        e_local = s_local + datetime.timedelta(hours=1)
    else:
        e_local = datetime.datetime.combine(d_obj, en_t, tzinfo)
        if e_local <= s_local:
            e_local += datetime.timedelta(days=1)
    return _naive_utc(s_local), _naive_utc(e_local)


def _matches_event_query(row: Dict[str, Any], query: str) -> bool:
    hub = _hub()
    q = str(query or "").strip().casefold()
    if not q:
        return True
    hay = " ".join(
        str(row.get(k) or "") for k in ("title", "description", "location")
    ).casefold()
    if q in hay:
        return True
    tokens = [t.strip(".,!?:;\"'()[]{}") for t in q.split()]
    tokens = [t for t in tokens if len(t) >= 2]
    if not tokens:
        return True
    return all((ru_stem(t) or t) in hay for t in tokens)


async def search_events(
    db,
    user: Dict[str, Any],
    query: str = "",
    *,
    start_utc: Optional[datetime.datetime] = None,
    end_utc: Optional[datetime.datetime] = None,
    limit: int = 15,
) -> List[Dict[str, Any]]:
    """Поиск событий пользователя строго по владельцу (calendar_events + локальные schedule_events)."""
    hub = _hub()
    user_id = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    s_bound = _naive_utc(start_utc) if start_utc is not None else None
    e_bound = _naive_utc(end_utc) if end_utc is not None else None

    date_from = None
    date_to = None
    if s_bound is not None:
        d_from = datetime.date.fromisoformat(local_date_str(s_bound, tz)) - datetime.timedelta(days=1)
        date_from = d_from.isoformat()
    if e_bound is not None:
        d_to = datetime.date.fromisoformat(local_date_str(e_bound, tz)) + datetime.timedelta(days=1)
        date_to = d_to.isoformat()

    ext_rows = await hub.repo.list_calendar_events_for_search(
        db, user_id, start_date=date_from, end_date=date_to
    )
    local_rows = await hub.repo.list_schedule_events_for_search(
        db, user_id, start_date=date_from, end_date=date_to
    )

    results: List[Dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    candidates: List[tuple[Dict[str, Any], str]] = [
        (r, str(r.get("source") or "google_oauth")) for r in ext_rows
    ] + [(r, "local") for r in local_rows]

    for row, row_storage in candidates:
        ev_date = str(row.get("event_date") or "")
        st_time = str(row.get("start_time") or "00:00")
        t_norm = str(row.get("title") or "").strip().casefold()
        dedup_key = (ev_date, st_time, t_norm)
        if row_storage == "local" and dedup_key in seen:
            continue
        if not _matches_event_query(row, query):
            continue
        ev_s_utc, ev_e_utc = _event_row_to_utc_pair(row, tz)
        if ev_s_utc is None or ev_e_utc is None:
            continue
        if s_bound is not None and ev_e_utc <= s_bound:
            continue
        if e_bound is not None and ev_s_utc >= e_bound:
            continue
        seen.add(dedup_key)
        src = str(row.get("source") or row_storage)
        g_id = str(row.get("external_uid") or "") if src == "google_oauth" else ""
        results.append(
            {
                "id": int(row["id"]),
                "title": str(row.get("title") or "Событие"),
                "start_utc": _fmt_utc_iso_z(ev_s_utc),
                "end_utc": _fmt_utc_iso_z(ev_e_utc),
                "event_date": ev_date,
                "start_time": st_time,
                "end_time": str(row.get("end_time") or st_time),
                "location": str(row.get("location") or ""),
                "description": str(row.get("description") or ""),
                "source": src,
                "google_event_id": g_id,
                "storage": row_storage,
                "is_all_day": int(row.get("is_all_day") or 0),
                "is_busy": int(row.get("is_busy", 1) if row.get("is_busy") is not None else 1),
            }
        )

    results.sort(key=lambda x: (x["start_utc"], x["title"].casefold(), x["id"]))
    return results[: max(1, int(limit))]


async def find_free_slots(
    db,
    user: Dict[str, Any],
    date_str: str,
    *,
    duration_min: int = 60,
    after_hhmm: str = "",
    before_hhmm: str = "",
    limit: int = 6,
) -> List[Dict[str, Any]]:
    """Найти свободные окна на дату строго для владельца (учитывает wake/sleep, TZ и занятые события)."""
    hub = _hub()
    raw_date = str(date_str or "").strip()[:10]
    try:
        d_obj = datetime.date.fromisoformat(raw_date)
    except ValueError:
        return []

    min_dur = max(15, int(duration_min or 60))
    tz = str(user.get("timezone") or "UTC")
    tzinfo = tzinfo_from_string(tz)

    wake_t = parse_hhmm(str(user.get("wake_up_time") or "08:00")) or datetime.time(8, 0)
    sleep_t = parse_hhmm(str(user.get("sleep_time") or "23:00")) or datetime.time(23, 0)
    overnight = sleep_t <= wake_t

    win_start_local = datetime.datetime.combine(d_obj, wake_t, tzinfo)
    win_end_local = datetime.datetime.combine(d_obj, sleep_t, tzinfo)
    if overnight:
        win_end_local += datetime.timedelta(days=1)

    if str(after_hhmm or "").strip():
        after_t = parse_hhmm(str(after_hhmm).strip())
        if after_t is not None:
            after_local = datetime.datetime.combine(d_obj, after_t, tzinfo)
            if overnight and after_t < wake_t and after_t <= sleep_t:
                after_local += datetime.timedelta(days=1)
            win_start_local = max(win_start_local, after_local)

    if str(before_hhmm or "").strip():
        before_t = parse_hhmm(str(before_hhmm).strip())
        if before_t is not None:
            before_local = datetime.datetime.combine(d_obj, before_t, tzinfo)
            if overnight and before_t <= sleep_t:
                before_local += datetime.timedelta(days=1)
            win_end_local = min(win_end_local, before_local)

    win_start_utc = _naive_utc(win_start_local)
    win_end_utc = _naive_utc(win_end_local)
    if (win_end_utc - win_start_utc) < datetime.timedelta(minutes=min_dur):
        return []

    events = await hub.search_events(
        db,
        user,
        "",
        start_utc=win_start_utc,
        end_utc=win_end_utc,
        limit=200,
    )

    busy: List[Tuple[datetime.datetime, datetime.datetime]] = []
    for ev in events:
        if ev.get("is_all_day") or not ev.get("is_busy", 1):
            continue
        s_raw = str(ev.get("start_utc") or "").rstrip("Z")
        e_raw = str(ev.get("end_utc") or "").rstrip("Z")
        try:
            ev_s = _naive_utc(datetime.datetime.fromisoformat(s_raw))
            ev_e = _naive_utc(datetime.datetime.fromisoformat(e_raw))
        except ValueError:
            continue
        clip_s = max(win_start_utc, ev_s)
        clip_e = min(win_end_utc, ev_e)
        if clip_e > clip_s:
            busy.append((clip_s, clip_e))

    busy.sort(key=lambda pair: (pair[0], pair[1]))
    merged: List[Tuple[datetime.datetime, datetime.datetime]] = []
    for s_dt, e_dt in busy:
        if merged and s_dt <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e_dt))
        else:
            merged.append((s_dt, e_dt))

    free_slots: List[Dict[str, Any]] = []
    cursor = win_start_utc
    for b_s, b_e in [*merged, (win_end_utc, win_end_utc)]:
        if b_s > cursor:
            gap_min = int((b_s - cursor).total_seconds() // 60)
            if gap_min >= min_dur:
                gap_s_loc = cursor.replace(tzinfo=datetime.timezone.utc).astimezone(tzinfo)
                gap_e_loc = b_s.replace(tzinfo=datetime.timezone.utc).astimezone(tzinfo)
                free_slots.append(
                    {
                        "date": d_obj.isoformat(),
                        "start_hhmm": gap_s_loc.strftime("%H:%M"),
                        "end_hhmm": gap_e_loc.strftime("%H:%M"),
                        "duration_min": gap_min,
                        "start_utc": _fmt_utc_iso_z(cursor),
                        "end_utc": _fmt_utc_iso_z(b_s),
                    }
                )
                if len(free_slots) >= max(1, int(limit)):
                    break
        if b_e > cursor:
            cursor = b_e

    return free_slots


async def reschedule_unified_event(
    db,
    user: Dict[str, Any],
    event_id: int,
    *,
    new_start_utc: datetime.datetime,
    new_end_utc: Optional[datetime.datetime] = None,
    new_title: Optional[str] = None,
    new_location: Optional[str] = None,
    new_description: Optional[str] = None,
    storage: Optional[str] = None,
    patcher: Optional[_GCAL_API_PATCHER] = None,
    getter: Optional[_GCAL_API_GETTER] = None,
    token_exchanger: Optional[_OAUTH_EXCHANGER] = None,
    settings: Optional[GoogleCalendarSettings] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Перенести событие пользователя локально и (если Google OAuth) выполнить PATCH в Google Calendar."""
    hub = _hub()
    user_id = int(user["id"])
    tz = str(user.get("timezone") or "UTC")
    tzinfo = tzinfo_from_string(tz)
    now = _naive_utc(now_utc)

    existing: Optional[Dict[str, Any]] = None
    row_table = "calendar_events"
    if storage == "local":
        existing = await hub.repo.get_schedule_event(db, user_id, int(event_id))
        row_table = "schedule_events"
    else:
        existing = await hub.repo.get_calendar_event(db, user_id, int(event_id))
        if existing is None and storage is None:
            existing = await hub.repo.get_schedule_event(db, user_id, int(event_id))
            row_table = "schedule_events"

    if not existing:
        return {"ok": False, "error": "Событие не найдено."}

    orig_s_utc, orig_e_utc = _event_row_to_utc_pair(existing, tz)
    if orig_s_utc is not None and orig_e_utc is not None and orig_e_utc > orig_s_utc:
        duration = orig_e_utc - orig_s_utc
    else:
        duration = datetime.timedelta(hours=1)

    target_start_utc = _naive_utc(new_start_utc)
    if new_end_utc is not None:
        target_end_utc = _naive_utc(new_end_utc)
        if target_end_utc <= target_start_utc:
            target_end_utc = target_start_utc + duration
    else:
        target_end_utc = target_start_utc + duration

    start_local = target_start_utc.replace(tzinfo=datetime.timezone.utc).astimezone(tzinfo)
    end_local = target_end_utc.replace(tzinfo=datetime.timezone.utc).astimezone(tzinfo)
    new_event_date = start_local.date().isoformat()
    new_start_time = start_local.strftime("%H:%M")
    new_end_time = end_local.strftime("%H:%M")

    if row_table == "calendar_events":
        updated = await hub.repo.update_calendar_event_fields(
            db,
            user_id,
            int(event_id),
            event_date=new_event_date,
            start_time=new_start_time,
            end_time=new_end_time,
            title=new_title,
            location=new_location,
            description=new_description,
        )
        row_storage = str(existing.get("source") or "google_oauth")
    else:
        updated = await hub.repo.update_schedule_event_fields(
            db,
            user_id,
            int(event_id),
            event_date=new_event_date,
            start_time=new_start_time,
            end_time=new_end_time,
            title=new_title,
        )
        row_storage = "local"

    if not updated:
        return {"ok": False, "error": "Событие не найдено."}

    gcal_synced = False
    gcal_error = ""
    google_event_id = str(updated.get("external_uid") or "") if row_storage == "google_oauth" else ""

    if row_table == "calendar_events" and row_storage == "google_oauth" and google_event_id:
        conns = await hub.repo.list_user_calendar_connections(db, user_id, enabled_only=True)
        oauth_conn = next((c for c in conns if c.get("provider") == "google_oauth"), None)
        cfg = settings or hub.get_gcal_settings()
        if oauth_conn and (patcher is not None or cfg.oauth_configured or oauth_conn.get("access_token")):
            try:
                access_token = await hub._ensure_valid_google_token(
                    db, oauth_conn, settings=cfg, token_exchanger=token_exchanger, now_utc=now
                )
                if not access_token:
                    raise RuntimeError("Нет access_token Google")
                cal_id = str(oauth_conn.get("calendar_id") or "primary").strip() or "primary"
                remote_id = google_event_id
                if patcher is None and "@" in remote_id:
                    api_get = getter or hub._default_gcal_get
                    listed = await api_get(
                        f"https://www.googleapis.com/calendar/v3/calendars/{cal_id}/events",
                        access_token,
                        {"iCalUID": remote_id, "singleEvents": "true", "maxResults": "1"},
                    )
                    items = listed.get("items") if isinstance(listed, dict) else None
                    if isinstance(items, list) and items and isinstance(items[0], dict) and items[0].get("id"):
                        remote_id = str(items[0]["id"]).strip()
                    else:
                        raise RuntimeError("Событие не найдено в Google Calendar по iCalUID")
                body: Dict[str, Any] = {
                    "start": {"dateTime": start_local.isoformat()},
                    "end": {"dateTime": end_local.isoformat()},
                }
                if "/" in tz:
                    body["start"]["timeZone"] = tz
                    body["end"]["timeZone"] = tz
                if new_title is not None:
                    body["summary"] = str(updated.get("title") or "Событие")
                if new_location is not None:
                    body["location"] = str(updated.get("location") or "")
                if new_description is not None:
                    body["description"] = str(updated.get("description") or "")

                api_patch = patcher or hub._default_gcal_patch
                await api_patch(
                    f"https://www.googleapis.com/calendar/v3/calendars/{cal_id}/events/{remote_id}",
                    access_token,
                    body,
                )
                gcal_synced = True
            except Exception as exc:  # noqa: BLE001
                gcal_error = f"Google Calendar недоступен ({exc.__class__.__name__}), обновлено локально."

    return {
        "ok": True,
        "storage": row_storage,
        "gcal_synced": gcal_synced,
        "google_synced": gcal_synced,
        "gcal_error": gcal_error,
        "google_event_id": google_event_id,
        "event": {
            "id": int(updated["id"]),
            "title": str(updated.get("title") or "Событие"),
            "start_utc": _fmt_utc_iso_z(target_start_utc),
            "end_utc": _fmt_utc_iso_z(target_end_utc),
            "event_date": new_event_date,
            "start_time": new_start_time,
            "end_time": new_end_time,
            "location": str(updated.get("location") or ""),
            "description": str(updated.get("description") or ""),
            "source": str(updated.get("source") or row_storage),
            "google_event_id": google_event_id,
        },
    }


async def delete_unified_event(
    db,
    user: Dict[str, Any],
    *,
    storage: str,
    event_id: Optional[int] = None,
    google_event_id: str = "",
    external_uid: str = "",
    event_date: str = "",
    start_time: str = "",
    deleter: Optional[Callable[[str, str], Awaitable[None]]] = None,
    token_exchanger: Optional[_OAUTH_EXCHANGER] = None,
    settings: Optional[GoogleCalendarSettings] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> bool:
    """Удалить событие локально (schedule_events) и при необходимости из Google Calendar (для Undo)."""
    hub = _hub()
    user_id = int(user["id"])
    now = _naive_utc(now_utc)
    if storage == "google_oauth":
        if event_id:
            await db.execute(
                "DELETE FROM calendar_events WHERE id = ? AND user_id = ? AND source = 'google_oauth'",
                (int(event_id), user_id),
            )
        elif external_uid and event_date and start_time:
            await db.execute(
                """
                DELETE FROM calendar_events
                WHERE user_id = ? AND source = 'google_oauth'
                  AND external_uid = ? AND event_date = ? AND start_time = ?
                """,
                (user_id, external_uid, event_date, start_time),
            )
        await db.commit()

        if google_event_id:
            conns = await hub.repo.list_user_calendar_connections(db, user_id, enabled_only=True)
            oauth_conn = next((c for c in conns if c.get("provider") == "google_oauth"), None)
            if oauth_conn:
                try:
                    cfg = settings or hub.get_gcal_settings()
                    access_token = await hub._ensure_valid_google_token(
                        db, oauth_conn, settings=cfg, token_exchanger=token_exchanger, now_utc=now
                    )
                    if access_token:
                        cal_id = str(oauth_conn.get("calendar_id") or "primary").strip() or "primary"
                        api_del = deleter or hub._default_gcal_delete
                        await api_del(
                            f"https://www.googleapis.com/calendar/v3/calendars/{cal_id}/events/{google_event_id}",
                            access_token,
                        )
                except Exception:
                    pass
        return True

    if event_id:
        await hub.repo.delete_schedule_event(db, user_id, int(event_id))
        return True
    return False


def _merge_unified_events(
    ext_rows: List[Dict[str, Any]],
    local_rows: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    merged: List[Dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for row in ext_rows:
        d = str(row.get("event_date") or "")
        st = str(row.get("start_time") or "00:00")
        t_norm = str(row.get("title") or "").strip().casefold()
        seen.add((d, st, t_norm))
        merged.append({**row, "is_external": True})

    for row in local_rows:
        d = str(row.get("event_date") or "")
        st = str(row.get("start_time") or "00:00")
        t_norm = str(row.get("title") or "").strip().casefold()
        if (d, st, t_norm) in seen:
            continue
        seen.add((d, st, t_norm))
        merged.append(
            {
                "id": row.get("id"),
                "user_id": row.get("user_id"),
                "source": row.get("source") or "manual",
                "external_uid": f"local:{row.get('id')}",
                "event_date": d,
                "start_time": st,
                "end_time": str(row.get("end_time") or st),
                "is_all_day": 0,
                "title": str(row.get("title") or "Событие"),
                "location": "",
                "description": "",
                "is_busy": 1,
                "pre_alert_sent": 0,
                "is_external": False,
            }
        )

    merged.sort(
        key=lambda e: (
            str(e.get("event_date") or ""),
            0 if e.get("is_all_day") else 1,
            str(e.get("start_time") or "00:00"),
        )
    )
    return merged


async def get_unified_events_range(
    db,
    user_id: int,
    start_date: str,
    end_date: str,
) -> List[Dict[str, Any]]:
    """Вернуть объединённый список событий (внешний календарь + локальные) в диапазоне дат."""
    hub = _hub()
    ext = await hub.repo.list_calendar_events_range(db, user_id, start_date, end_date)
    loc = await hub.repo.list_schedule_events_range(db, user_id, start_date, end_date)
    return _merge_unified_events(ext, loc)


async def get_unified_events_for_date(
    db,
    user_id: int,
    local_date: str,
) -> List[Dict[str, Any]]:
    """Вернуть объединённый список событий на конкретную дату."""
    return await _hub().get_unified_events_range(db, user_id, local_date, local_date)


def _event_utc_bounds(
    event: Dict[str, Any],
    tz_str: str,
) -> Optional[Tuple[datetime.datetime, datetime.datetime]]:
    if event.get("is_all_day"):
        return None
    d_str = str(event.get("event_date") or "")
    st_t = parse_hhmm(str(event.get("start_time") or ""))
    en_t = parse_hhmm(str(event.get("end_time") or ""))
    if not d_str or st_t is None or en_t is None:
        return None
    try:
        d_obj = datetime.date.fromisoformat(d_str)
    except ValueError:
        return None
    tzinfo = tzinfo_from_string(tz_str or "UTC")
    st_loc = datetime.datetime.combine(d_obj, st_t, tzinfo)
    en_loc = datetime.datetime.combine(d_obj, en_t, tzinfo)
    if en_loc <= st_loc:
        return None
    st_utc = st_loc.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    en_utc = en_loc.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return st_utc, en_utc


async def get_upcoming_or_active_busy_event(
    db,
    user: Dict[str, Any],
    now_utc: Optional[datetime.datetime] = None,
    *,
    lookahead_minutes: int = 0,
) -> Optional[Dict[str, Any]]:
    """Вернуть занятое событие календаря, идущее сейчас или начинающееся в ближайшие N минут."""
    hub = _hub()
    now = _naive_utc(now_utc)
    tz = str(user.get("timezone") or "UTC")
    local_date = local_date_str(now, tz)
    events = await hub.get_unified_events_for_date(db, int(user["id"]), local_date)
    lookahead = max(0, int(lookahead_minutes or 0))
    window_end = now + datetime.timedelta(minutes=lookahead)
    for ev in events:
        if not ev.get("is_busy", 1) or ev.get("is_all_day"):
            continue
        bounds = _event_utc_bounds(ev, tz)
        if not bounds:
            continue
        st_utc, en_utc = bounds
        if st_utc <= window_end and now < en_utc:
            return {**ev, "start_utc": st_utc, "end_utc": en_utc}
    return None


async def has_past_event_on_date(
    db,
    user: Dict[str, Any],
    local_date: str,
    now_utc: Optional[datetime.datetime] = None,
) -> bool:
    """Проверить, было ли уже сегодня у пользователя событие календаря, начавшееся раньше now."""
    now = _naive_utc(now_utc)
    tz = str(user.get("timezone") or "UTC")
    events = await _hub().get_unified_events_for_date(db, int(user["id"]), local_date)
    for ev in events:
        if ev.get("is_all_day"):
            continue
        bounds = _event_utc_bounds(ev, tz)
        if not bounds:
            continue
        st_utc, _ = bounds
        if st_utc <= now:
            return True
    return False


async def get_active_busy_event(
    db,
    user: Dict[str, Any],
    now_utc: Optional[datetime.datetime] = None,
) -> Optional[Dict[str, Any]]:
    """Проверить, идёт ли у пользователя прямо сейчас занятое событие в календаре."""
    return await _hub().get_upcoming_or_active_busy_event(db, user, now_utc=now_utc, lookahead_minutes=0)
