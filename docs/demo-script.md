# Demo script (about 5 minutes)

Setup: a server with a read-only demo login (plus an admin session with Pro unlocked if demonstrating schedules/alerts/MCP), one paired Vahan on a laptop, and one signed bundle for a friendly site such as `quotes.toscrape.com` (optionally using `ctx.render()` for JS-rendered pages).

1. **The promise (30 s).** Open the dashboard. Point at the banner: honours `robots.txt`, no proxy rotation, no hiding.
2. **A device (30 s).** Devices: the laptop is online with sandbox `"ok"`. Explain that it ran its own escape self-test before accepting work and re-checks every ten minutes.
3. **A bundle (45 s).** Bundles: show the Ed25519 signing key fingerprint, manifest, allowed hosts, and `needs_browser` / resource limits. Say: the Vahan pinned this key when it paired; any untrusted archive is refused.
4. **A job & deltas (60 s).** Sources -> select the bundle -> paste three pages -> start. Jobs: watch the three attempts finish spaced by politeness rules, then open **Fetched** to show content-hash `New` / `Same` / `Changed` badges and export to `.jsonl` or `.zip` (or push to an S3 target / stream on-demand via Data Relay).
5. **Schedules, alerts & MCP (45 s).** Open **Schedules**: show a timezone-aware cron/interval schedule, next-run preview, quiet window / overlap policies, run history (`drift_ms`, `ScheduleRun`), and an outbound webhook / Slack alert + `vahak mcp` setup.
6. **The box (45 s).** Run `uv run pytest ../vahan/tests/test_sandbox.py -k hostile`: a script that tries the internet, cloud metadata, the LAN, and rewriting the firewall is blocked and recorded under **Events** (`ungranted_request`).
7. **Close (15 s).** Vahak runs headless Chromium renders via `ctx.render()` on Linux, macOS, and Windows worker nodes, keeping scraped bytes at the edge or offloaded cleanly to your S3/disk sinks without ever pooling proxies.
