"""SQLite connection management, schema initialization, and facade re-exports."""

import asyncio
from contextlib import asynccontextmanager
import datetime  # noqa: F401
import os
import shutil
import tempfile
import urllib.request
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple  # noqa: F401

import aiosqlite
from db.knowledge_seed import VEGAN_TAG, VEGETARIAN_TAG  # noqa: F401
from db.migrations import (  # noqa: F401
    _backfill_household_id,
    _ensure_table_columns,
    ensure_columns,
)
from db.schema_core import _CORE_TABLES_SQL  # noqa: F401
from db.schema_life_os import (  # noqa: F401
    _LIFE_OS_TABLES_SQL,
    _SCHEMA_INDEXES_SQL,
    _SCHEMA_TABLES_SQL,
)
from db.seeds import (  # noqa: F401
    _LEGACY_ROUTINE_REWRITES,
    _LEGACY_ROUTINE_TITLES,
    seed_knowledge,
    seed_routines,
)


def _sqlite_path(database_url: str) -> str:
    """Extract SQLite file path from URL-like string."""
    if database_url.startswith("sqlite:///"):
        return database_url.replace("sqlite:///", "", 1)
    return database_url


def _is_sqlite_file(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            header = f.read(16)
        return header.startswith(b"SQLite format 3\x00")
    except Exception:
        return False


def _maybe_bootstrap_sqlite_db(path: str) -> None:
    """
    Optional one-time bootstrap for Railway volumes.

    If DATABASE_URL points to a SQLite file that doesn't exist yet and
    BOOTSTRAP_DB_URL is set, downloads the DB to the target path.
    """
    bootstrap_url = os.getenv("BOOTSTRAP_DB_URL", "").strip()
    if not bootstrap_url:
        return

    if os.path.exists(path) and os.path.getsize(path) > 0:
        return

    dir_name = os.path.dirname(path)
    if dir_name:
        os.makedirs(dir_name, exist_ok=True)

    # IMPORTANT: create temp file on the same filesystem as the target path.
    # Railway volumes are mounted separately, and os.replace/rename from /tmp
    # would fail with EXDEV (Invalid cross-device link).
    with tempfile.NamedTemporaryFile(delete=False, dir=dir_name or None) as tmp:
        tmp_path = tmp.name

    try:
        with urllib.request.urlopen(bootstrap_url, timeout=60) as resp:
            with open(tmp_path, "wb") as out:
                shutil.copyfileobj(resp, out)

        if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) == 0:
            raise RuntimeError("BOOTSTRAP_DB_URL download produced empty file")
        if not _is_sqlite_file(tmp_path):
            raise RuntimeError("BOOTSTRAP_DB_URL does not look like a SQLite database")

        os.replace(tmp_path, path)
    finally:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass


async def connect(database_url: str) -> aiosqlite.Connection:
    """Open SQLite connection with row factory and WAL/timeout pragmas."""
    path = _sqlite_path(database_url)
    _maybe_bootstrap_sqlite_db(path)
    os.makedirs(os.path.dirname(path), exist_ok=True) if os.path.dirname(path) else None
    conn = await aiosqlite.connect(path)
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA foreign_keys=ON;")
    await conn.execute("PRAGMA busy_timeout=30000;")
    await conn.execute("PRAGMA temp_store=MEMORY;")
    await conn.execute("PRAGMA cache_size=-16000;")
    is_memory = path == ":memory:" or path.startswith("file::memory:")
    if not is_memory:
        await conn.execute("PRAGMA journal_mode=WAL;")
        await conn.execute("PRAGMA synchronous=NORMAL;")
        await conn.execute("PRAGMA mmap_size=67108864;")
    return conn


@asynccontextmanager
async def independent_connection(conn: aiosqlite.Connection):
    """Yield an isolated writer for a file database; reuse in-memory connections."""
    rows = await conn.execute_fetchall("PRAGMA database_list;")
    main = next((row for row in rows if row["name"] == "main"), None)
    path = str(main["file"] or "") if main else ""
    if not path or path == ":memory:":
        yield conn
        return
    writer = await connect(path)
    try:
        yield writer
    finally:
        await writer.close()


async def init_db(conn: aiosqlite.Connection) -> None:
    """Create tables, migrate legacy columns, seed data, and create indexes."""
    await conn.executescript(_SCHEMA_TABLES_SQL)
    await ensure_columns(conn)
    await seed_routines(conn)
    await seed_knowledge(conn)
    await conn.executescript(_SCHEMA_INDEXES_SQL)
    await conn.commit()


async def main_init(database_url: str) -> None:
    """Helper to run initialization standalone."""
    conn = await connect(database_url)
    async with conn:
        await init_db(conn)


if __name__ == "__main__":
    db_url = os.getenv("DATABASE_URL", "sqlite:///hidl.db")
    asyncio.run(main_init(db_url))
