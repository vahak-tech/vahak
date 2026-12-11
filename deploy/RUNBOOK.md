# Deploying Vahak

Nothing here has been run on a public server yet. Do the steps in order, and do not publish
or announce anything until the checks at the end pass.

## Automated Linux Installer (`deploy/install.sh`)

On Ubuntu/Debian or Fedora/RHEL VMs, you can run the interactive, idempotent installer instead of running each manual step below:

```sh
sudo bash deploy/install.sh
# or non-interactive via env overrides:
sudo VAHAK_DEPLOY_MODE=docker VAHAK_DOMAIN=demo.vahak.tech VAHAK_DB_MODE=sqlite \
  VAHAK_ADMIN_EMAIL=admin@example.org VAHAK_ADMIN_PASSWORD='a long one' \
  bash deploy/install.sh --non-interactive
```

The installer walks through deployment mode (`docker` Compose or native `systemd`), domain & optional `/etc/caddy/Caddyfile` HTTPS configuration, database backend (`sqlite`, managed/external `postgres`, bundled Docker `postgres`, or `turso`), initial admin setup, and optional `pilot.key` generation without storing plaintext passwords permanently in systemd units or `.env` (building the dashboard automatically with Node 22 if prebuilt assets are not already present). Read-only demo mode is configured manually afterward (Section 4).

## 1. The machine

A small Linux VM with a public IP and a DNS name. Install Python 3.10+, `uv`, and Caddy.

```sh
sudo useradd --system --home /var/lib/vahak --create-home --shell /usr/sbin/nologin vahak
sudo mkdir -p /opt/vahak && sudo chown $USER /opt/vahak
git clone <the repository> /opt/vahak/src            # or copy the release archive
cd /opt/vahak/src && (cd dashboard && npm ci && npm run build)
uv tool install --tool-dir /opt/vahak --bin-dir /opt/vahak/bin .
sudo cp -r deploy /opt/vahak/deploy
```

## 2. First start

```sh
sudo -u vahak env VAHAK_DATA_DIR=/var/lib/vahak \
  VAHAK_ADMIN_EMAIL=you@example.org VAHAK_ADMIN_PASSWORD='a long one' \
  /opt/vahak/bin/vahak migrate                      # makes the database and the first admin
sudo -u vahak env VAHAK_DATA_DIR=/var/lib/vahak /opt/vahak/bin/vahak keys generate \
  --out /var/lib/vahak/pilot.key
sudo -u vahak env VAHAK_DATA_DIR=/var/lib/vahak /opt/vahak/bin/vahak admin trusted-proxies 127.0.0.1 ::1
```

**Back up `pilot.key` offline, and do not put it in the daily backup.** Whoever has it can make
scripts that every paired Vahan will run. Better still: generate it on your own laptop, and install
only the public half on the server with `vahak keys install <public key>`; sign bundles on the
laptop and upload them from the dashboard.

## 3. Services

Edit the name in `deploy/Caddyfile`, `VAHAK_PUBLIC_URL` in `deploy/vahak.service`, then:

```sh
sudo cp deploy/vahak.service deploy/vahak-backup.service deploy/vahak-backup.timer /etc/systemd/system/
sudo cp deploy/Caddyfile /etc/caddy/Caddyfile
sudo systemctl daemon-reload
sudo systemctl enable --now vahak vahak-backup.timer
sudo systemctl reload caddy
```

## 4. Public read-only demo mode (manual)

Create a dedicated read-only demo account using a **different email from your admin login**:

```sh
# Native systemd:
sudo -u vahak env VAHAK_DATA_DIR=/var/lib/vahak /opt/vahak/bin/vahak admin add-demo --email demo@example.org

# Docker Compose:
docker compose exec vahak vahak admin add-demo --email demo@example.org
```

Next, pair any demo Vahan workers while pairing is still open. Once your demo Vahans are paired:

- **Docker Compose:** set `VAHAK_DEMO=1`, `VAHAK_LOCK_PAIRING=1`, `VAHAK_DEMO_LOGIN_EMAIL=demo@example.org`, and optional `VAHAK_DOCS_URL=https://vahak.tech/docs` in `.env`, then run `docker compose up -d`.
- **Native `systemd`:** set the same `VAHAK_DEMO=1`, `VAHAK_LOCK_PAIRING=1`, `VAHAK_DEMO_LOGIN_EMAIL=demo@example.org`, and `VAHAK_DOCS_URL=https://vahak.tech/docs` values in `/etc/vahak/vahak.env` (and/or `--demo --lock-pairing` on `ExecStart`), then run `sudo systemctl restart vahak`.

In demo mode, unsolicited pairing requests are blocked (`403`), `/api/*` and MCP mask IPs, owner contacts, webhook/S3 endpoints, and license email for `read_only` callers, and the dashboard shows the `Demo · Read-only` badge + `Get Vahak` CTA. Even with redaction, avoid running personal/private workloads on a public demo server.

## 5. Checks before telling anyone

- `curl -I https://<name>/healthz` answers 200 and has the HSTS header.
- Sign in, and the banner "polite by design" shows on every screen.
- Pair a Vahan you own: the fingerprint it shows equals `vahak keys show-public`.
- `vahan sandbox check` says ok on that machine; run a three-page job on a site that allows it.
- `sudo systemctl start vahak-backup` writes a file in `/var/backups/vahak`. Restore it into a
  scratch folder and open the database (`sqlite3 vahak.db 'select count(*) from users'`).
- Wrong password five times: the login is slowed, from your own address only (this proves
  trusted proxies work).

## Backups and restore

For local SQLite (default): `deploy/backup.sh` keeps the last 14 daily archives of `vahak.db`, the bundles and the session secret. To restore: stop `vahak`, unpack the archive into `/var/lib/vahak`, start it.

For external databases (`VAHAK_DATABASE_URL`):
- **PostgreSQL (`postgresql://user:pass@host:5432/vahak`):** install `vahak[postgres]`, set `VAHAK_DATABASE_SSL_MODE=require` (or `verify-full` with CA trust configured for RDS / Aiven / Neon), tune `VAHAK_DATABASE_POOL_SIZE` / `VAHAK_DATABASE_MAX_OVERFLOW` if needed, run `vahak migrate`, and back up the database with `pg_dump` alongside `/var/lib/vahak/secret.key` and `/var/lib/vahak/bundles`.
- **Remote SQLite / Turso (`libsql://your-db.turso.io`):** install `vahak[turso]`, set `VAHAK_DATABASE_URL` and `VAHAK_DATABASE_AUTH_TOKEN`, run `vahak migrate`, and rely on Turso snapshots alongside backups of `/var/lib/vahak/secret.key`.

## Release

1. `uv run pytest -q`, `ruff`, `uv lock --check`, `tools/check_wheels.py`, dashboard build + audit.
2. Run `tools/gate2_check.py` on a Linux machine with Podman.
3. Tag, then build wheels. **Publishing to PyPI or announcing is a decision for the owner.**
