# Vahak (The Carrier)

Vahak is a lightweight, **polite-by-design** fleet control plane for recurring web data pipelines. The server (`vahak`) dispatches one granted page at a time to worker nodes ([`vahan`](https://github.com/vahak-tech/vahan)) running on your machines inside locked Podman containers.

Vahak honours `robots.txt`, coordinates shared rate limits across your egress IPs and domains, tracks content-hash deltas, and keeps web page payloads on the Vahan that fetched them (with optional S3 offload and on-demand Data Relay streaming).

## Installation

Requires Python 3.10+.

```sh
pip install vahak
# optional: PostgreSQL backend (psycopg / asyncpg) or Turso / libSQL remote SQLite
pip install "vahak[postgres]"
pip install "vahak[turso]"
# optional: include the worker in the same environment
pip install "vahak[local-worker]"
```

## Quick Start

```sh
export VAHAK_DATA_DIR=./vahak-data
export VAHAK_ADMIN_EMAIL=admin@example.test
export VAHAK_ADMIN_PASSWORD='Choose-A-Strong-Password-12'

vahak migrate
vahak keys generate
vahak serve --host 127.0.0.1 --port 8080
```

By default Vahak stores state in local SQLite (`${VAHAK_DATA_DIR}/vahak.db`). To use PostgreSQL or remote SQLite (such as Turso/libSQL) instead, set `VAHAK_DATABASE_URL` before running `vahak migrate` and `vahak serve`:

```sh
# PostgreSQL (requires `pip install "vahak[postgres]"`)
export VAHAK_DATABASE_URL="postgresql://user:pass@db.example.com:5432/vahak"
export VAHAK_DATABASE_SSL_MODE="require"

# Turso / libSQL (requires `pip install "vahak[turso]"`)
export VAHAK_DATABASE_URL="libsql://your-db-org.turso.io"
export VAHAK_DATABASE_AUTH_TOKEN="your-turso-auth-token"
```

## Docker Quick Start

Run the coordinator server in Docker (`vahan` workers stay installed on your host machines to manage Podman sandboxes):

```sh
cd dashboard && npm ci && npm run build && cd ..
cp .env.example .env   # set VAHAK_ADMIN_EMAIL & VAHAK_ADMIN_PASSWORD
docker compose up -d --build
```

To run with the bundled PostgreSQL service, set `VAHAK_DATABASE_URL=postgresql://vahak:vahak@postgres:5432/vahak` and `VAHAK_DATABASE_SSL_MODE=disable` in `.env`, then run `docker compose --profile postgres up -d --build`.

## Linux Production Installer

For Ubuntu/Debian/RHEL servers with Caddy TLS, choose between Docker Compose and native `systemd` using [`deploy/install.sh`](deploy/install.sh):

```sh
sudo bash deploy/install.sh
```

See [`deploy/RUNBOOK.md`](deploy/RUNBOOK.md) for `--non-interactive` environment overrides, database options, manual read-only demo mode setup, and post-install verification steps.

## Public Read-Only Demo Mode

To host a public read-only demo instance alongside live paired Vahans:

```sh
vahak admin add-demo --email demo@example.test
vahak serve --host 127.0.0.1 --port 8080 --demo --lock-pairing --demo-email demo@example.test
```

`--demo` (`VAHAK_DEMO=1`) blocks unsolicited `POST /v1/pairing/requests` server-wide, enables the optional `"Try Live Read-Only Demo"` login for a `read_only` account (`--demo-email` / `VAHAK_DEMO_LOGIN_EMAIL`, or auto-selected if omitted), redacts IPs, owner contacts, webhook/S3 endpoints, and license email for `read_only` sessions, and shows a `Demo · Read-only` badge plus `Get Vahak` CTA (`--docs-url` / `VAHAK_DOCS_URL`) in the dashboard header. `--lock-pairing` (`VAHAK_LOCK_PAIRING=1`) also disables `POST /v1/pairing/complete` once demo workers are paired.

## Community vs. Commercial Pro+

- **Community (`$0`, Elastic License 2.0):** Single operator + unlimited `read_only` demo users, unlimited Vahans and runs, device pairing & key rotation, Ed25519 signed bundles, shared politeness/backoff rate limits, follow-up discovery jobs, content-hash change tracking (`New` / `Same` / `Changed`), S3 offload, Data Relay, `.zip`/`.jsonl`/`.csv` exports, and purges.
- **Pro (`vahak.commercial`):** Offline Ed25519 signed license keys (`vahak license install`), timezone/DST-aware cron & interval scheduling (`vahak schedule`), misfire/overlap/failure circuit-breaker policies, outbound alert channels (signed webhooks, Slack, Discord, SMTP email) & auto-export/webhook completion sinks, plus the Model Context Protocol server (`vahak mcp` / `POST /api/mcp`).

## Repository Layout

- `src/vahak/`: FastAPI server, dual-dialect SQLAlchemy (`aiosqlite` / PostgreSQL / remote SQLite) models, migrations (`0001`–`0012`), CLI, commercial modules (`src/vahak/commercial/`), and built dashboard SPA
- `dashboard/`: Astro + React SPA built into `src/vahak/dashboard/static/`
- `deploy/`: [`install.sh`](deploy/install.sh), Caddyfile, systemd units, SQLite backup scripts, and [`deploy/RUNBOOK.md`](deploy/RUNBOOK.md)
- [`Dockerfile`](Dockerfile) / [`docker-compose.yml`](docker-compose.yml) / [`.env.example`](.env.example): Coordinator container image and Compose stack (SQLite default + optional `postgres` profile)
- `docs/`: Walkthrough guide in [`docs/demo-script.md`](docs/demo-script.md)
- `tests/server/`: Server API & licensing/scheduling tests (run standalone without `vahan`)
- `tests/e2e/`: End-to-end server + `vahan` worker tests
- `tools/`: [`check_wheel.py`](tools/check_wheel.py), [`gate2_check.py`](tools/gate2_check.py), [`dashboard_check.py`](tools/dashboard_check.py)

## Development

```sh
uv sync
uv run pytest -q tests/server tests/e2e
uv run ruff check . && uv run ruff format --check .
cd dashboard && npm ci && npm run check && npm run build
uv run python tools/check_wheel.py
```

For multi-repo editable development alongside `../vahak-protocol` and `../vahan`, run `uv sync --all-packages` from the parent workspace directory.

See [`CHANGELOG.md`](CHANGELOG.md) for release history and [`LICENSE`](LICENSE) for Elastic License 2.0 terms.
