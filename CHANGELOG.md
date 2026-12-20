# Changelog

All notable changes to `vahak` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this package adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.3] - 2026-12-20

MCP server upgrades (17 tools), cross-bundle follow-up jobs, automated Linux installer, and CLI polish (`vahak-protocol` `2.0`–`2.1`).

### Added
- **Automated Linux Production Installer (`deploy/install.sh`, `deploy/RUNBOOK.md`):** Added interactive and `--non-interactive` setup for Ubuntu/Debian and Fedora/RHEL (Docker Compose or native `systemd` + Caddy HTTPS, SQLite/PostgreSQL/Turso, admin/key provisioning, and optional clean wipe).
- **Pro MCP Server Upgrades (`vahak.commercial.mcp`, `17` tools):** Added `update_source`, multi-artifact ZIP unpacking in `get_page_content`, `discovered_links` and `parent_job_id` follow-up support, bundle/source metadata inspection, and an optional local HTTP nudge from `vahak mcp` stdio so idle Vahans wake immediately without waiting up to `MAX_IDLE_S`.
- **Cross-Bundle Follow-Up Jobs & Discovery UX (`services.jobs`, `dashboard/`):** Added per-job `bundle_id` overrides and `<ParamsForm>` inside `CreateJobFromDiscoveredDialog`, user-controlled discovered links, custom job names, and recovery error clearing.
- **CLI Port Availability Check (`vahak.cli`):** `vahak serve` now checks port binding up front and exits with a clear error suggesting `--port` when the target port is already in use.
- **License & Editions UI (`dashboard/`):** Updated feature labels and added an Editions & Pricing comparison section on `/license`.

### Changed & Fixed
- **MCP UTF-8 Safety:** Enforced UTF-8 stdio JSON-RPC streams in `vahak mcp` and added `PYTHONUTF8`/`PYTHONIOENCODING` guidance in the MCP setup modal for Windows clients.
- **Starter Recipes & Migrate Output (`vahak.recipes`, `vahak.cli`):** Aligned recipe scripts with `Context.params` and `Context.fetch(url)` and clarified `vahak migrate` output messages.

## [0.3.2] - 2026-12-11

Coordinator Docker deployment packaging and documentation updates (`vahak-protocol` `2.0`–`2.1`).

### Added
- **Docker & Compose Deployment (`Dockerfile`, `.dockerignore`, `docker-compose.yml`, `.env.example`):**
  - Added a `python:3.12-slim` non-root `Dockerfile` installing `vahak[postgres,turso]` with prebuilt dashboard static assets, `VAHAK_DATA_DIR=/data` persistence, `/healthz` healthcheck, and entrypoint running `vahak migrate` before `exec vahak serve --host 0.0.0.0 --port 8000`.
  - Added `docker-compose.yml` with default SQLite persistence on `/data` plus an optional `postgres` profile (`postgres:16-alpine` with healthcheck), alongside `.env.example` documenting all coordinator, database, and demo environment variables.

### Changed
- **Documentation (`README.md`):** Updated pipeline copy (`"web page payloads"`), listed `.csv` exports under Community features, updated migration range to `0001`–`0012`, and added a **Docker Quick Start** guide.

## [0.3.1] - 2026-12-11

Public read-only demo hardening, server-wide pairing lockdown, and packaging pin alignment (`vahak-protocol` `2.0`–`2.1`).

### Added
- **Server-Wide Demo Mode & Pairing Lockdown (`vahak.config`, `vahak.cli`, `api.device`):**
  - Added `--demo / --no-demo` (`VAHAK_DEMO=1`), `--lock-pairing / --no-lock-pairing` (`VAHAK_LOCK_PAIRING=1`), `--demo-email` (`VAHAK_DEMO_LOGIN_EMAIL`), and `--docs-url` (`VAHAK_DOCS_URL`, default `https://vahak.tech/docs`) on `vahak serve`.
  - When `demo_mode` is enabled, `POST /v1/pairing/requests` returns `403` server-wide without creating pending device rows; when `lock_pairing` is enabled, `POST /v1/pairing/complete` returns `403` while already-paired Vahans continue operating normally on `/v1/*`.
- **Per-Session Privacy Redaction (`api.views`, `api.admin`, `commercial.api`, `commercial.mcp`):**
  - Masked `egress_ip` / `ip` deterministically (`203.0.113.<n>`), `owner.contact`, `alert_channel.endpoint_url` & sensitive `config` fields, `job.on_complete_webhook_url`, `schedule.on_complete_webhook_url`, `storage_target.endpoint_url` & `access_key_preview`, `rate_state`, `trail` event IPs, and license holder `email` for `read_only` sessions and `read_only` MCP callers while leaving admin and `/v1/*` worker behavior untouched.
  - Returned empty lists on `GET /api/pairing-requests` and `GET /api/pairing-codes` for `read_only` callers.
- **Opt-In 1-Click Demo Login & Header CTA (`api.auth`, `dashboard/`):**
  - Added `GET /api/auth/mode` (`{"demo_enabled": bool}`) and `POST /api/auth/demo-login` (active only when `demo_mode` is `True` and a valid `read_only` demo account exists, with Origin check and IP rate-limiting) plus `docs_url` in `GET /api/me`.
  - Added `"Try Live Read-Only Demo"` button on `/login` and top-right `Demo · Read-only` badge + `Get Vahak` CTA button next to `<LiveIndicator />` in the dashboard shell.
  - Updated `McpSetupDialog` to display all 14 MCP tools (adding `get_page_diff` and `search_pages`) and warn `read_only` demo users that HTTP `/api/mcp` is disabled in demo mode.

### Changed
- Updated `local-worker` optional dependency pin in `pyproject.toml` to `vahan>=0.3,<0.4` (matching `dev`).

## [0.3.0] - 2026-12-10

Use-case enablers across backend services, APIs, recipes, MCP, and Dashboard SPA (`vahak-protocol` `2.0`–`2.1`).

### Added
- **Device Tags & Regional Fan-Out (`models`, `0012`, `services.tags`, `services.jobs`, `services.grants`, `services.results`):**
  - Added `Device.tags`, `Source`/`Job`/`JobSchedule` `target_tags` + `fanout_mode` (`any_one` | `per_tag`), `JobTarget.required_tag` with `(job_id, url, required_tag)` uniqueness, and `Page.required_tag`.
  - Scheduled targets fan out across requested tags (`per_tag`), `grants.next_attempt` matches eligible device tags and sets `Grant.required_tag`, and `_store_page` tracks `previous_page_id` and `changed` independently per `(source_id, url, required_tag)`.
  - Syncs `HeartbeatRequest.tags` from Vahan and supports manual editing via `PATCH /api/devices/{id}`.
- **Script Execution Logs (`Attempt.logs`, `api.views`):** Persists sanitized `AttemptResultRequest.logs` on `Attempt` and returns them on `GET /api/jobs/{id}`, with a Logs Drawer in Job Detail.
- **Exports, CSV & Multi-Artifact ZIP Support (`services.exports`, `services.sinks`, `api.admin`):**
  - Added `csv` export format, `changed_only` filtering, and `unwrap_json` item flattening across `/api/exports`, completion sinks (`on_complete_changed_only`, `on_complete_unwrap_json`), and schedules.
  - Added multi-artifact ZIP unpacking in exports, diffing, and `GET /api/pages/{id}/content?file=...` extraction.
- **Server-Side Diff & Structured JSON Deltas (`services.diff`, `GET /api/pages/{id}/diff`, `commercial.alerts`):**
  - Computes unified `difflib` text hunks and flattened JSON key/value deltas (`added`, `removed`, `modified`) with Data Relay fallback, plus `[tag]` and delta summary formatting for `content_changed` alerts.
- **Trail Filtering & MCP Upgrades (`GET /api/trail`, `commercial.mcp`):** Added `action` (single or comma-separated), `since`, and `until` filters on `/api/trail`; added `get_page_diff` and `search_pages` MCP tools and `csv`/`changed_only`/`unwrap_json` support on `create_export`.
- **Vertical Recipes & Dashboard SPA (`vahak.recipes`, `dashboard/`):**
  - Added `news-feed-watcher`, `pricing-catalog-monitor`, `regulatory-change-watcher`, and `rag-markdown-sync` recipes with JSON Schema `parameters_schema`.
  - Added typed `ParamsForm` renderer, device tag editor/filter, regional matrix & target tag views, Attempt Logs drawer, multi-artifact ZIP preview switcher, server-powered JSON delta diff modal, URL-grouped Change Log, and CSV/filtered export controls.

## [0.2.0] - 2026-12-10

Dual-dialect database support for **PostgreSQL** and **remote SQLite (Turso / libSQL / rqlite)** alongside zero-config local SQLite (`vahak-protocol` `2.0`, 100% Community `$0`).

### Added
- **Configurable Database Backends (`vahak.config`, `vahak.db`):**
  - Default remains zero-config local SQLite (`sqlite+aiosqlite:///{VAHAK_DATA_DIR}/vahak.db` with WAL, `foreign_keys=ON`, and `BEGIN IMMEDIATE`).
  - **PostgreSQL:** `VAHAK_DATABASE_URL` accepting `postgresql://`, `postgres://`, `postgresql+psycopg://`, or `postgresql+asyncpg://`, plus `VAHAK_DATABASE_POOL_SIZE`, `VAHAK_DATABASE_MAX_OVERFLOW`, and `VAHAK_DATABASE_SSL_MODE`. Optional extra: `pip install "vahak[postgres]"`.
  - **Remote SQLite (Turso / libSQL / rqlite):** `VAHAK_DATABASE_URL` accepting `libsql://`, `sqlite+libsql://`, `sqlite+aiolibsql://`, `rqlite://`, or remote host SQLite URLs alongside optional `VAHAK_DATABASE_AUTH_TOKEN`, backed by async drivers or the built-in thread-dispatched sync-dialect adapter. Optional extra: `pip install "vahak[turso]"` / `pip install "vahak[remote-sqlite]"`.
- **Dual-Dialect Migrations & Concurrency (`vahak.migrate`, `migrations/`, `rate_limits`, `schedules`):**
  - Updated `vahak.migrate.upgrade()` and `migrations/env.py` to support offline `--sql`, sync drivers (`sqlite`, `psycopg`, `libsql`), and async-only drivers (`asyncpg`), while scoping `chmod(0o600)` and `batch` table rebuilds cleanly to local SQLite.
  - Added `postgresql_where` clauses matching `sqlite_where` on partial unique indexes in `0003_work.py` and `models/work.py`, and dialect-safe boolean checks in `0011_commercial_full_scheduling.py`.
  - Hardened `rate_limits._entry_for_write()` with dialect-aware `INSERT ... ON CONFLICT DO NOTHING` + row locks (`FOR UPDATE`), and added `FOR UPDATE SKIP LOCKED` on `JobSchedule` due scans.

## [0.1.2] - 2026-12-10

Onboarding, seed discovery, starter templates, MCP setup guidance, and discovery-job sink inheritance (`vahak-protocol` `2.0`, zero schema migrations).

### Added — Backend & CLI
- **Parent→child completion sink inheritance (`vahak.services.jobs`, `vahak.services.sinks`):** Discovery follow-up jobs (auto-created via `extracted_endpoints`, adopted, or created explicitly with `parent_job_id`) inherit `on_complete_export_format`, `on_complete_storage_target_id`, `on_complete_webhook_url`, and signing secret from their parent unless explicitly overridden, and `job_sink` webhook payloads now include `parent_job_id`.
- **Starter bundle recipes & CLI scaffold (`vahak.recipes`, `vahak bundle init`):** Added `vahak bundle init <template> [--list] [--out] [--force]` with five `vahan 0.1.0`-compatible recipes (`static-html`, `json-api`, `browser-render`, `discovery-crawler`, `rss-feed`) plus `GET /api/bundles/recipes`.
- **SSRF-safe Seed Importer (`vahak.services.seeds`, `POST /api/seeds/discover`):** Added XML parsing and safe HTTP discovery for `<urlset>` sitemaps, `<sitemapindex>` recursion, RSS 2.0 feeds, and Atom feeds.

### Added — Dashboard SPA (`dashboard/` → `src/vahak/dashboard/static/`)
- **Sitemap / RSS Seed Importer dialog:** Added URL/XML seed scanning and selection inside `StartJobSection` and `ScheduleFormDialog`.
- **Starter Recipes Gallery (`/bundles`):** Added recipe cards, `vahak bundle init` copy commands, code inspector, and file download buttons.
- **MCP Setup Modal (`/license`):** Added `Connect Vahak MCP Server` modal generating ready-to-paste `claude_desktop_config.json` and Cursor `~/.cursor/mcp.json` configurations for `vahak mcp`.
- **Guided "New Pipeline" Wizard (`/sources`):** Added multi-step wizard chaining Source creation → Bundle/Recipe → Seed URLs & Job/Schedule cadence → Completion Sinks & Alerts.

## [0.1.1] - 2026-12-10

UI polish & observability improvements built cleanly over `0.1.0` endpoints (`vahak-protocol` `2.0`, zero schema migrations).

### Added — Dashboard SPA (`dashboard/` → `src/vahak/dashboard/static/`)
- **Change-status filters on `JobDetail`:** Added `All`, `Changed`, `New`, and `Same` filter chips on the Fetched pages pane wired to `GET /api/pages?changed=...`.
- **Export JSONL on `JobDetail`:** Added **Export JSONL** action alongside **Export ZIP** in the Fetched pages toolbar (`POST /api/exports` with `format: "jsonl"`).
- **Completion sinks in `StartJobSection`:** Exposed `on_complete_storage_target_id`, `on_complete_webhook_url`, and optional `on_complete_webhook_secret` when starting or saving a job from `/sources/:id`.
- **Source Change Log & Rich Preview / Diff Viewer:** Added a **Change Log** tab on `/sources/:id` displaying cross-job URL captures and hash deltas, switchable **Pretty JSON**, **Table**, **Markdown**, and **Raw** preview modes, and a client-side **Diff Viewer** comparing `page_id` against `previous_page_id`.

## [0.1.0] - 2026-12-10

Initial public release of the Vahak fleet control plane and dashboard SPA (`vahak-protocol` `2.0`).

### Added — Community Core (`$0`)
- **Control plane server & schema (`vahak.app`, `vahak.models`, migrations `0001`–`0011`):** FastAPI + async SQLite (`aiosqlite` WAL) backend with strict `org_id` composite foreign-key tenant isolation, Argon2id operator auth, `read_only` demo support, CSRF protection, and SSE live hubs.
- **Fleet & politeness scheduling (`vahak.services`):** Device pairing/approval/revocation, Ed25519 signed bundle registry, shared IP/domain concurrency & backoff pacing (`RateLimitState`, `grants.py`), `after_endpoints` / `as_they_arrive` follow-up pipelines, and 30-second background reaper recovery (`vahak.tasks.reaper`).
- **Storage, delta detection & exports (`vahak.services.results`, `s3`, `exports`, `purges`):** Content-hash delta tracking (`changed`, `previous_hash`, `previous_page_id`), reactive/periodic S3-compatible offload, on-demand Data Relay streaming, `.zip` / `.jsonl` exports, and coordinated edge purges.
- **Dashboard SPA (`dashboard/` → `src/vahak/dashboard/static/`):** Astro + React UI for Fleet Overview, Devices, Sources, Bundles, Jobs (live attempts, fetched pages with `New`/`Same`/`Changed` badges), Hosts, Storage, Events, and License status.
- **Production deployment (`deploy/`):** Caddy reverse proxy, systemd service unit, SQLite backup scripts, and operations guide (`deploy/RUNBOOK.md`).

### Added — Commercial Pro+ Capabilities (`vahak.commercial`, Elastic License 2.0)
- **Offline Ed25519 licensing:** Embedded vendor key verification (`vhk_lic_...` tokens) with strict edition rules (`pro`, `team`, `enterprise`), 14-day expiry soft grace fallback to Community without disrupting core jobs, `GET/PUT/DELETE /api/license`, and `vahak license install|status|remove`.
- **Full recurring scheduler (`vahak.commercial.schedules`):** Event-driven `ScheduleEngine` precision wakeup loop + drift-free slot tracking (`next_slot_at`), IANA/DST-aware 5-field cron & interval parser, quiet windows (`skip` | `defer`), deterministic jitter, `starts_at`/`ends_at`/`max_runs` bounds, `run_once`/`skip`/`catchup` misfire policies, `skip`/`allow`/`queue`/`cancel_previous` overlap policies, consecutive-failure auto-pause circuit breaker, `ScheduleRun` history ledger (`/api/schedules/{id}/runs`), dynamic URL/parameter templates, `/schedules` dashboard view, and `vahak schedule list|runs|run`.
- **Outbound alerts & completion sinks (`vahak.commercial.alerts`, `sinks`):** Signed HMAC-SHA256 webhooks, Slack, Discord, and SMTP email channels, plus automatic `.zip`/`.jsonl` export and completion webhook delivery on job finish.
- **MCP server (`vahak.commercial.mcp`):** JSON-RPC 2.0 Model Context Protocol server over stdio (`vahak mcp`) and `POST /api/mcp` with read-only user enforcement.
