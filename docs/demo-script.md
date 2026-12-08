# Demo script (about 5 minutes)

Setup: a server with a read-only demo login, one paired Vahan on a laptop, one signed bundle
for a friendly site such as quotes.toscrape.com.

1. **The promise (30 s).** Open the dashboard. Point at the banner: honours robots.txt, no proxy
   rotation, no hiding.
2. **A device (30 s).** Devices: the laptop is online, sandbox "ok". Say: it ran its own escape
   test when it started, and runs it again every ten minutes.
3. **A bundle (45 s).** Bundles: the signing key fingerprint, the manifest, the hosts the script
   may use, its limits. Say: the Vahan pinned this key when it paired; any other key is refused.
4. **A job (90 s).** Sources, choose the script, paste three pages, start. Jobs: watch the three
   attempts finish, two seconds apart. Say: that gap is the politeness rule; the site never sees
   more than one visitor.
5. **Where the data went (30 s).** Open the attempts: status, size, timing, no page content.
   On the laptop, `ls ~/.config/vahan/pages` (the Vahan home): the pages are there.
6. **The box (60 s).** `uv run pytest ../vahan/tests/test_sandbox.py -k hostile`: a script
   that tries the internet, the cloud metadata address, the LAN, and rewriting the firewall; all
   blocked. Events: anything a script tried beyond its one navigation is listed there.
7. **Close (15 s).** Vahak runs headless browser renders via `ctx.render()` on Linux, macOS, and Windows nodes, and pairs S3 offload / on-demand Data Relay without ever pooling or rotating proxies.
