"""Read-only CLI-отчёт по воронке и D2/D7 удержанию HiDL (`python -m tools.retention_report`)."""

from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path

import aiosqlite

from services.analytics_service import build_retention_report, format_retention_report


async def _run_report(db_path: str) -> str:
    resolved = str(Path(db_path).expanduser().resolve())
    uri = f"file:{resolved}?mode=ro"
    conn = await aiosqlite.connect(uri, uri=True)
    conn.row_factory = aiosqlite.Row
    try:
        report = await build_retention_report(conn)
        return format_retention_report(report, use_html=False)
    finally:
        await conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Print read-only HiDL retention & module analytics report.")
    parser.add_argument(
        "--db",
        default=os.getenv("DB_PATH", "hidl.db"),
        help="Path to SQLite database file (opened read-only).",
    )
    args = parser.parse_args()
    text = asyncio.run(_run_report(args.db))
    print(text)


if __name__ == "__main__":
    main()
