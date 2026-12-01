import logging
import time

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject, Update

logger = logging.getLogger("hidl.telemetry")


def _describe_message(msg: Message) -> tuple[int | None, str]:
    uid = msg.from_user.id if msg.from_user else None
    text = msg.text or ""
    if text.startswith("/"):
        cmd = text.split()[0].split("@")[0]
        return uid, f"cmd:{cmd}"
    if msg.voice is not None:
        dur = getattr(msg.voice, "duration", 0) or 0
        return uid, f"voice:{int(dur)}s"
    if msg.photo:
        return uid, f"photo:{len(msg.photo)}"
    if msg.document is not None:
        return uid, "document"
    if text:
        return uid, f"text:len={len(text)}"
    if msg.caption:
        return uid, f"caption:len={len(msg.caption)}"
    return uid, "message"


def describe_event(event: TelegramObject) -> tuple[int | None, int | None, str]:
    """Извлечь (update_id, telegram_user_id, safe_kind) без приватного текста и токенов."""
    if isinstance(event, Update):
        upd_id = getattr(event, "update_id", None)
        if event.message is not None:
            uid, kind = _describe_message(event.message)
            return upd_id, uid, kind
        if event.callback_query is not None:
            cb = event.callback_query
            uid = cb.from_user.id if cb.from_user else None
            data = str(cb.data or "")
            prefix = ":".join(data.split(":")[:2]) if data else "none"
            return upd_id, uid, f"cb:{prefix}"
        return upd_id, None, str(getattr(event, "update_type", "update") or "update")
    if isinstance(event, Message):
        uid, kind = _describe_message(event)
        return None, uid, kind
    if isinstance(event, CallbackQuery):
        uid = event.from_user.id if event.from_user else None
        data = str(event.data or "")
        prefix = ":".join(data.split(":")[:2]) if data else "none"
        return None, uid, f"cb:{prefix}"
    return None, None, type(event).__name__


class UpdateTelemetryMiddleware(BaseMiddleware):
    """Приватный лог метаданных апдейта (тип и длительность) без текста и секретов."""

    async def __call__(self, handler, event: TelegramObject, data: dict):
        t0 = time.monotonic()
        upd_id, uid, kind = describe_event(event)
        status = "ok"
        try:
            return await handler(event, data)
        except Exception:
            status = "err"
            raise
        finally:
            ms = int((time.monotonic() - t0) * 1000)
            logger.info(
                "[telemetry] upd=%s uid=%s kind=%s status=%s ms=%d",
                upd_id if upd_id is not None else "-",
                uid if uid is not None else "-",
                kind,
                status,
                ms,
            )
