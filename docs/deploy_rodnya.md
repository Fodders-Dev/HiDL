# Релиз HiDL на VPS `rodnya`

Единый продакшен-инстанс на `rodnya` под `systemd`: один Telegram polling (`hidl.service`) и MCP-сервер (`hidl-mcp.service`) поверх общей SQLite БД в режиме WAL. Секреты в репозиторий не коммитятся.

## Целевая схема на сервере

- **SSH-алиас:** `Host rodnya` (прописан в `~/.ssh/config`, ключ `~/.ssh/radiopp_github_deploy`, `User root`).
- **Код и окружение:** `/opt/hidl/app` (`root:hidl`, директории `750`, файлы `640`, без `.git`) и `/opt/hidl/.venv/bin/python`.
- **Рабочая SQLite БД:** `/var/lib/hidl/hidl.db` (`hidl:hidl`); бэкапы: `/var/lib/hidl/backups/`.
- **Конфигурация (секреты):** `/etc/hidl/hidl.env` (`root:hidl`, права `0640`, шаблон — `deploy/systemd/hidl.env.example`).
- **Systemd-сервисы:** `hidl.service` и `hidl-mcp.service`.

## Правила деплоя (Windows PowerShell 5.1 -> `rodnya`)

1. Никаких интерактивных сессий и stdin в `ssh`: всегда `-n -T -o BatchMode=yes -o ConnectTimeout=10` и однострочная передача LF-скрипта в base64 (`echo $b64 | base64 -d | bash`).
2. Пауза 2–3 секунды между `scp` и `ssh`, чтобы не ловить SSH rate-limit reset.
3. Перед извлечением архива **явно удалять** (`rm -f`) файлы, удалённые из Git, так как `tar -xzf` их не стирает.
4. Перед рестартом делать онлайн-бэкап через Python `sqlite3.Connection.backup()` с проверкой `PRAGMA quick_check`.

## Стандартная процедура выката релиза

```powershell
$tarPath = Join-Path $env:TEMP "hidl_release.tar.gz"
git archive --format=tar.gz -o $tarPath HEAD
scp -o BatchMode=yes -o ConnectTimeout=10 $tarPath rodnya:/tmp/hidl_release.tar.gz
Start-Sleep -Seconds 3
```

Внутри `ssh -n -T -o BatchMode=yes -o ConnectTimeout=10 rodnya "echo $b64 | base64 -d | bash"`:

```bash
set -euo pipefail
mkdir -p /var/lib/hidl/backups
/opt/hidl/.venv/bin/python - <<'PY'
import sqlite3
src = sqlite3.connect('/var/lib/hidl/hidl.db', timeout=30)
dst = sqlite3.connect('/var/lib/hidl/backups/hidl_pre_release.db')
src.backup(dst)
chk = dst.execute('PRAGMA quick_check').fetchone()[0]
dst.close(); src.close()
assert chk == 'ok', chk
PY
# При удалении старых файлов в релизе добавить rm -f /opt/hidl/app/...
tar -xzf /tmp/hidl_release.tar.gz -C /opt/hidl/app
chown -R root:hidl /opt/hidl/app
find /opt/hidl/app -type d -exec chmod 750 {} +
find /opt/hidl/app -type f -exec chmod 640 {} +
systemctl restart hidl.service hidl-mcp.service
sleep 4
systemctl is-active hidl.service hidl-mcp.service
journalctl -u hidl.service -n 25 --no-pager
cd /opt/hidl/app
/opt/hidl/.venv/bin/python -m tests.smoke
rm -f /tmp/hidl_release.tar.gz
```

## Post-deploy проверка БД

```bash
/opt/hidl/.venv/bin/python -c "import sqlite3; c=sqlite3.connect('file:/var/lib/hidl/hidl.db?mode=ro', uri=True); print(c.execute('PRAGMA quick_check').fetchone()[0]); c.close()"
```

## Приёмка и откат

- В `journalctl -u hidl.service` не должно быть traceback'ов и `TelegramConflictError`.
- При критическом сбое: восстановить код предыдущего коммита из `git archive` и при необходимости поднять БД из `/var/lib/hidl/backups/hidl_pre_*.db` при остановленных `hidl.service` и `hidl-mcp.service`.
