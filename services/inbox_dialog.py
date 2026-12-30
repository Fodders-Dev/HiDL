"""Краткосрочная история диалога, TTL-кэш и гидратация контекста из БД."""

from __future__ import annotations

import datetime
from typing import Any, Optional

_DIALOG_TTL_SEC = 24 * 3600
_DIALOG_MAX_TURNS = 12
_DIALOG_HISTORY: dict[int, list[dict[str, Any]]] = {}


def _hub():
    import services.inbox_service as _mod
    return _mod


def clear_dialog_history(user_id: Optional[int] = None) -> None:
    """Очистить краткосрочную историю диалога (для тестов или сброса контекста)."""
    hist = _hub()._DIALOG_HISTORY
    if user_id is None:
        hist.clear()
    else:
        hist.pop(int(user_id), None)


def _normalize_utc(dt: Optional[datetime.datetime]) -> datetime.datetime:
    cur = dt or datetime.datetime.now(datetime.timezone.utc)
    if cur.tzinfo is None:
        return cur.replace(tzinfo=datetime.timezone.utc)
    return cur.astimezone(datetime.timezone.utc)


def _naive_utc(dt: Optional[datetime.datetime] = None) -> datetime.datetime:
    cur = dt or _hub().utc_now()
    if cur.tzinfo is not None:
        return cur.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return cur


def _get_recent_context(
    user_id: int,
    now_utc: Optional[datetime.datetime] = None,
) -> list[dict[str, Any]]:
    h = _hub()
    now = _normalize_utc(now_utc)
    hist = h._DIALOG_HISTORY
    ttl = h._DIALOG_TTL_SEC
    turns = hist.get(int(user_id), [])
    fresh: list[dict[str, Any]] = []
    for t in turns:
        ts = t.get("ts")
        if isinstance(ts, datetime.datetime):
            ts_norm = _normalize_utc(ts)
            if (now - ts_norm).total_seconds() <= ttl:
                fresh.append(t)
    fresh = fresh[-_DIALOG_MAX_TURNS:]
    if fresh:
        hist[int(user_id)] = fresh
    else:
        hist.pop(int(user_id), None)
    return list(fresh)


async def _load_recent_context(
    db,
    user_id: int,
    now_utc: Optional[datetime.datetime] = None,
) -> list[dict[str, Any]]:
    """Вернуть недавние реплики диалога из кэша или восстановить из БД после рестарта."""
    h = _hub()
    cached = _get_recent_context(user_id, now_utc)
    if cached or db is None:
        return cached
    try:
        db_turns = await h.repo.get_dialog_history(
            db,
            int(user_id),
            max_age_sec=h._DIALOG_TTL_SEC,
            now_utc=_naive_utc(now_utc),
        )
    except Exception:
        return []
    hydrated: list[dict[str, Any]] = []
    for t in db_turns:
        if not isinstance(t, dict):
            continue
        raw_ts = t.get("ts")
        ts_dt: Optional[datetime.datetime] = None
        if isinstance(raw_ts, datetime.datetime):
            ts_dt = _normalize_utc(raw_ts)
        elif raw_ts:
            try:
                ts_dt = _normalize_utc(datetime.datetime.fromisoformat(str(raw_ts).strip().replace("Z", "+00:00")))
            except Exception:
                ts_dt = None
        if ts_dt is None:
            ts_dt = _normalize_utc(now_utc)
        hydrated.append(
            {
                "role": str(t.get("role") or "user"),
                "text": str(t.get("text") or "").strip(),
                "ts": ts_dt,
                "meta": dict(t.get("meta") or {}) if isinstance(t.get("meta"), dict) else {},
            }
        )
    hydrated = hydrated[-_DIALOG_MAX_TURNS:]
    if hydrated:
        h._DIALOG_HISTORY[int(user_id)] = hydrated
    return list(hydrated)


async def _persist_dialog_turns(
    db,
    user_id: int,
    entries: list[tuple[str, str, Optional[dict[str, Any]]]],
    now_utc: Optional[datetime.datetime] = None,
) -> None:
    if not entries:
        return
    h = _hub()
    now_aware = _normalize_utc(now_utc)
    now_naive = _naive_utc(now_aware)
    for role, text, meta in entries:
        _append_dialog_turn(user_id, role, text, now_aware, meta=meta)
    if db is None:
        return
    payload_turns = [
        {
            "role": role,
            "text": (text or "").strip(),
            "ts": now_naive.isoformat(),
            "meta": dict(meta or {}),
        }
        for role, text, meta in entries
        if (text or "").strip()
    ]
    if not payload_turns:
        return
    try:
        await h.repo.append_dialog_turns(
            db,
            int(user_id),
            payload_turns,
            max_turns=_DIALOG_MAX_TURNS,
            max_age_sec=h._DIALOG_TTL_SEC,
            now_utc=now_naive,
        )
    except Exception:
        pass


def record_active_recipe_context(
    user_id: int,
    recipe: dict[str, Any],
    pantry_match: Optional[dict[str, Any]] = None,
    *,
    now_utc: Optional[datetime.datetime] = None,
) -> None:
    """Запомнить в диалоге карточку открытого рецепта для последующих вопросов в чате."""
    title = str(recipe.get("title") or "Рецепт").strip()
    t_min = int(recipe.get("time_minutes") or 15)
    ing_parts = [
        f"{str(i.get('name') or '').strip()} {i.get('qty', '')} {i.get('unit', '')}".strip()
        for i in (recipe.get("ingredients") or [])[:10]
        if isinstance(i, dict) and i.get("name")
    ]
    have_parts = [
        f"{h.get('name')} (в холодильнике: {h.get('pantry_name')})"
        for h in ((pantry_match or {}).get("have") or [])[:8]
        if h.get("name")
    ]
    steps = [str(s).strip() for s in (recipe.get("steps") or [])[:4] if s]
    summary = f"Открыт рецепт «{title}» ({t_min} мин). Ингредиенты: {', '.join(ing_parts)}."
    if have_parts:
        summary += f" Совпадения дома: {', '.join(have_parts)}."
    if steps:
        summary += f" Шаги: {' '.join(steps)}"
    _append_dialog_turn(
        user_id,
        "assistant",
        summary[:900],
        now_utc=now_utc,
        meta={
            "query_type": "recipe_view",
            "recipe_id": str(recipe.get("id") or ""),
            "recipe_title": title,
        },
    )


def _append_dialog_turn(
    user_id: int,
    role: str,
    text: str,
    now_utc: Optional[datetime.datetime] = None,
    meta: Optional[dict[str, Any]] = None,
) -> None:
    now = _normalize_utc(now_utc)
    history = _get_recent_context(user_id, now)
    history.append(
        {
            "role": role,
            "text": (text or "").strip(),
            "ts": now,
            "meta": dict(meta or {}),
        }
    )
    _hub()._DIALOG_HISTORY[int(user_id)] = history[-_DIALOG_MAX_TURNS:]
