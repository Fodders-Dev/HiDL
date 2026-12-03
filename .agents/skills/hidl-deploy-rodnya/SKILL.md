---
name: hidl-deploy-rodnya
description: >-
  Deploy and verify HIDL_bot releases on VPS rodnya (systemd services hidl.service and
  hidl-mcp.service, SQLite Backup API snapshot, permission hardening, and prod verification).
  Use when deploying changes to production, restarting HiDL services, or checking prod DB health.
---

# HiDL Production Deploy (`rodnya`)

Run all shell steps from the Windows repository root (`PowerShell 5.1` — avoid `&&`, use `; if ($LASTEXITCODE -eq 0) { ... }`).

## Server Facts

- SSH host alias: `rodnya` (`~/.ssh/config` uses `~/.ssh/radiopp_github_deploy`, `User root`). Never pass bare `root@130.12.46.239` without config alias.
- Remote app dir: `/opt/hidl/app` (`root:hidl`, dirs `750`, files `640`, no `.git`).
- Python venv: `/opt/hidl/.venv/bin/python`.
- Live DB: `/var/lib/hidl/hidl.db` (`hidl:hidl`), backups: `/var/lib/hidl/backups/`.
- Services: `hidl.service`, `hidl-mcp.service`.

## Deploy & Verify Procedure

1. Ensure working changes are committed cleanly and pushed to `origin main`.
2. Build an archive of `HEAD` (`git archive` excludes `.env`, `*.db`, untracked artifacts) and upload in ONE `scp` call, then pause 3 seconds before SSH to avoid rate-limit resets:
   ```powershell
   $tarPath = Join-Path $env:TEMP "hidl_release.tar.gz"
   if (Test-Path $tarPath) { Remove-Item $tarPath -Force }
   git archive --format=tar.gz -o $tarPath HEAD
   if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
   scp -o BatchMode=yes -o ConnectTimeout=10 $tarPath rodnya:/tmp/hidl_release.tar.gz
   if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
   Start-Sleep -Seconds 3
   ```
3. Encode the LF bash script in base64 and run ONE `ssh -n -T -o BatchMode=yes -o ConnectTimeout=10 rodnya "echo $b64 | base64 -d | bash"` command (`NotificationTimeoutSeconds=180`):
   - Take a live SQLite Backup API snapshot first and verify `PRAGMA quick_check` == `ok`.
   - Explicitly `rm -f` any `.py` files deleted in the release inside `/opt/hidl/app` (`tar -xzf` does not remove deleted files).
   - Extract tarball into `/opt/hidl/app`, enforce `chown -R root:hidl /opt/hidl/app`, dirs `750`, files `640`.
   - Restart `hidl.service` and `hidl-mcp.service`, wait 4 seconds, confirm both print `active`.
   - Inspect `journalctl -u hidl.service -n 25 --no-pager` for clean startup and zero tracebacks or `TelegramConflictError`.
   - Run targeted `:memory:` unit tests for changed tracks plus `/opt/hidl/.venv/bin/python -m tests.smoke` from `/opt/hidl/app`.
   - Check `file:/var/lib/hidl/hidl.db?mode=ro` with `PRAGMA quick_check` (must return `ok`) and verify expected tables/indexes exist.
   - Remove `/tmp/hidl_release.tar.gz` remotely and `$tarPath` locally.

See [docs/deploy_rodnya.md](../../docs/deploy_rodnya.md) for full copy-paste script and rollback steps.
