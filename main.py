import asyncio
import logging
import os
import sys
import threading
import time

from aiogram.types import BotCommand

from config import get_llm_settings, get_settings, get_stt_settings
from db import repositories as repo
from hidl.app import create_app
from llm_client import close_shared_sessions
from scheduler.reminder import ReminderScheduler

logging.basicConfig(level=logging.INFO)
logging.getLogger("apscheduler.executors.default").setLevel(logging.WARNING)
logging.getLogger("apscheduler.scheduler").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)


class _TelegramPollingNoiseFilter(logging.Filter):
    """Rate-limit repetitive transient Telegram polling errors (e.g. nightly 01:14 UTC maintenance)."""

    _TRANSIENT_MARKERS = (
        "Bad Gateway",
        "Request timeout error",
        "Connection reset by peer",
        "Connection timed out",
        "Flood control exceeded",
        "Sleep for ",
    )

    def __init__(self, cooldown_sec: float = 600.0) -> None:
        super().__init__()
        self._cooldown_sec = cooldown_sec
        self._last_logged: dict[str, float] = {}
        self._lock = threading.Lock()

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        if "Failed to fetch updates" not in msg and not msg.startswith("Sleep for "):
            return True
        matched = next((m for m in self._TRANSIENT_MARKERS if m in msg), None)
        if matched is None:
            return True
        if msg.startswith("Sleep for "):
            key = "sleep_retry"
        else:
            key = f"fetch:{matched}"
        now_m = time.monotonic()
        with self._lock:
            last = self._last_logged.get(key)
            if last is not None and (now_m - last) < self._cooldown_sec:
                return False
            self._last_logged[key] = now_m
        return True


logging.getLogger("aiogram.dispatcher").addFilter(_TelegramPollingNoiseFilter())


def _log_startup_summary() -> None:
    """Log non-secret runtime configuration summary."""
    settings = get_settings(require_bot_token=False)
    llm_cfg = get_llm_settings()
    stt_cfg = get_stt_settings()
    llm_desc = (
        f"{llm_cfg.primary.provider}:{llm_cfg.primary.model}"
        if llm_cfg.enabled and llm_cfg.primary.is_ready
        else "disabled"
    )
    failover_desc = (
        f"{llm_cfg.failover.provider}:{llm_cfg.failover.model}"
        if llm_cfg.failover and llm_cfg.failover.is_ready
        else "none"
    )
    stt_desc = ",".join(r.provider for r in stt_cfg.routes) if stt_cfg.routes else "disabled"
    logger.info(
        "HiDL starting: db=%s llm=%s failover=%s stt=%s",
        settings.database_url,
        llm_desc,
        failover_desc,
        stt_desc,
    )


async def _register_bot_commands(bot) -> None:
    """Register clean Russian Telegram command menu."""
    commands = [
        BotCommand(command="today", description="План дня и прогресс"),
        BotCommand(command="agent", description="Мой день и расписание"),
        BotCommand(command="evening", description="Итоги дня и план на завтра"),
        BotCommand(command="week", description="Итоги недели"),
        BotCommand(command="menu", description="Главное меню"),
        BotCommand(command="wardrobe", description="Умный гардероб и образы"),
        BotCommand(command="vault", description="Память дома и жизни"),
        BotCommand(command="house", description="Общий дом и покупки"),
        BotCommand(command="diary", description="Дневник и заметки"),
        BotCommand(command="pantry", description="Мой холодильник"),
        BotCommand(command="reminders", description="Мои напоминания"),
        BotCommand(command="sleep", description="Режим сна и пауза"),
        BotCommand(command="settings", description="Настройки и профиль"),
        BotCommand(command="feedback", description="Написать автору / баг"),
        BotCommand(command="help", description="Справка и примеры"),
    ]
    try:
        await asyncio.wait_for(bot.set_my_commands(commands), timeout=15.0)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to set bot commands: %s", exc)


async def _shutdown_default_executor_async(
    loop: asyncio.AbstractEventLoop, timeout: float = 3.0
) -> bool:
    """Gracefully shut down asyncio default thread-pool executor without leaving lingering worker threads."""
    executor = getattr(loop, "_default_executor", None)
    if executor is None:
        return False
    try:
        await asyncio.wait_for(loop.shutdown_default_executor(), timeout=timeout)
        return True
    except Exception as exc:
        logger.warning("Async default executor shutdown fallback (%s)", exc)
        return _shutdown_default_executor(loop)


def _shutdown_default_executor(loop: asyncio.AbstractEventLoop) -> bool:
    """Shut down asyncio default thread-pool executor without blocking event-loop teardown."""
    executor = getattr(loop, "_default_executor", None)
    if executor is None:
        return False
    try:
        executor.shutdown(wait=False, cancel_futures=True)
    except TypeError:
        executor.shutdown(wait=False)
    except Exception as exc:
        logger.warning("Default executor shutdown failed: %s", exc)
    try:
        loop._default_executor = None  # noqa: SLF001
    except Exception:
        pass
    return True


def _find_lingering_threads(
    threads: list[threading.Thread] | None = None,
    *,
    main_thread: threading.Thread | None = None,
) -> list[str]:
    """Вернуть имена живых не-главных потоков (включая daemon-воркеры пула)."""
    main_t = main_thread or threading.main_thread()
    items = threads if threads is not None else threading.enumerate()
    alive: list[str] = []
    for t in items:
        if t is main_t or not t.is_alive():
            continue
        name = str(getattr(t, "name", "") or "unnamed")
        kind = "daemon" if getattr(t, "daemon", False) else "non-daemon"
        alive.append(f"{name} ({kind})")
    return alive


async def main(*, exit_on_lingering: bool = True) -> None:
    """
    Точка входа «боевого» бота HiDL.

    Использует общую фабрику приложения, чтобы конфигурация совпадала
    с тестовым/симуляторным режимом.
    """
    _log_startup_summary()
    ctx = await create_app(test_mode=False)

    try:
        recovered = await repo.recover_stuck_inbox_messages(ctx.db_conn, older_than_sec=120)
        if recovered:
            logger.info("Recovered %d stuck inbox_messages on startup", len(recovered))
    except Exception as exc:
        logger.warning("Startup inbox recovery failed: %s", exc)

    scheduler = ReminderScheduler(ctx.bot, ctx.db_conn)
    scheduler.start()
    await _register_bot_commands(ctx.bot)

    try:
        await ctx.dp.start_polling(
            ctx.bot,
            polling_timeout=10,
            handle_signals=True,
            close_bot_session=False,
        )
    finally:
        t_stop = time.monotonic()
        logger.info("HiDL shutting down...")
        await scheduler.stop()
        logger.info("Shutdown step scheduler.stop: %.3fs", time.monotonic() - t_stop)
        loop = asyncio.get_running_loop()
        current = asyncio.current_task()
        pending = [t for t in asyncio.all_tasks() if t is not current and not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            try:
                await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=3.0)
            except Exception as exc:
                logger.warning("Pending task cancellation failed: %s", exc)
        logger.info("Shutdown step pending_tasks(%d): %.3fs", len(pending), time.monotonic() - t_stop)
        try:
            await asyncio.wait_for(ctx.bot.session.close(), timeout=4.0)
        except Exception as exc:
            logger.warning("Bot session close failed: %s", exc)
        try:
            await asyncio.wait_for(close_shared_sessions(), timeout=3.0)
        except Exception as exc:
            logger.warning("Shared session close failed: %s", exc)
        logger.info("Shutdown step http_sessions: %.3fs", time.monotonic() - t_stop)
        try:
            await asyncio.wait_for(ctx.db_conn.close(), timeout=4.0)
        except Exception as exc:
            logger.warning("DB close failed: %s", exc)
        if getattr(ctx.db_conn, "is_alive", None) and ctx.db_conn.is_alive():
            try:
                fut = ctx.db_conn.stop()
                if fut is not None:
                    await asyncio.wait_for(fut, timeout=2.0)
            except Exception as exc:
                logger.warning("aiosqlite stop failed: %s", exc)
        db_thread = getattr(ctx.db_conn, "_thread", None)
        if db_thread is not None and db_thread.is_alive():
            db_thread.join(timeout=2.0)
        logger.info("Shutdown step db_conn: %.3fs", time.monotonic() - t_stop)
        try:
            await asyncio.wait_for(loop.shutdown_asyncgens(), timeout=2.0)
        except Exception as exc:
            logger.warning("shutdown_asyncgens failed: %s", exc)
        await _shutdown_default_executor_async(loop, timeout=3.0)
        lingering = _find_lingering_threads()
        if lingering:
            logger.warning("Threads still alive on shutdown: %s", lingering)
        logger.info("HiDL shutdown complete in %.3fs.", time.monotonic() - t_stop)
        logging.shutdown()
        sys.stdout.flush()
        sys.stderr.flush()
        if exit_on_lingering:
            # В проде все ресурсы (scheduler, HTTP-сессии, SQLite WAL, asyncgens, pool)
            # уже закрыты с явными таймаутами — гарантированно выходим без зависания в
            # asyncio.run/atexit/C-финализаторах (что вызывало stop-sigterm -> SIGKILL).
            os._exit(0)


if __name__ == "__main__":
    asyncio.run(main())
