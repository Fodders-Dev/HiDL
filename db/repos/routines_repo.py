"""Репозиторий рутин, шагов, регулярных домашних дел, статей и сессий уборки."""

from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional

import aiosqlite

from db.repos.common import _household_sharing_state, utc_now_str
from db.repos.users_repo import _resolve_actor_name
from utils.rows import row_to_dict, rows_to_dicts
from utils.time import local_date_str


def calc_next_due(base_date: str, freq_days: int) -> str:
    """Helper: add freq_days to base_date (ISO) and return ISO string."""
    try:
        base = datetime.date.fromisoformat(base_date)
    except Exception:
        base = datetime.date.today()
    return (base + datetime.timedelta(days=freq_days)).isoformat()


async def list_routines(conn: aiosqlite.Connection) -> List[aiosqlite.Row]:
    cursor = await conn.execute("SELECT * FROM routines ORDER BY id")
    return await cursor.fetchall()


async def get_routine_by_key(
    conn: aiosqlite.Connection, routine_key: str
) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM routines WHERE routine_key = ?", (routine_key,)
    )
    return await cursor.fetchone()


async def get_routine_by_id(
    conn: aiosqlite.Connection, routine_id: int
) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM routines WHERE id = ?", (routine_id,)
    )
    return await cursor.fetchone()


async def get_routine_items(
    conn: aiosqlite.Connection, routine_id: int
) -> List[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM routine_items WHERE routine_id = ? ORDER BY sort_order",
        (routine_id,),
    )
    return await cursor.fetchall()


# --- routine_steps: пользовательские шаги рутин ---


async def ensure_routine_steps(conn: aiosqlite.Connection, user_id: int) -> None:
    """Создать пользовательские шаги рутины из шаблонов, если их ещё нет."""
    cursor = await conn.execute(
        "SELECT COUNT(*) as cnt FROM routine_steps WHERE user_id = ?", (user_id,)
    )
    row = await cursor.fetchone()
    if row and row["cnt"] > 0:
        await _migrate_routine_steps(conn, user_id)
        return
    routines = await list_routines(conn)
    now = utc_now_str()
    for routine in routines:
        routine_type = routine["routine_key"]
        items = await get_routine_items(conn, routine["id"])
        order = 1
        for item in items:
            title = item["title"]
            await conn.execute(
                """
                INSERT INTO routine_steps
                (user_id, routine_type, title, order_index, points, is_active, trigger_after_step_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, 1, 1, NULL, ?, ?)
                """,
                (user_id, routine_type, title, order, now, now),
            )
            order += 1
    await conn.commit()
    await _migrate_routine_steps(conn, user_id)


async def list_routine_steps_for_routine(
    conn: aiosqlite.Connection, user_id: int, routine_id: int, include_inactive: bool = False
) -> List[aiosqlite.Row]:
    """Вернуть шаги рутины для пользователя (с учётом активности и порядка)."""
    await ensure_routine_steps(conn, user_id)
    routine = await get_routine_by_id(conn, routine_id)
    if not routine:
        return []
    routine_type = routine["routine_key"]
    if include_inactive:
        cursor = await conn.execute(
            """
            SELECT * FROM routine_steps
            WHERE user_id = ? AND routine_type = ?
            ORDER BY order_index, id
            """,
            (user_id, routine_type),
        )
    else:
        cursor = await conn.execute(
            """
            SELECT * FROM routine_steps
            WHERE user_id = ? AND routine_type = ? AND is_active = 1
            ORDER BY order_index, id
            """,
            (user_id, routine_type),
        )
    return await cursor.fetchall()


async def _migrate_routine_steps(conn: aiosqlite.Connection, user_id: int) -> None:
    """
    Лёгкая миграция пользовательских шагов рутин:
    - правим устаревшие формулировки (без удаления пользовательских пунктов);
    - добавляем недостающие базовые пункты (идемпотентно).
    """
    now = utc_now_str()
    recommended: dict[str, list[str]] = {
        "morning": [
            "Стакан воды (можно прямо у кровати)",
            "Умыться и почистить зубы",
            "Заправить кровать и открыть окно на 2–5 минут",
            "Зарядка 2–5 минут (шея/плечи/спина)",
            "Завтрак/перекус (без идеала, просто чтобы было топливо)",
            "Выбери 1 главное дело на сегодня (остальное — бонус)",
            "Проверь, что с собой ключи/телефон/карта (и зарядка, если нужно)",
        ],
        "day": [
            "Поесть нормально (хоть на 10 минут, без идеала)",
            "Стакан воды",
            "Чуть подвигаться: 10–15 минут на улице или пройтись по дому",
            "Один маленький шаг по главному делу (5–10 минут)",
            "Мини‑порядок 2 минуты (стол/раковина/мусор)",
        ],
        "evening": [
            "Лёгкий ужин/перекус (чтобы не ложиться на пустой желудок)",
            "Гигиена: умыться и зубы",
            "5 минут на дом: посуда/поверхность/мусор",
            "Собрать на завтра: ключи/зарядка/документы",
            "Тёплый душ или растяжка 3 минуты (снять напряжение)",
            "Проветрить комнату перед сном",
        ],
    }

    replacements: list[tuple[str, str]] = [
        ("Выпить воды", "Стакан воды (можно прямо у кровати)"),
        ("Заправить кровать и открыть окно", "Заправить кровать и открыть окно на 2–5 минут"),
        ("Съесть что-то простое (хотя бы 5 минут)", "Завтрак/перекус (без идеала, просто чтобы было топливо)"),
        ("Позавтракать чем угодно, не кофе", "Завтрак/перекус (без идеала, просто чтобы было топливо)"),
        ("Проверь, что есть чистые вещи на день", "Проверь, что с собой ключи/телефон/карта (и зарядка, если нужно)"),
        ("Проверь, что с собой ключи/кошелёк/телефон (и зарядка, если нужно)", "Проверь, что с собой ключи/телефон/карта (и зарядка, если нужно)"),
        ("Пообедать без фастфуда", "Поесть нормально (хоть на 10 минут, без идеала)"),
        ("Выйти на улицу хотя бы на 15 минут", "Чуть подвигаться: 10–15 минут на улице или пройтись по дому"),
        ("Разобрать посуду/кружки со стола", "Мини‑порядок 2 минуты (стол/раковина/мусор)"),
        ("Короткий душ и гигиена", "Гигиена: умыться и зубы"),
        ("Помыть посуду", "5 минут на дом: посуда/поверхность/мусор"),
        ("Подготовить одежду на завтра", "Собрать на завтра: ключи/зарядка/документы"),
        ("Сложить вещи по местам", "Собрать на завтра: ключи/зарядка/документы"),
    ]

    for routine_type in ("morning", "day", "evening"):
        for old, new in replacements:
            await conn.execute(
                """
                UPDATE routine_steps
                SET title = ?, updated_at = ?
                WHERE user_id = ? AND routine_type = ? AND title = ?
                """,
                (new, now, user_id, routine_type, old),
            )

        existing_rows = await conn.execute_fetchall(
            "SELECT title, order_index FROM routine_steps WHERE user_id = ? AND routine_type = ?",
            (user_id, routine_type),
        )
        existing_titles = {row["title"] for row in existing_rows}
        order_index = max([row["order_index"] for row in existing_rows], default=0)
        for title in recommended.get(routine_type, []):
            if title in existing_titles:
                continue
            order_index += 1
            await conn.execute(
                """
                INSERT INTO routine_steps
                (user_id, routine_type, title, order_index, points, is_active, trigger_after_step_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, 1, 1, NULL, ?, ?)
                """,
                (user_id, routine_type, title, order_index, now, now),
            )

    await conn.commit()


async def toggle_routine_step(
    conn: aiosqlite.Connection, user_id: int, step_id: int
) -> None:
    """Включить/выключить шаг рутины."""
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE routine_steps
        SET is_active = CASE WHEN is_active = 1 THEN 0 ELSE 1 END,
            updated_at = ?
        WHERE id = ? AND user_id = ?
        """,
        (now, step_id, user_id),
    )
    await conn.commit()


async def update_routine_step_title(
    conn: aiosqlite.Connection, user_id: int, step_id: int, title: str
) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE routine_steps SET title = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (title.strip(), now, step_id, user_id),
    )
    await conn.commit()


async def add_routine_step(
    conn: aiosqlite.Connection,
    user_id: int,
    routine_type: str,
    title: str,
    after_step_id: Optional[int] = None,
    points: int = 1,
) -> int:
    """Добавить шаг в конец рутины или после указанного шага."""
    await ensure_routine_steps(conn, user_id)
    cursor = await conn.execute(
        "SELECT MAX(order_index) as mx FROM routine_steps WHERE user_id = ? AND routine_type = ?",
        (user_id, routine_type),
    )
    row = await cursor.fetchone()
    order_index = (row["mx"] or 0) + 1
    now = utc_now_str()
    cursor = await conn.execute(
        """
        INSERT INTO routine_steps
        (user_id, routine_type, title, order_index, points, is_active, trigger_after_step_id, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)
        """,
        (user_id, routine_type, title.strip(), order_index, points, after_step_id, now, now),
    )
    await conn.commit()
    return cursor.lastrowid


async def set_routine_step_trigger(
    conn: aiosqlite.Connection,
    user_id: int,
    step_id: int,
    trigger_after_step_id: Optional[int],
) -> None:
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE routine_steps
        SET trigger_after_step_id = ?, updated_at = ?
        WHERE id = ? AND user_id = ?
        """,
        (trigger_after_step_id, now, step_id, user_id),
    )
    await conn.commit()


async def get_routine_by_step(
    conn: aiosqlite.Connection, user_id: int, step_id: int
) -> Optional[Dict[str, Any]]:
    cursor = await conn.execute(
        """
        SELECT rs.*, r.id as routine_id
        FROM routine_steps rs
        JOIN routines r ON r.routine_key = rs.routine_type
        WHERE rs.user_id = ? AND rs.id = ?
        """,
        (user_id, step_id),
    )
    row = await cursor.fetchone()
    return dict(row) if row else None


async def ensure_user_routines(conn: aiosqlite.Connection, user_id: int) -> None:
    routines = await list_routines(conn)
    for routine in routines:
        cursor = await conn.execute(
            "SELECT id FROM user_routines WHERE user_id = ? AND routine_id = ?",
            (user_id, routine["id"]),
        )
        exists = await cursor.fetchone()
        if exists:
            continue
        await conn.execute(
            """
            INSERT INTO user_routines (user_id, routine_id, reminder_time, last_sent_date)
            VALUES (?, ?, ?, NULL)
            """,
            (user_id, routine["id"], routine["default_time"]),
        )
    await conn.commit()


async def list_user_routines(
    conn: aiosqlite.Connection, user_id: int
) -> List[aiosqlite.Row]:
    cursor = await conn.execute(
        """
        SELECT ur.*, r.title, r.routine_key
        FROM user_routines ur
        JOIN routines r ON r.id = ur.routine_id
        WHERE ur.user_id = ?
        ORDER BY r.id
        """,
        (user_id,),
    )
    return await cursor.fetchall()


async def get_user_routine(
    conn: aiosqlite.Connection, user_id: int, routine_id: int
) -> Optional[aiosqlite.Row]:
    """Return user's routine settings with joined routine meta."""
    cursor = await conn.execute(
        """
        SELECT ur.*, r.title, r.routine_key, r.default_time
        FROM user_routines ur
        JOIN routines r ON r.id = ur.routine_id
        WHERE ur.user_id = ? AND ur.routine_id = ?
        """,
        (user_id, routine_id),
    )
    return await cursor.fetchone()


async def update_user_routine_time(
    conn: aiosqlite.Connection, user_id: int, routine_key: str, hhmm: str
) -> None:
    """Update reminder time for a specific routine of user by routine_key."""
    routine = await get_routine_by_key(conn, routine_key)
    if not routine:
        return
    await conn.execute(
        """
        UPDATE user_routines
        SET reminder_time = ?
        WHERE user_id = ? AND routine_id = ?
        """,
        (hhmm, user_id, routine["id"]),
    )
    await conn.commit()


async def set_routine_sent(
    conn: aiosqlite.Connection, user_id: int, routine_id: int, local_date: str
) -> None:
    await conn.execute(
        """
        UPDATE user_routines
        SET last_sent_date = ?
        WHERE user_id = ? AND routine_id = ?
        """,
        (local_date, user_id, routine_id),
    )
    await conn.commit()


async def ensure_user_tasks_for_date(
    conn: aiosqlite.Connection, user_id: int, routine_date: str
) -> None:
    """Ensure pending tasks exist for all routines for a given date."""
    routines = await list_user_routines(conn, user_id)
    if not routines:
        return
    existing_rows = await conn.execute_fetchall(
        """
        SELECT routine_id FROM user_tasks
        WHERE user_id = ? AND routine_date = ?
        """,
        (user_id, routine_date),
    )
    existing_ids = {int(row["routine_id"]) for row in existing_rows}
    now = utc_now_str()
    to_insert = [
        (user_id, int(routine["routine_id"]), routine_date, "pending", "", now, now)
        for routine in routines
        if int(routine["routine_id"]) not in existing_ids
    ]
    if to_insert:
        await conn.executemany(
            """
            INSERT INTO user_tasks
            (user_id, routine_id, routine_date, status, note, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            to_insert,
        )
        await conn.commit()


async def upsert_user_task(
    conn: aiosqlite.Connection,
    user_id: int,
    routine_id: int,
    routine_date: str,
    status: str,
    note: str = "",
) -> None:
    now = utc_now_str()
    existing = await conn.execute_fetchall(
        """
        SELECT id FROM user_tasks
        WHERE user_id = ? AND routine_id = ? AND routine_date = ?
        """,
        (user_id, routine_id, routine_date),
    )
    if existing:
        await conn.execute(
            """
            UPDATE user_tasks
            SET status = ?, note = ?, updated_at = ?
            WHERE user_id = ? AND routine_id = ? AND routine_date = ?
            """,
            (status, note, now, user_id, routine_id, routine_date),
        )
    else:
        await conn.execute(
            """
            INSERT INTO user_tasks
            (user_id, routine_id, routine_date, status, note, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, routine_id, routine_date, status, note, now, now),
        )
    await conn.commit()


async def get_tasks_for_day(
    conn: aiosqlite.Connection, user_id: int, routine_date: str
) -> List[aiosqlite.Row]:
    cursor = await conn.execute(
        """
        SELECT ut.*, r.title
        FROM user_tasks ut
        JOIN routines r ON r.id = ut.routine_id
        WHERE ut.user_id = ? AND ut.routine_date = ?
        ORDER BY ut.routine_id
        """,
        (user_id, routine_date),
    )
    return await cursor.fetchall()


async def get_user_task(
    conn: aiosqlite.Connection, user_id: int, routine_id: int, routine_date: str
) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute(
        """
        SELECT * FROM user_tasks
        WHERE user_id = ? AND routine_id = ? AND routine_date = ?
        """,
        (user_id, routine_id, routine_date),
    )
    return await cursor.fetchone()


async def update_task_note(
    conn: aiosqlite.Connection, user_id: int, routine_id: int, routine_date: str, note: str
) -> None:
    now = utc_now_str()
    await conn.execute(
        """
        UPDATE user_tasks
        SET note = ?, updated_at = ?
        WHERE user_id = ? AND routine_id = ? AND routine_date = ?
        """,
        (note, now, user_id, routine_id, routine_date),
    )
    await conn.commit()


async def list_articles_by_category(
    conn: aiosqlite.Connection, category: str
) -> List[aiosqlite.Row]:
    cursor = await conn.execute(
        """
        SELECT * FROM knowledge_articles
        WHERE category = ?
        ORDER BY id
        """,
        (category,),
    )
    return await cursor.fetchall()


async def list_articles_by_tag(
    conn: aiosqlite.Connection, tag: str
) -> List[aiosqlite.Row]:
    like = f"%{tag}%"
    cursor = await conn.execute(
        """
        SELECT * FROM knowledge_articles
        WHERE tags LIKE ?
        ORDER BY id
        """,
        (like,),
    )
    return await cursor.fetchall()


async def get_article(
    conn: aiosqlite.Connection, article_id: int
) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM knowledge_articles WHERE id = ?", (article_id,)
    )
    return await cursor.fetchone()


# Regular home tasks (полотенца, постель и т.д.)
async def ensure_regular_tasks(
    conn: aiosqlite.Connection, user_id: int, local_date: Optional[str] = None
) -> None:
    """Seed default home tasks with zones/points if none exist."""
    uid = int(user_id)
    hid, shared = await _household_sharing_state(conn, uid, "share_home_tasks")
    await conn.execute(
        "UPDATE regular_tasks SET household_id = ? WHERE user_id = ? AND household_id IS NULL",
        (hid, uid),
    )
    if shared:
        cursor = await conn.execute(
            "SELECT COUNT(*) as cnt FROM regular_tasks WHERE (household_id = ? OR user_id = ?) AND (is_active IS NULL OR is_active=1)",
            (hid, uid),
        )
    else:
        cursor = await conn.execute(
            "SELECT COUNT(*) as cnt FROM regular_tasks WHERE user_id = ? AND (is_active IS NULL OR is_active=1)",
            (uid,),
        )
    row = await cursor.fetchone()
    if row and row["cnt"] > 0:
        await conn.commit()
        return
    today = local_date or datetime.date.today().isoformat()
    now = utc_now_str()
    defaults = [
        ("Полотенца", 7, "bathroom", 3),
        ("Полы/пылесос", 7, "hallway", 3),
        ("Ванна/раковина/унитаз", 7, "bathroom", 3),
        ("Проверить холодильник", 7, "fridge", 3),
        ("Стол/поверхности на кухне", 7, "kitchen", 3),
        ("Постельное бельё", 14, "bedroom", 3),
        ("Генерально помыть холодильник", 30, "fridge", 5),
        ("Прожиг стиралки", 30, "laundry", 5),
        ("Плинтусы/ручки/выключатели", 30, "misc", 4),
        ("Уборка труднодоступных мест", 30, "misc", 4),
        ("Фильтр стиралки/пылесоса", 90, "laundry", 5),
        ("Разобрать аптечку", 90, "misc", 5),
        ("Разобрать хаос-угол", 90, "misc", 4),
    ]
    for title, freq, zone, points in defaults:
        next_due = datetime.date.fromisoformat(today) + datetime.timedelta(days=freq)
        await conn.execute(
            """
            INSERT INTO regular_tasks (
                user_id, household_id, title, frequency_days, zone, points, is_active,
                last_done_date, next_due_date, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, 1, NULL, ?, ?, ?)
            """,
            (uid, hid, title, freq, zone, points, next_due.isoformat(), now, now),
        )
    await conn.commit()


async def list_regular_tasks(
    conn: aiosqlite.Connection,
    user_id: int,
    due_only: bool = False,
    local_date: Optional[str] = None,
    due_in_days: Optional[int] = None,
    include_inactive: bool = False,
) -> List[Dict[str, Any]]:
    uid = int(user_id)
    hid, shared = await _household_sharing_state(conn, uid, "share_home_tasks")

    conditions = ["(household_id = ? OR user_id = ?)" if shared else "user_id = ?"]
    params: list[Any] = [hid, uid] if shared else [uid]
    if not include_inactive:
        conditions.append("(is_active IS NULL OR is_active=1)")
    where_clause = " AND ".join(conditions)
    raw_rows = rows_to_dicts(
        await conn.execute_fetchall(
            f"SELECT * FROM regular_tasks WHERE {where_clause} ORDER BY id ASC",
            params,
        )
    )
    missing_hh = [
        r for r in raw_rows if r.get("household_id") is None and int(r.get("user_id") or 0) == uid
    ]
    if missing_hh:
        await conn.execute(
            "UPDATE regular_tasks SET household_id = ? WHERE user_id = ? AND household_id IS NULL",
            (hid, uid),
        )
        await conn.commit()
        for r in missing_hh:
            r["household_id"] = hid

    if shared:
        best_by_title: Dict[str, Dict[str, Any]] = {}
        for r in raw_rows:
            k = str(r.get("title") or "").strip().casefold()
            if not k:
                continue
            prev = best_by_title.get(k)
            if prev is None:
                best_by_title[k] = r
            else:
                r_key = (str(r.get("last_done_date") or ""), str(r.get("updated_at") or ""), int(r["id"]))
                p_key = (str(prev.get("last_done_date") or ""), str(prev.get("updated_at") or ""), int(prev["id"]))
                if r_key > p_key:
                    best_by_title[k] = r
        rows = list(best_by_title.values())
    else:
        rows = raw_rows

    if (due_only or due_in_days is not None) and local_date:
        base_dt = datetime.date.fromisoformat(local_date)
        max_dt = (
            base_dt
            if due_only and due_in_days is None
            else (
                base_dt + datetime.timedelta(days=int(due_in_days))
                if due_in_days is not None
                else None
            )
        )
        filtered = []
        for r in rows:
            nd = str(r.get("next_due_date") or "").strip()
            if not nd:
                continue
            try:
                nd_dt = datetime.date.fromisoformat(nd[:10])
            except Exception:
                continue
            if due_only and due_in_days is None and nd_dt <= base_dt:
                filtered.append(r)
            elif max_dt is not None and nd_dt <= max_dt:
                filtered.append(r)
        rows = filtered

    rows.sort(key=lambda r: (str(r.get("next_due_date") or "9999-12-31"), int(r["id"])))
    return rows


async def next_regular_task_date(
    conn: aiosqlite.Connection, user_id: int
) -> Optional[str]:
    tasks = await list_regular_tasks(conn, user_id, include_inactive=False)
    dates = [str(t.get("next_due_date") or "") for t in tasks if t.get("next_due_date")]
    return min(dates) if dates else None


async def mark_regular_done(
    conn: aiosqlite.Connection,
    user_id: int,
    task_id: int,
    done_date: str,
    *,
    actor_name: str = "",
) -> Optional[Dict[str, Any]]:
    uid = int(user_id)
    hid, shared = await _household_sharing_state(conn, uid, "share_home_tasks")
    where = "id = ? AND (user_id = ? OR household_id = ?)" if shared else "id = ? AND user_id = ?"
    params: tuple[Any, ...] = (int(task_id), uid, hid) if shared else (int(task_id), uid)
    cursor = await conn.execute(f"SELECT * FROM regular_tasks WHERE {where}", params)
    row = await cursor.fetchone()
    if not row:
        return None
    freq = row["frequency_days"] or 7
    next_due = calc_next_due(done_date, freq)
    clean_actor = await _resolve_actor_name(conn, uid, actor_name)
    now = utc_now_str()
    await conn.execute(
        f"""
        UPDATE regular_tasks
        SET last_done_date = ?, next_due_date = ?,
            last_done_by_user_id = ?, last_done_by_name = ?, updated_at = ?
        WHERE {where}
        """,
        (done_date, next_due, uid, clean_actor, now, *params),
    )
    await conn.commit()
    cur2 = await conn.execute("SELECT * FROM regular_tasks WHERE id = ?", (int(task_id),))
    res = await cur2.fetchone()
    return row_to_dict(res) if res else None


async def postpone_regular_task(
    conn: aiosqlite.Connection,
    user_id: int,
    task_id: int,
    days: int = 1,
    *,
    today_date: Optional[str] = None,
) -> Optional[str]:
    uid = int(user_id)
    hid, shared = await _household_sharing_state(conn, uid, "share_home_tasks")
    where = "id = ? AND (user_id = ? OR household_id = ?)" if shared else "id = ? AND user_id = ?"
    params: tuple[Any, ...] = (int(task_id), uid, hid) if shared else (int(task_id), uid)
    now = utc_now_str()
    cursor = await conn.execute(f"SELECT next_due_date FROM regular_tasks WHERE {where}", params)
    row = await cursor.fetchone()
    if not row:
        return None
    if today_date:
        local_today = str(today_date)[:10]
    else:
        tz_cur = await conn.execute("SELECT timezone FROM users WHERE id = ?", (uid,))
        tz_row = await tz_cur.fetchone()
        tz_name = str(tz_row["timezone"] or "UTC") if tz_row else "UTC"
        now_dt = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        local_today = local_date_str(now_dt, tz_name)
    try:
        today_dt = datetime.date.fromisoformat(local_today)
    except Exception:
        today_dt = datetime.date.today()
        local_today = today_dt.isoformat()
    raw_due = str(row["next_due_date"] or "").strip()[:10]
    try:
        due_dt = datetime.date.fromisoformat(raw_due) if raw_due else today_dt
    except Exception:
        due_dt = today_dt
    base_due = max(due_dt, today_dt).isoformat()
    new_due = calc_next_due(base_due, int(days))
    await conn.execute(
        f"""
        UPDATE regular_tasks
        SET next_due_date = ?, updated_at = ?
        WHERE {where} AND (is_active IS NULL OR is_active=1)
        """,
        (new_due, now, *params),
    )
    await conn.commit()
    return new_due


async def fast_forward_stale_regular_tasks(
    conn: aiosqlite.Connection,
    user_id: int,
    today_iso: Optional[str] = None,
    *,
    max_overdue_days: int = 30,
    reset_to_frequency: bool = False,
) -> int:
    """Подтянуть зависшие регулярные дела (старше max_overdue_days) к актуальной дате."""
    uid = int(user_id)
    if today_iso:
        local_today = str(today_iso)[:10]
    else:
        tz_cur = await conn.execute("SELECT timezone FROM users WHERE id = ?", (uid,))
        tz_row = await tz_cur.fetchone()
        tz_name = str(tz_row["timezone"] or "UTC") if tz_row else "UTC"
        now_dt = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        local_today = local_date_str(now_dt, tz_name)
    try:
        today_dt = datetime.date.fromisoformat(local_today)
    except Exception:
        today_dt = datetime.date.today()
        local_today = today_dt.isoformat()
    cutoff_iso = (today_dt - datetime.timedelta(days=max(1, int(max_overdue_days)))).isoformat()

    hid, shared = await _household_sharing_state(conn, uid, "share_home_tasks")
    scope_where = "(household_id = ? OR user_id = ?)" if shared else "user_id = ?"
    scope_params: tuple[Any, ...] = (hid, uid) if shared else (uid,)
    now = utc_now_str()

    if not reset_to_frequency:
        cur = await conn.execute(
            f"""
            UPDATE regular_tasks
            SET next_due_date = ?, updated_at = ?
            WHERE {scope_where}
              AND (is_active IS NULL OR is_active = 1)
              AND next_due_date IS NOT NULL
              AND next_due_date != ''
              AND next_due_date < ?
            """,
            (local_today, now, *scope_params, cutoff_iso),
        )
        await conn.commit()
        return int(cur.rowcount or 0)

    rows = await conn.execute_fetchall(
        f"""
        SELECT id, frequency_days FROM regular_tasks
        WHERE {scope_where}
          AND (is_active IS NULL OR is_active = 1)
          AND next_due_date IS NOT NULL
          AND next_due_date != ''
          AND next_due_date < ?
        """,
        (*scope_params, cutoff_iso),
    )
    if not rows:
        return 0
    for r in rows:
        freq = max(1, int(r["frequency_days"] or 7))
        new_due = calc_next_due(local_today, freq)
        await conn.execute(
            "UPDATE regular_tasks SET next_due_date = ?, updated_at = ? WHERE id = ?",
            (new_due, now, int(r["id"])),
        )
    await conn.commit()
    return len(rows)


async def set_regular_frequency(
    conn: aiosqlite.Connection, user_id: int, task_id: int, frequency_days: int
) -> None:
    uid = int(user_id)
    hid, shared = await _household_sharing_state(conn, uid, "share_home_tasks")
    where = "id = ? AND (user_id = ? OR household_id = ?)" if shared else "id = ? AND user_id = ?"
    params: tuple[Any, ...] = (int(task_id), uid, hid) if shared else (int(task_id), uid)
    freq = max(1, frequency_days)
    now = utc_now_str()
    await conn.execute(
        f"""
        UPDATE regular_tasks
        SET frequency_days = ?, next_due_date = date(coalesce(last_done_date, next_due_date), '+' || ? || ' day'), updated_at = ?
        WHERE {where} AND (is_active IS NULL OR is_active=1)
        """,
        (freq, freq, now, *params),
    )
    await conn.commit()


async def list_regular_tasks_done_on_date(
    conn: aiosqlite.Connection, user_id: int, done_date: str
) -> List[Dict[str, Any]]:
    uid = int(user_id)
    hid, shared = await _household_sharing_state(conn, uid, "share_home_tasks")
    if shared:
        return rows_to_dicts(
            await conn.execute_fetchall(
                """
                SELECT * FROM regular_tasks
                WHERE (household_id = ? OR user_id = ?) AND last_done_date = ? AND (is_active IS NULL OR is_active=1)
                ORDER BY id
                """,
                (hid, uid, done_date),
            )
        )
    return rows_to_dicts(
        await conn.execute_fetchall(
            """
            SELECT * FROM regular_tasks
            WHERE user_id = ? AND last_done_date = ? AND (is_active IS NULL OR is_active=1)
            ORDER BY id
            """,
            (uid, done_date),
        )
    )


async def list_regular_tasks_done_in_range(
    conn: aiosqlite.Connection, household_id: int, start_date: str, end_date: str
) -> List[Dict[str, Any]]:
    return rows_to_dicts(
        await conn.execute_fetchall(
            """
            SELECT * FROM regular_tasks
            WHERE household_id = ? AND last_done_date >= ? AND last_done_date <= ?
              AND (is_active IS NULL OR is_active=1)
            ORDER BY last_done_date DESC, id DESC
            """,
            (int(household_id), start_date, end_date),
        )
    )


# Cleaning Session Logic


async def create_cleaning_session(
    conn: aiosqlite.Connection, user_id: int, mode: str, zones_json: str, steps_json: str
) -> int:
    now = utc_now_str()
    # Close any existing active sessions
    await conn.execute(
        "UPDATE cleaning_sessions SET status = 'abandoned', updated_at = ? WHERE user_id = ? AND status = 'active'",
        (now, user_id),
    )
    cursor = await conn.execute(
        "INSERT INTO cleaning_sessions (user_id, status, mode, zones_json, steps_json, current_step_index, created_at, updated_at) VALUES (?, 'active', ?, ?, ?, 0, ?, ?)",
        (user_id, mode, zones_json, steps_json, now, now),
    )
    await conn.commit()
    return cursor.lastrowid


async def get_active_session(conn: aiosqlite.Connection, user_id: int) -> Optional[aiosqlite.Row]:
    cursor = await conn.execute(
        "SELECT * FROM cleaning_sessions WHERE user_id = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
        (user_id,),
    )
    return await cursor.fetchone()


async def abandon_active_cleaning_sessions(conn: aiosqlite.Connection, user_id: int) -> None:
    """Закрыть активную сессию уборки пользователя как прерванную."""
    await conn.execute(
        "UPDATE cleaning_sessions SET status = 'abandoned', updated_at = ? WHERE user_id = ? AND status = 'active'",
        (utc_now_str(), user_id),
    )
    await conn.commit()


async def update_session_progress(
    conn: aiosqlite.Connection, session_id: int, current_step_index: int
) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE cleaning_sessions SET current_step_index = ?, updated_at = ? WHERE id = ?",
        (current_step_index, now, session_id),
    )
    await conn.commit()


async def complete_session(conn: aiosqlite.Connection, session_id: int) -> None:
    now = utc_now_str()
    await conn.execute(
        "UPDATE cleaning_sessions SET status = 'completed', updated_at = ? WHERE id = ?",
        (now, session_id),
    )
    await conn.commit()


async def delete_session(conn: aiosqlite.Connection, session_id: int) -> None:
    await conn.execute("DELETE FROM cleaning_sessions WHERE id = ?", (session_id,))
    await conn.commit()
