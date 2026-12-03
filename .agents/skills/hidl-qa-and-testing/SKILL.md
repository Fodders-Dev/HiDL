---
name: hidl-qa-and-testing
description: >-
  Run HIDL_bot tests, static repository/time audits, and UX simulator checks reliably on
  Windows PowerShell. Use when authoring new HiDL tests, refactoring db/repos/*, or verifying
  changes before commit and deploy.
---

# HiDL QA, Audits & Testing

## Writing Async DB Tests

1. Always use in-memory SQLite (`await aiosqlite.connect(":memory:")`) so no `.db`, `.db-wal`, or `.db-shm` files pollute the repo.
2. Register `self.addAsyncCleanup(self.db.close)` immediately after `connect` so worker threads never hang `unittest` if `asyncSetUp` fails.
3. Enable foreign keys (`PRAGMA foreign_keys = ON`), call `await init_db(self.db)`, and create users via `utils.user.ensure_user(self.db, tg_id, name)`.
4. If testing modules that accept `now_utc`, pass explicit deterministic naive UTC datetimes (or mock `utils.time.utc_now` / `<module>.utc_now`).

## Static Integrity Checks

- **Zero deprecated `utcnow()` in production:**
  ```powershell
  python -c "import pathlib; dirs={'db','services','handlers','scheduler','utils','mcp_server','hidl','middlewares'}; bad=[str(p) for p in pathlib.Path('.').rglob('*.py') if '.venv' not in p.parts and '__pycache__' not in p.parts and (p.parts[0] in dirs or p.name in ('main.py','llm_client.py','config.py')) and 'utcnow()' in p.read_text(encoding='utf-8')]; print('UTCNOW:', bad); assert not bad"
  ```
- **Missing `repo.*` reference audit:** after editing `db/repositories.py` or `db/repos/*`, verify `dir(repo)` parity and scan changed files for `repo.<name>` references.

## Standard Test Commands (PowerShell 5.1)

- Targeted suite:
  `python -m unittest tests.<module_name> -v`
- Full suite (~240s, always set `NotificationTimeoutSeconds=240..300`) + smoke check:
  `python -m unittest discover -s tests -p "test_*.py"; if ($LASTEXITCODE -eq 0) { python -m tests.smoke }`
- Terminal UX simulator:
  `python -m tools.simulate_ui interactive`
