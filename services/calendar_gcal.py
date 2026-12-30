"""Google OAuth 2.0, транспорт Google Calendar API v3 и синхронизация подключений."""

from __future__ import annotations

import datetime
import secrets
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlencode

import aiohttp

from config import GoogleCalendarSettings
from services.calendar_ics import _ICS_FETCHER, _naive_utc
from utils.time import local_date_str, tzinfo_from_string

_OAUTH_EXCHANGER = Callable[[Dict[str, str]], Awaitable[Dict[str, Any]]]
_GCAL_API_GETTER = Callable[[str, str, Dict[str, str]], Awaitable[Dict[str, Any]]]
_GCAL_API_POSTER = Callable[[str, str, Dict[str, Any]], Awaitable[Dict[str, Any]]]
_GCAL_API_PATCHER = Callable[[str, str, Dict[str, Any]], Awaitable[Dict[str, Any]]]


def _hub():
    import services.calendar_service as _mod

    return _mod


async def _default_oauth_exchange(payload: Dict[str, str]) -> Dict[str, Any]:
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post("https://oauth2.googleapis.com/token", data=payload) as resp:
            data = await resp.json(content_type=None)
            if resp.status >= 400 or not isinstance(data, dict) or data.get("error"):
                err = data.get("error_description") or data.get("error") if isinstance(data, dict) else f"HTTP {resp.status}"
                raise RuntimeError(f"Google OAuth error: {err}")
            return data


async def _default_gcal_get(url: str, access_token: str, params: Dict[str, str]) -> Dict[str, Any]:
    timeout = aiohttp.ClientTimeout(total=15)
    headers = {"Authorization": f"Bearer {access_token}"}
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url, headers=headers, params=params) as resp:
            data = await resp.json(content_type=None)
            if resp.status >= 400 or not isinstance(data, dict):
                raise RuntimeError(f"Google Calendar GET HTTP {resp.status}")
            return data


async def _default_gcal_post(url: str, access_token: str, body: Dict[str, Any]) -> Dict[str, Any]:
    timeout = aiohttp.ClientTimeout(total=15)
    headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(url, headers=headers, json=body) as resp:
            data = await resp.json(content_type=None)
            if resp.status >= 400 or not isinstance(data, dict):
                raise RuntimeError(f"Google Calendar POST HTTP {resp.status}")
            return data


async def _default_gcal_patch(url: str, access_token: str, body: Dict[str, Any]) -> Dict[str, Any]:
    timeout = aiohttp.ClientTimeout(total=15)
    headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.patch(url, headers=headers, json=body) as resp:
            data = await resp.json(content_type=None)
            if resp.status >= 400 or not isinstance(data, dict):
                raise RuntimeError(f"Google Calendar PATCH HTTP {resp.status}")
            return data


async def _default_gcal_delete(url: str, access_token: str) -> None:
    timeout = aiohttp.ClientTimeout(total=15)
    headers = {"Authorization": f"Bearer {access_token}"}
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.delete(url, headers=headers) as resp:
            if resp.status in {200, 204, 404, 410}:
                return
            raise RuntimeError(f"Google Calendar DELETE HTTP {resp.status}")


def _map_google_api_items(
    items: List[Dict[str, Any]],
    tz_str: str,
    window_start: datetime.date,
    window_end: datetime.date,
) -> List[Dict[str, Any]]:
    target_tz = tzinfo_from_string(tz_str or "UTC")
    out: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict) or item.get("status") == "cancelled":
            continue
        uid = str(item.get("iCalUID") or item.get("id") or "").strip()
        if not uid:
            continue
        title = str(item.get("summary") or "Событие").strip() or "Событие"
        location = str(item.get("location") or "").strip()
        description = str(item.get("description") or "").strip()[:500]
        start_obj = item.get("start") or {}
        end_obj = item.get("end") or {}
        transp = str(item.get("transparency") or "opaque").lower()

        if start_obj.get("date") and not start_obj.get("dateTime"):
            try:
                s_d = datetime.date.fromisoformat(str(start_obj["date"])[:10])
                e_d = datetime.date.fromisoformat(str(end_obj.get("date") or start_obj["date"])[:10])
            except ValueError:
                continue
            span = max(1, (e_d - s_d).days)
            for off in range(span):
                d_cur = s_d + datetime.timedelta(days=off)
                if window_start <= d_cur <= window_end:
                    out.append(
                        {
                            "external_uid": uid,
                            "event_date": d_cur.isoformat(),
                            "start_time": "00:00",
                            "end_time": "23:59",
                            "is_all_day": 1,
                            "title": title,
                            "location": location,
                            "description": description,
                            "is_busy": 0,
                        }
                    )
            continue

        raw_st = str(start_obj.get("dateTime") or "").strip()
        raw_en = str(end_obj.get("dateTime") or "").strip()
        if not raw_st:
            continue
        try:
            st_dt = datetime.datetime.fromisoformat(raw_st.replace("Z", "+00:00"))
            if st_dt.tzinfo is None:
                st_dt = st_dt.replace(tzinfo=target_tz)
            en_dt = (
                datetime.datetime.fromisoformat(raw_en.replace("Z", "+00:00"))
                if raw_en
                else st_dt + datetime.timedelta(hours=1)
            )
            if en_dt.tzinfo is None:
                en_dt = en_dt.replace(tzinfo=target_tz)
        except ValueError:
            continue

        loc_st = st_dt.astimezone(target_tz)
        loc_en = en_dt.astimezone(target_tz)
        ev_date = loc_st.date()
        if window_start <= ev_date <= window_end:
            out.append(
                {
                    "external_uid": uid,
                    "event_date": ev_date.isoformat(),
                    "start_time": loc_st.strftime("%H:%M"),
                    "end_time": loc_en.strftime("%H:%M") if loc_en.date() == ev_date else "23:59",
                    "is_all_day": 0,
                    "title": title,
                    "location": location,
                    "description": description,
                    "is_busy": 0 if transp == "transparent" else 1,
                    **(
                        {
                            "alert_end_utc": en_dt.astimezone(datetime.timezone.utc)
                            .replace(tzinfo=None)
                            .isoformat()
                        }
                        if loc_en.date() != ev_date
                        else {}
                    ),
                }
            )
    return out


async def _ensure_valid_google_token(
    db,
    conn_row: Dict[str, Any],
    *,
    settings: Optional[GoogleCalendarSettings] = None,
    token_exchanger: Optional[_OAUTH_EXCHANGER] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> str:
    hub = _hub()
    now = _naive_utc(now_utc)
    access_token = str(conn_row.get("access_token") or "").strip()
    refresh_token = str(conn_row.get("refresh_token") or "").strip()
    expires_raw = str(conn_row.get("token_expires_at") or "").strip()

    still_valid = False
    if access_token and expires_raw:
        try:
            exp_dt = _naive_utc(datetime.datetime.fromisoformat(expires_raw))
            still_valid = (exp_dt - now).total_seconds() > 120
        except ValueError:
            still_valid = False
    elif access_token and not refresh_token:
        still_valid = True

    if still_valid:
        return access_token

    if not refresh_token:
        return access_token

    cfg = settings or hub.get_gcal_settings()
    if not cfg.oauth_configured and token_exchanger is None:
        return access_token

    exchanger = token_exchanger or hub._default_oauth_exchange
    tok_data = await exchanger(
        {
            "client_id": cfg.client_id,
            "client_secret": cfg.client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    )
    new_access = str(tok_data.get("access_token") or "").strip()
    if not new_access:
        raise RuntimeError("Не удалось обновить access_token Google")
    expires_in = int(tok_data.get("expires_in") or 3600)
    new_exp = (now + datetime.timedelta(seconds=expires_in)).isoformat()
    await hub.repo.update_calendar_connection_sync(
        db,
        int(conn_row["id"]),
        access_token=new_access,
        token_expires_at=new_exp,
    )
    return new_access


async def sync_ics_connection(
    db,
    user: Dict[str, Any],
    conn_row: Dict[str, Any],
    *,
    fetcher: Optional[_ICS_FETCHER] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Синхронизировать одно .ics-подключение в окно [-1..+14] дней."""
    hub = _hub()
    now = _naive_utc(now_utc)
    tz = str(user.get("timezone") or "UTC")
    today_local = datetime.date.fromisoformat(local_date_str(now, tz))
    w_start = today_local - datetime.timedelta(days=1)
    w_end = today_local + datetime.timedelta(days=14)

    url = str(conn_row.get("ics_url") or "").strip()
    ok_url, err_msg = hub.validate_ics_url(url)
    if not ok_url:
        await hub.repo.update_calendar_connection_sync(db, int(conn_row["id"]), last_error=err_msg)
        return {"ok": False, "provider": "ics", "count": 0, "error": err_msg}

    fn = fetcher or hub._default_fetch_ics
    try:
        ics_text = await fn(url)
        events = hub.parse_ics_events(ics_text, tz, w_start, w_end)
        count = await hub.repo.replace_calendar_events_window(
            db,
            int(user["id"]),
            "ics",
            w_start.isoformat(),
            w_end.isoformat(),
            events,
        )
        await hub.repo.update_calendar_connection_sync(
            db, int(conn_row["id"]), last_sync_at=now.isoformat(), last_error=""
        )
        return {"ok": True, "provider": "ics", "count": count, "error": ""}
    except Exception as exc:  # noqa: BLE001
        err_text = f"Ошибка .ics синхронизации ({exc.__class__.__name__})"
        await hub.repo.update_calendar_connection_sync(db, int(conn_row["id"]), last_error=err_text)
        return {"ok": False, "provider": "ics", "count": 0, "error": err_text}


async def sync_google_oauth_connection(
    db,
    user: Dict[str, Any],
    conn_row: Dict[str, Any],
    *,
    settings: Optional[GoogleCalendarSettings] = None,
    token_exchanger: Optional[_OAUTH_EXCHANGER] = None,
    getter: Optional[_GCAL_API_GETTER] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Синхронизировать Google Calendar API v3 по OAuth 2.0 токену."""
    hub = _hub()
    now = _naive_utc(now_utc)
    tz = str(user.get("timezone") or "UTC")
    today_local = datetime.date.fromisoformat(local_date_str(now, tz))
    w_start = today_local - datetime.timedelta(days=1)
    w_end = today_local + datetime.timedelta(days=14)

    cal_id = str(conn_row.get("calendar_id") or "primary").strip() or "primary"
    try:
        access_token = await hub._ensure_valid_google_token(
            db, conn_row, settings=settings, token_exchanger=token_exchanger, now_utc=now
        )
        if not access_token:
            raise RuntimeError("Отсутствует access_token")
        tzinfo = tzinfo_from_string(tz)
        t_min = datetime.datetime.combine(w_start, datetime.time(0, 0), tzinfo).astimezone(datetime.timezone.utc)
        t_max = datetime.datetime.combine(w_end + datetime.timedelta(days=1), datetime.time(0, 0), tzinfo).astimezone(datetime.timezone.utc)
        api_get = getter or hub._default_gcal_get
        data = await api_get(
            f"https://www.googleapis.com/calendar/v3/calendars/{cal_id}/events",
            access_token,
            {
                "singleEvents": "true",
                "orderBy": "startTime",
                "timeMin": t_min.isoformat().replace("+00:00", "Z"),
                "timeMax": t_max.isoformat().replace("+00:00", "Z"),
                "maxResults": "250",
            },
        )
        items = data.get("items") if isinstance(data.get("items"), list) else []
        events = hub._map_google_api_items(items, tz, w_start, w_end)
        count = await hub.repo.replace_calendar_events_window(
            db,
            int(user["id"]),
            "google_oauth",
            w_start.isoformat(),
            w_end.isoformat(),
            events,
        )
        await hub.repo.update_calendar_connection_sync(
            db, int(conn_row["id"]), last_sync_at=now.isoformat(), last_error=""
        )
        return {"ok": True, "provider": "google_oauth", "count": count, "error": ""}
    except Exception as exc:  # noqa: BLE001
        err_text = f"Ошибка Google Calendar sync ({exc.__class__.__name__})"
        await hub.repo.update_calendar_connection_sync(db, int(conn_row["id"]), last_error=err_text)
        return {"ok": False, "provider": "google_oauth", "count": 0, "error": err_text}


async def sync_user_calendars(
    db,
    user: Dict[str, Any],
    *,
    ics_fetcher: Optional[_ICS_FETCHER] = None,
    gcal_getter: Optional[_GCAL_API_GETTER] = None,
    token_exchanger: Optional[_OAUTH_EXCHANGER] = None,
    settings: Optional[GoogleCalendarSettings] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """Синхронизировать все активные подключения календаря для пользователя."""
    hub = _hub()
    now = _naive_utc(now_utc)
    conns = await hub.repo.list_user_calendar_connections(db, int(user["id"]), enabled_only=True)
    results: List[Dict[str, Any]] = []
    total_count = 0
    for c in conns:
        prov = str(c.get("provider") or "")
        if prov == "ics":
            res = await hub.sync_ics_connection(db, user, c, fetcher=ics_fetcher, now_utc=now)
        elif prov == "google_oauth":
            res = await hub.sync_google_oauth_connection(
                db,
                user,
                c,
                settings=settings,
                token_exchanger=token_exchanger,
                getter=gcal_getter,
                now_utc=now,
            )
        else:
            continue
        results.append(res)
        if res.get("ok"):
            total_count += int(res.get("count") or 0)
    return {"connections": len(conns), "synced_events": total_count, "results": results}


async def build_gcal_oauth_start_url(
    db,
    user_id: int,
    *,
    settings: Optional[GoogleCalendarSettings] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Optional[str]:
    """Сгенерировать одноразовую ссылку Google OAuth 2.0 для пользователя."""
    hub = _hub()
    cfg = settings or hub.get_gcal_settings()
    if not cfg.oauth_configured:
        return None
    now = _naive_utc(now_utc)
    state_token = secrets.token_urlsafe(24)
    expires_at = (now + datetime.timedelta(minutes=15)).isoformat()
    await hub.repo.create_gcal_oauth_state(db, user_id, state_token, expires_at)
    query = urlencode(
        {
            "client_id": cfg.client_id,
            "redirect_uri": cfg.redirect_uri,
            "response_type": "code",
            "scope": cfg.scopes,
            "access_type": "offline",
            "prompt": "consent",
            "state": state_token,
        }
    )
    return f"https://accounts.google.com/o/oauth2/v2/auth?{query}"


async def complete_gcal_oauth_callback(
    db,
    *,
    code: str,
    state: str,
    settings: Optional[GoogleCalendarSettings] = None,
    token_exchanger: Optional[_OAUTH_EXCHANGER] = None,
    gcal_getter: Optional[_GCAL_API_GETTER] = None,
    now_utc: Optional[datetime.datetime] = None,
) -> Tuple[bool, str]:
    """Обработать OAuth-колбэк Google, сохранить токены и выполнить первичную синхронизацию."""
    hub = _hub()
    now = _naive_utc(now_utc)
    clean_code = (code or "").strip()
    clean_state = (state or "").strip()
    if not clean_code or not clean_state:
        return False, "Не хватает параметров code или state."

    user_id = await hub.repo.consume_gcal_oauth_state(db, clean_state, now.isoformat())
    if user_id is None:
        return False, "Ссылка авторизации устарела или уже использована."

    cfg = settings or hub.get_gcal_settings()
    if not cfg.oauth_configured and token_exchanger is None:
        return False, "OAuth для Google Calendar не настроен на сервере."

    exchanger = token_exchanger or hub._default_oauth_exchange
    try:
        tok = await exchanger(
            {
                "code": clean_code,
                "client_id": cfg.client_id,
                "client_secret": cfg.client_secret,
                "redirect_uri": cfg.redirect_uri,
                "grant_type": "authorization_code",
            }
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"Не удалось обменять код на токен ({exc.__class__.__name__})."

    access_token = str(tok.get("access_token") or "").strip()
    if not access_token:
        return False, "Google не вернул access_token."
    refresh_token = str(tok.get("refresh_token") or "").strip()
    expires_in = int(tok.get("expires_in") or 3600)
    exp_iso = (now + datetime.timedelta(seconds=expires_in)).isoformat()

    conn_row = await hub.repo.upsert_calendar_connection(
        db,
        user_id,
        "google_oauth",
        label="Google Calendar (OAuth)",
        calendar_id="primary",
        access_token=access_token,
        refresh_token=refresh_token,
        token_expires_at=exp_iso,
        enabled=True,
    )
    user_row = await hub.repo.get_user(db, user_id)
    if user_row:
        await hub.sync_google_oauth_connection(
            db,
            dict(user_row),
            conn_row,
            settings=cfg,
            token_exchanger=exchanger,
            getter=gcal_getter,
            now_utc=now,
        )
    return True, "Google Calendar подключён к HiDL! Можно закрыть страницу и вернуться в Telegram."
