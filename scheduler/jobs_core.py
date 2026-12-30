"""Core scheduler jobs: heartbeat, guarded runner, hygiene, pulse, calendar, and Desk outbox."""

from __future__ import annotations

import asyncio
import datetime
import html as _html_mod
import os
import time
from typing import Any, Optional

from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from scheduler.helpers import _sleep_window_active, _write_heartbeat_file
from utils.logger import log_debug
from utils.profile import is_module_enabled, is_student_mode
from utils.time import local_date_str, tzinfo_from_string


def _hub():
    import scheduler.reminder as _mod

    return _mod


class _CoreJobsMixin:
    async def _resolve_db_file_path(self) -> str:
        if self._db_file_path is None:
            rows = await self.conn.execute_fetchall("PRAGMA database_list;")
            main_row = next((r for r in rows if r["name"] == "main"), None)
            self._db_file_path = str(main_row["file"] or "") if main_row else ""
        return self._db_file_path

    async def write_bot_heartbeat(self) -> None:
        db_path = await self._resolve_db_file_path()
        if not db_path or db_path == ":memory:" or db_path.startswith("file::memory:"):
            return
        hb_dir = os.path.dirname(db_path) or "."
        dt_mod = _hub().datetime
        payload = {
            "ts": time.time(),
            "iso": dt_mod.datetime.now(dt_mod.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        await asyncio.to_thread(_write_heartbeat_file, hb_dir, payload)

    async def _tick_bot_heartbeat(self) -> None:
        try:
            await self.write_bot_heartbeat()
        except Exception as exc:
            log_debug(f"[heartbeat] write failed: {exc}")

    async def _run_job_guarded(
        self,
        job_name: str,
        fn,
        *args,
        timeout_sec: float = 45.0,
        **kwargs,
    ) -> Any:
        """Run a scheduled tick isolated with timeout and error handling."""
        try:
            return await asyncio.wait_for(fn(*args, **kwargs), timeout=timeout_sec)
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            log_debug(f"[scheduler] job={job_name} timed out after {timeout_sec}s")
            return None
        except Exception as exc:
            log_debug(f"[scheduler] job={job_name} failed: {exc}")
            return None

    async def _tick_inbox_recovery(self, now_utc: Optional[datetime.datetime] = None) -> int:
        recovered = await _hub().repo.recover_stuck_inbox_messages(
            self.conn, older_than_sec=120, now_utc=now_utc
        )
        if recovered:
            log_debug(f"[inbox_recovery] recovered {len(recovered)} stuck 'received' messages")
        return len(recovered)

    async def _tick_regular_tasks_hygiene(self, now_utc: Optional[datetime.datetime] = None) -> int:
        """Подтянуть зависшие (>30 дней) регулярные дела и архивировать прошлые meal_plans."""
        hub = _hub()
        dt_mod = hub.datetime
        now = now_utc or hub.utc_now()
        approx_cutoff = (now.date() - dt_mod.timedelta(days=29)).isoformat()
        pre_reg = await self.conn.execute(
            """
            SELECT 1 FROM regular_tasks
            WHERE (is_active IS NULL OR is_active = 1)
              AND next_due_date IS NOT NULL
              AND next_due_date != ''
              AND next_due_date < ?
            LIMIT 1
            """,
            (approx_cutoff,),
        )
        has_stale_reg = bool(await pre_reg.fetchone())

        meal_cutoff = (now.date() + dt_mod.timedelta(days=1)).isoformat()
        pre_meal = await self.conn.execute(
            """
            SELECT 1 FROM meal_plans
            WHERE status = 'planned'
              AND plan_date IS NOT NULL
              AND plan_date != ''
              AND plan_date < ?
            LIMIT 1
            """,
            (meal_cutoff,),
        )
        has_stale_meal = bool(await pre_meal.fetchone())

        if not has_stale_reg and not has_stale_meal:
            return 0
        users = await hub.repo.list_users(self.conn)
        updated_total = 0
        archived_meals = 0
        for user_row in users:
            user = dict(user_row)
            if is_student_mode(user):
                continue
            uid = int(user["id"])
            local_today = local_date_str(now, user.get("timezone") or "UTC")
            if has_stale_reg and is_module_enabled(user, "home"):
                updated_total += await hub.repo.fast_forward_stale_regular_tasks(
                    self.conn,
                    uid,
                    local_today,
                    max_overdue_days=30,
                    reset_to_frequency=True,
                )
            if has_stale_meal and is_module_enabled(user, "kitchen"):
                archived_meals += await hub.repo.archive_stale_meal_plans(
                    self.conn,
                    uid,
                    local_today,
                )
        if updated_total:
            log_debug(f"[regular_tasks_hygiene] fast-forwarded {updated_total} stale tasks")
        if archived_meals:
            log_debug(f"[meal_plans_hygiene] archived {archived_meals} expired meal_plans")
        return updated_total + archived_meals

    @staticmethod
    def _legacy_pings_active(user: dict) -> bool:
        """Legacy-кроны активны только при явном включении legacy_pings_enabled."""
        return bool(user.get("legacy_pings_enabled", 0))

    async def _tick_pulse(self) -> None:
        await _hub().pulse_service.process_pulse_tick(self.conn, self.bot)

    async def _tick_calendar_sync(self) -> None:
        await _hub().calendar_service.process_calendar_sync_tick(self.conn)

    async def _tick_calendar_alerts(self) -> None:
        await _hub().calendar_service.process_calendar_alerts_tick(self.conn, self.bot)

    async def _tick_household_snoozes(
        self, now_utc: datetime.datetime | None = None
    ) -> int:
        """Напомнить об отложенных просьбах по дому после 30-минутной паузы."""
        pre_cur = await self.conn.execute(
            "SELECT 1 FROM household_requests WHERE status = 'snoozed' LIMIT 1"
        )
        if not await pre_cur.fetchone():
            return 0
        hub = _hub()
        now = now_utc or hub.utc_now()
        due_reqs = await hub.repo.list_due_snoozed_household_requests(self.conn, now)
        sent = 0
        for req in due_reqs:
            rid = int(req["id"])
            hid = int(req["household_id"])
            from_uid = int(req.get("from_user_id") or 0)
            from_name = str(req.get("from_name") or "Партнёр")
            body = str(req.get("text") or "")
            members = await hub.repo.list_household_members(self.conn, hid)
            targets = [m for m in members if int(m["id"]) != from_uid]
            if not targets and members:
                targets = members
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text="👍 Принято", callback_data=f"hh:req:act:{rid}:accepted"),
                        InlineKeyboardButton(text="⏰ Ещё 30 мин", callback_data=f"hh:req:act:{rid}:snoozed"),
                    ],
                    [
                        InlineKeyboardButton(text="✅ Готово", callback_data=f"hh:req:act:{rid}:done"),
                        InlineKeyboardButton(text="📋 Все просьбы", callback_data="hh:req:list"),
                    ],
                ]
            )
            msg_text = (
                f"⏰ <b>Напоминание о просьбе #{rid}</b> (от {_html_mod.escape(from_name)}):\n"
                f"{_html_mod.escape(body)}"
            )
            for member in targets:
                m_dict = dict(member)
                if not is_module_enabled(m_dict, "family"):
                    continue
                local_date = local_date_str(now, m_dict.get("timezone") or "UTC")
                if m_dict.get("quiet_mode") or (m_dict.get("pause_until") and local_date <= str(m_dict["pause_until"])):
                    continue
                if _sleep_window_active(m_dict, now):
                    continue
                if await self._safe_send_message(m_dict, local_date, msg_text, reply_markup=kb, parse_mode="HTML"):
                    sent += 1
            await hub.repo.update_household_request_status(self.conn, hid, rid, "open", now_utc=now)
        return sent

    async def _tick_desk_outbox(self, now_utc: datetime.datetime | None = None) -> int:
        """Drain a bounded set of due Desk batches on an isolated DB connection."""
        hub = _hub()
        dt_mod = hub.datetime
        now_value = now_utc or hub.utc_now()
        now = now_value.astimezone(dt_mod.timezone.utc).replace(tzinfo=None) if now_value.tzinfo else now_value
        stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        lease_before = (now - dt_mod.timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
        pre = await self.conn.execute(
            "SELECT 1 FROM desk_outbox WHERE (status='pending' AND deliver_after_utc<=?) "
            "OR (status='sending' AND last_error LIKE 'lease:%' AND substr(last_error,7)<=?) LIMIT 1",
            (stamp, lease_before),
        )
        if not await pre.fetchone():
            return 0
        from db.database import independent_connection

        async with independent_connection(self.conn) as writer:
            delivered = 0
            for _ in range(50):
                delivered += await self._deliver_desk_outbox_group(writer, now)
                # A zero result can mean a suppressed/deferred group was
                # processed. Continue only while another eligible row exists.
                cur = await writer.execute(
                    "SELECT 1 FROM desk_outbox WHERE (status='pending' AND deliver_after_utc<=?) "
                    "OR (status='sending' AND last_error LIKE 'lease:%' AND substr(last_error,7)<=?) LIMIT 1",
                    (stamp, lease_before),
                )
                if not await cur.fetchone():
                    break
            return delivered

    async def _deliver_desk_outbox_group(self, writer, now: datetime.datetime) -> int:
        """Atomically claim and process exactly one priority-ordered group."""
        hub = _hub()
        dt_mod = hub.datetime
        stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        lease_before = (now - dt_mod.timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
        # A short lease prevents two scheduler processes from delivering the
        # same rows while allowing a crashed process's claim to be recovered.
        await writer.execute("BEGIN IMMEDIATE")
        try:
            cursor = await writer.execute(
                "SELECT id,batch_key,deliver_after_utc FROM desk_outbox WHERE (status='pending' AND deliver_after_utc<=?) "
                "OR (status='sending' AND last_error LIKE 'lease:%' AND substr(last_error,7)<=?) "
                "ORDER BY CASE priority WHEN 'urgent' THEN 0 ELSE 1 END,deliver_after_utc,id LIMIT 1",
                (stamp, lease_before),
            )
            candidate = await cursor.fetchone()
            ids = []
            if candidate:
                if candidate["batch_key"]:
                    grouped = await writer.execute(
                        "SELECT id FROM desk_outbox WHERE batch_key=? AND deliver_after_utc=? AND "
                        "((status='pending' AND deliver_after_utc<=?) OR (status='sending' AND last_error LIKE 'lease:%' AND substr(last_error,7)<=?))",
                        (candidate["batch_key"], candidate["deliver_after_utc"], stamp, lease_before),
                    )
                    ids = [int(row["id"]) for row in await grouped.fetchall()]
                else:
                    ids = [int(candidate["id"])]
            if ids:
                marks = ",".join("?" for _ in ids)
                await writer.execute(
                    f"UPDATE desk_outbox SET status='sending',last_error=? WHERE id IN ({marks}) AND status IN ('pending','sending')",
                    (f"lease:{stamp}", *ids),
                )
            await writer.commit()
        except Exception:
            await writer.rollback()
            raise
        if not ids:
            return 0

        marks = ",".join("?" for _ in ids)
        cur = await writer.execute(
            f"SELECT o.*,l.user_id AS linked_user_id,u.telegram_id,u.timezone,u.pause_until,u.quiet_mode,u.sleep_mode_enabled,"
            f"u.sleep_target_sleep,u.sleep_target_wake,u.sleep_time,u.wake_up_time,u.sleep_confirmed_at "
            f"FROM desk_outbox o JOIN users u ON u.id=o.user_id LEFT JOIN desk_links l ON l.user_id=o.user_id AND l.enabled=1 WHERE o.id IN ({marks}) AND o.status='sending' AND o.last_error=? "
            "ORDER BY o.user_id,o.batch_key,o.deliver_after_utc,o.id",
            (*ids, f"lease:{stamp}"),
        )
        rows = [dict(r) for r in await cur.fetchall()]
        unlinked_ids = [int(row["id"]) for row in rows if row.get("linked_user_id") is None]
        if unlinked_ids:
            unlinked_marks = ",".join("?" for _ in unlinked_ids)
            await writer.execute(
                f"UPDATE desk_outbox SET status='suppressed_unlinked',last_error='' WHERE id IN ({unlinked_marks}) AND status='sending' AND last_error=?",
                (*unlinked_ids, f"lease:{stamp}"),
            )
            await writer.commit()
        rows = [row for row in rows if row.get("linked_user_id") is not None]
        # Group only teacher submissions that share both batch key and deadline.
        groups: dict[tuple, list[dict]] = {}
        for row in rows:
            key = (row["user_id"], row["batch_key"], row["deliver_after_utc"]) if row["batch_key"] else (row["id"],)
            groups.setdefault(key, []).append(row)

        sent_count = 0
        for batch in groups.values():
            first = batch[0]
            urgent = first["priority"] == "urgent"
            user = dict(first)
            user["id"] = int(first["user_id"])
            actual_user = await hub.repo.get_user(writer, int(first["user_id"]))
            if actual_user:
                user.update(dict(actual_user))
            local_date = local_date_str(now, user.get("timezone") or "UTC")
            ids_here = [int(row["id"]) for row in batch]
            id_marks = ",".join("?" for _ in ids_here)
            if not urgent and user.get("pause_until") and local_date <= str(user["pause_until"]):
                await writer.execute(
                    f"UPDATE desk_outbox SET status='suppressed_pause',last_error='' WHERE id IN ({id_marks}) AND status='sending' AND last_error=?",
                    (*ids_here, f"lease:{stamp}"),
                )
                await writer.commit()
                continue
            confirmed_sleep = hub.pulse_service._confirmed_sleep_active(user, now)
            if not urgent and (_sleep_window_active(user, now) or confirmed_sleep):
                tz = tzinfo_from_string(user.get("timezone") or "UTC")
                local_now = now.replace(tzinfo=dt_mod.timezone.utc).astimezone(tz)
                wake = user.get("wake_up_time") or "08:00"
                try:
                    hour, minute = map(int, wake.split(":"))
                    wake_local = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                    # If the configured wake time has passed but a shifted
                    # sleep target still keeps the user asleep, use that
                    # same-day target before rolling to tomorrow.
                    if wake_local <= local_now:
                        target_wake = user.get("sleep_target_wake") or ""
                        try:
                            target_hour, target_minute = map(int, target_wake.split(":"))
                            shifted_wake = local_now.replace(hour=target_hour, minute=target_minute, second=0, microsecond=0)
                        except (TypeError, ValueError):
                            shifted_wake = wake_local
                        wake_local = shifted_wake if shifted_wake > local_now else wake_local + dt_mod.timedelta(days=1)
                    defer_local = wake_local + dt_mod.timedelta(minutes=5)
                    defer = defer_local.astimezone(dt_mod.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    await writer.execute(
                        f"UPDATE desk_outbox SET status='pending',deliver_after_utc=?,last_error='' WHERE id IN ({id_marks}) AND status='sending' AND last_error=?",
                        (defer, *ids_here, f"lease:{stamp}"),
                    )
                    await writer.commit()
                    continue
                except (TypeError, ValueError):
                    pass
            text = "\n".join(str(row["text"]) for row in batch)
            # Telegram caps text at 4096 characters; leave room for a clear
            # truncation marker when several teacher submissions were grouped.
            if len(text) > 4000:
                text = text[:3980].rstrip() + "…\n(Остальные сдачи доступны в Desk.)"
            button = first.get("button_label") or "Открыть"
            markup = None
            if first.get("url"):
                markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=button, url=first["url"])]])
            ok = await self._safe_send_message(
                user,
                local_date,
                text,
                reply_markup=markup,
                parse_mode=None,
                disable_notification=bool(not urgent and user.get("quiet_mode")),
            )
            if ok:
                await writer.execute(
                    f"UPDATE desk_outbox SET status='sent',sent_at=?,attempts=attempts+1,last_error='' WHERE id IN ({id_marks}) AND status='sending' AND last_error=?",
                    (stamp, *ids_here, f"lease:{stamp}"),
                )
                sent_count += len(batch)
            else:
                await writer.execute(
                    f"UPDATE desk_outbox SET attempts=attempts+1,status=CASE WHEN attempts+1>=5 THEN 'failed' ELSE 'pending' END,"
                    f"deliver_after_utc=?,last_error='telegram_send_failed' WHERE id IN ({id_marks}) AND status='sending' AND last_error=?",
                    ((now + dt_mod.timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ"), *ids_here, f"lease:{stamp}"),
                )
            await writer.commit()
        return sent_count

    async def _safe_send_message(
        self,
        user: dict,
        local_date: str,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
        **kwargs,
    ) -> bool:
        hub = _hub()
        dt_mod = hub.datetime
        telegram_id = user.get("telegram_id")
        if not telegram_id:
            log_debug(f"[send] missing telegram_id user={user.get('id')}")
            return False
        try:
            await self.bot.send_message(
                chat_id=telegram_id, text=text, reply_markup=reply_markup, **kwargs
            )
            return True
        except TelegramForbiddenError as e:
            msg = str(e)
            log_debug(
                f"[send] forbidden user={user.get('id')} chat_id={telegram_id} err={msg}"
            )
            try:
                if "bots can't send messages to bots" in msg:
                    await hub.repo.set_user_pause(self.conn, user["id"], "9999-12-31")
                else:
                    pause_until = (
                        dt_mod.date.fromisoformat(local_date)
                        + dt_mod.timedelta(days=7)
                    ).isoformat()
                    await hub.repo.set_user_pause(self.conn, user["id"], pause_until)
            except Exception:
                pass
            return False
        except TelegramAPIError as e:
            log_debug(
                f"[send] telegram api error user={user.get('id')} chat_id={telegram_id} err={e}"
            )
            return False
        except Exception as e:
            log_debug(
                f"[send] unexpected error user={user.get('id')} chat_id={telegram_id} err={e}"
            )
            return False
