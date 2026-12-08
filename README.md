# Vahak (The Carrier)

Vahak is a lightweight, **polite-by-design** fleet control plane for web data pipelines. The server (`vahak`) hands out one page at a time to small worker nodes (`vahan`) running on your machines inside locked Podman containers.

Vahak honours `robots.txt`, shares rate limits per domain/host and egress IP, and keeps fetched page contents on the Vahan that fetched them.

## Repository Layout

- `src/vahak/`: FastAPI server, async SQLite models, migrations, CLI, and built dashboard assets
- `dashboard/`: Astro + React SPA built into `src/vahak/dashboard/static/`
- `deploy/`: Caddyfile, systemd units, SQLite backup scripts, and [`deploy/RUNBOOK.md`](deploy/RUNBOOK.md)
- `tests/server/`: Server unit/API tests (run standalone without `vahan`)
- `tests/e2e/`: End-to-end server + `vahan` worker tests
- `tools/`: [`check_wheel.py`](tools/check_wheel.py), [`gate2_check.py`](tools/gate2_check.py), [`dashboard_check.py`](tools/dashboard_check.py)

## Development

```sh
uv sync
uv run pytest -q tests/server
uv run pytest -q
uv run ruff check . && uv run ruff format --check .
cd dashboard && npm ci && npm run check && npm run build
uv run python tools/check_wheel.py
```

For multi-repo editable development alongside `../vahak-protocol` and `../vahan`, run `uv sync --all-packages` from the parent workspace directory.
