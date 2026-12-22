# Deploying Vahak

Nothing here has been run on a public server yet. Do the steps in order, and do not publish
or announce anything until the checks at the end pass.

## Automated Linux Installer (`deploy/install.sh`)

On Ubuntu/Debian or Fedora/RHEL VMs, clone [`https://github.com/vahak-tech/vahak`](https://github.com/vahak-tech/vahak) and run the interactive, idempotent installer instead of running each manual step below:

```sh
git clone https://github.com/vahak-tech/vahak.git
cd vahak
sudo bash deploy/install.sh
# or non-interactive via env overrides:
sudo VAHAK_DEPLOY_MODE=docker VAHAK_DOMAIN=demo.vahak.tech VAHAK_DB_MODE=sqlite \
  VAHAK_ADMIN_EMAIL=admin@example.org VAHAK_ADMIN_PASSWORD='a long one' \
  bash deploy/install.sh --non-interactive
```

### What `install.sh` does

1. **Collects configuration:** Deployment mode (`docker` Compose or native `systemd`), public domain (`VAHAK_PUBLIC_URL=https://<domain>`), optional `/etc/caddy/Caddyfile` HTTPS reverse proxy, database backend (`sqlite`, managed/external `postgres`, bundled Docker `postgres`, or `turso`), initial admin user (`VAHAK_ADMIN_EMAIL` / hidden `VAHAK_ADMIN_PASSWORD`), and whether to generate `pilot.key` on the server.
2. **Builds missing dashboard assets:** Inside a fresh git clone without `src/vahak/dashboard/static/index.html`, builds `dashboard/` automatically (temporarily downloading Node.js `v24.11.1` if `node >= 22.23.4` is not installed, then removing the temp directory).
3. **Installs & configures the runtime:**
   - **Native `systemd` mode:** Creates the unprivileged system user `vahak` (`--home /var/lib/vahak --shell /usr/sbin/nologin`) owning `/var/lib/vahak` (`VAHAK_DATA_DIR`), installs `uv` and `vahak[postgres,turso]` into `/opt/vahak`, installs a `/usr/local/bin/vahak` wrapper (which loads `/etc/vahak/vahak.env` and drops privileges to `vahak` automatically when run via `sudo vahak ...`), links `vahak-upgrade` and `vahak-uninstall`, writes `0640` `root:vahak` `/etc/vahak/vahak.env` (without plaintext passwords), runs `vahak migrate` + `trusted-proxies 127.0.0.1 ::1`, installs/starts `vahak.service` (plus `vahak-backup.timer` & `/var/backups/vahak` for SQLite), and configures Caddy with `apt` lock waiting (`DPkg::Lock::Timeout=120`).
   - **Docker Compose mode:** Installs Docker + Compose plugin if missing, writes `0600` `.env`, starts the non-root `vahak` container (`VAHAK_DATA_DIR=/data`, plus `postgres:16-alpine` under `--profile postgres` when chosen), scrubs `VAHAK_ADMIN_PASSWORD` from `.env` once `/healthz` passes, sets `trusted-proxies`, and optionally generates `/data/pilot.key`.
4. **Creates initial accounts & keys:** Creates only the single initial admin login (`VAHAK_ADMIN_EMAIL`) via `vahak migrate` and optionally creates `pilot.key`. Read-only demo mode is configured manually afterward (Section 4).

> **Running CLI commands after native `systemd` install:** `/usr/local/bin/vahak` automatically reads `/etc/vahak/vahak.env` (DB URL, data dir `/var/lib/vahak`) and runs as the `vahak` user when invoked with `sudo`:
> ```sh
> sudo vahak status
> sudo vahak pairing create
> sudo vahak admin add-demo --email viewer@example.org
> ```
>
> **Upgrading & uninstalling:** Run `sudo vahak-upgrade` (or `sudo bash deploy/upgrade.sh`) to back up SQLite, upgrade `/opt/vahak`, migrate, and restart `vahak.service`. Run `sudo vahak-uninstall` (or `sudo bash deploy/uninstall.sh`) to remove the service cleanly (add `--purge-data` only if you want to delete `/var/lib/vahak`, `/etc/vahak`, and `/var/backups/vahak`).

## 1. The machine

A small Linux VM with a public IP and a DNS name. Install Python 3.10+, `uv`, and Caddy.

```sh
sudo useradd --system --home /var/lib/vahak --create-home --shell /usr/sbin/nologin vahak
sudo mkdir -p /opt/vahak && sudo chown $USER /opt/vahak
git clone https://github.com/vahak-tech/vahak.git /opt/vahak/src            # or copy the release archive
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

1. `uv run pytest -q`, `ruff`, `uv lock --check`, `tools/check_wheel.py`, dashboard build + audit.
2. Run `tools/gate2_check.py` on a Linux machine with Podman.
3. Tag, then build wheels. **Publishing to PyPI or announcing is a decision for the owner.**
