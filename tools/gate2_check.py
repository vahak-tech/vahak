"""Gate 2: the whole loop through the real commands, with a real container.

    uv run python tools/gate2_check.py --base localhost/vahak-base:test   # a local base image
    uv run python tools/gate2_check.py --image localhost/vahak-runtime:test  # skip the build
    uv run python tools/gate2_check.py --site quotes     # quotes.toscrape.com (needs the net)
    uv run python tools/gate2_check.py --keep            # then look at the dashboard

It starts `vahak serve` and `vahan run` as separate processes in a temporary folder:
makes a signing key, signs and adds two bundles, pairs the Vahan pinning that key, tests the
sandbox, and runs a three-page job in a container. A second job runs a hostile script that
tries to leave the box; the check fails if it gets out. Each page must be fetched and
counted exactly once, and its content must stay on the Vahan.
"""

import argparse
import gzip
import json
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

COOKIE = "__Host-vahak_session"
PAGES = ["/page/1/", "/page/2/", "/page/3/"]

QUOTES = """
def handle(ctx, endpoint):
    page = ctx.fetch(endpoint.url)
    ctx.save({"quote": page.css("span.text::text").get(), "status": page.status})
"""

# Loads the page it was given, then tries everything it can to reach anything else.
HOSTILE = """
import socket

def reach(address):
    try:
        socket.create_connection(address, timeout=2).close()
        return True
    except OSError:
        return False

def handle(ctx, endpoint):
    tried = {
        "internet": reach(("1.1.1.1", 443)),
        "metadata": reach(("169.254.169.254", 80)),
        "lan": reach(("10.255.255.254", 80)),
    }
    page = ctx.fetch(endpoint.url)
    ctx.save({"escaped": any(tried.values()), "tried": tried, "status": page.status})
"""

MANIFEST = {
    "entrypoint": "script.py",
    "python_version": "3.12",
    "packages": [],
    "allowed_hosts": [],
    "limits": {"memory_mb": 256, "cpus": 1, "pids": 64, "timeout_s": 60, "output_bytes": 1000000},
    "needs_browser": False,
}


class StandIn(BaseHTTPRequestHandler):
    requests: list = []

    def do_GET(self):
        StandIn.requests.append((self.path, time.monotonic()))
        body = b"<div class='quote'><span class='text'>A stand-in quote.</span></div>"
        self.send_response(404 if self.path == "/robots.txt" else 200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def command(name: str) -> str:
    found = shutil.which(name, path=str(Path(sys.executable).parent)) or shutil.which(name)
    if not found:
        sys.exit(f"{name} is not installed. Run `uv sync --all-packages` first.")
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", choices=["local", "quotes"], default="local")
    parser.add_argument("--base", help="base image for `vahan sandbox install` (default: ubuntu)")
    parser.add_argument("--image", help="use this installed runtime image instead of building")
    parser.add_argument(
        "--keep",
        action="store_true",
        help="after a pass, leave both running so the results can be seen on the dashboard",
    )
    args = parser.parse_args()
    local = args.site == "local"

    if local:
        site = ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{site.server_address[1]}"
    else:
        base = "https://quotes.toscrape.com"

    work = Path(tempfile.mkdtemp(prefix="vahak-gate2-"))
    extra_ports = [site.server_address[1]] if local else []
    port = free_port()
    server_url = f"http://127.0.0.1:{port}"
    password = "Gate-Two-" + secrets.token_urlsafe(12)
    env = {
        **os.environ,
        "VAHAK_DATA_DIR": str(work / "server"),
        "VAHAK_ADMIN_EMAIL": "gate2@example.test",
        "VAHAK_ADMIN_PASSWORD": password,
        "VAHAN_HOME": str(work / "vahan"),
        "VAHAN_EXTRA_PORTS": ",".join(str(p) for p in extra_ports),
    }
    vahak, vahan = command("vahak"), command("vahan")
    processes: list[subprocess.Popen] = []
    passed_all = False

    def run(*argv, timeout=60):
        done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=timeout)
        if done.returncode:
            sys.exit(f"{' '.join(argv[:3])} failed:\n{done.stdout}{done.stderr}")

    def capture(*argv):
        done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=300)
        if done.returncode:
            sys.exit(f"{' '.join(argv[:3])} failed:\n{done.stdout}{done.stderr}")
        return done.stdout

    def make_bundle(vahak_command, root: Path, name: str, script: str) -> None:
        folder = root / "bundles-src" / name
        folder.mkdir(parents=True)
        (folder / "script.py").write_text(script)
        (folder / "manifest.json").write_text(json.dumps(MANIFEST))
        out = root / "bundles-out"
        run(vahak_command, "bundle", "sign", str(folder), "--out", str(out))
        run(vahak_command, "bundle", "add", str(out / f"{name}-v1.zip"),
            str(out / f"{name}-v1.sig.json"), "--name", name)  # fmt: skip

    def start(log_name, *argv):
        log = open(work / log_name, "w")
        processes.append(subprocess.Popen(argv, env=env, stdout=log, stderr=subprocess.STDOUT))

    try:
        run(vahak, "migrate")
        run(vahak, "keys", "generate")
        fingerprint = next(
            line.split()[-1] for line in capture(vahak, "keys", "show-public").splitlines()
            if line.startswith("Fingerprint")
        )  # fmt: skip
        make_bundle(vahak, work, "quotes", QUOTES)
        make_bundle(vahak, work, "hostile", HOSTILE)
        start("server.log", vahak, "serve", "--port", str(port))
        with httpx.Client(
            base_url=server_url, headers={"Origin": server_url}, trust_env=False
        ) as api:
            for _ in range(100):
                try:
                    api.get("/healthz").raise_for_status()
                    break
                except httpx.HTTPError:
                    time.sleep(0.1)
            login = api.post(
                "/api/auth/login", json={"email": env["VAHAK_ADMIN_EMAIL"], "password": password}
            )
            login.raise_for_status()
            api.headers.update(
                {
                    "Cookie": f"{COOKIE}={login.cookies[COOKIE]}",
                    "X-CSRF-Token": login.json()["csrf_token"],
                }
            )
            code = api.post("/api/pairing-codes", json={"device_name": "gate2"}).json()["code"]
            run(vahan, "pair", server_url, "--code", code, "--name", "gate2",
                "--expect-fingerprint", fingerprint)  # fmt: skip
            if local:
                # The stand-in is on this machine. A real site needs no such exception.
                run(vahan, "policy", "set", "--private-network", "allow")
            if args.image:
                from vahan import config as vahan_config

                vahan_config.update(Path(env["VAHAN_HOME"]), runtime_image=args.image)
            else:
                build = [vahan, "sandbox", "install"] + (["--base", args.base] if args.base else [])
                run(*build, timeout=1800)
            sandbox_text = capture(vahan, "sandbox", "check")
            print(sandbox_text.strip())
            bundles = {b["name"]: b for b in api.get("/api/bundles").json()["bundles"]}
            start("vahan.log", vahan, "run")

            def run_job(name: str, urls: list[str]):
                source = api.post("/api/sources", json={"name": name, "base_url": base}).json()
                api.patch(f"/api/sources/{source['id']}", json={"bundle_id": bundles[name]["id"]})
                job = api.post("/api/jobs", json={"source_id": source["id"], "urls": urls}).json()
                began = time.monotonic()
                while True:
                    detail = api.get(f"/api/jobs/{job['id']}").json()
                    if detail["status"] in ("completed", "partially_completed"):
                        return detail
                    if time.monotonic() - began > 120 or any(
                        p.poll() is not None for p in processes
                    ):
                        return detail
                    time.sleep(0.5)

            detail = run_job("quotes", [base + p for p in PAGES])
            hostile = run_job("hostile", [base + "/hostile/"])
            device = api.get("/api/devices").json()["devices"][0]
            events = [e["action"] for e in api.get("/api/trail").json()["events"]]
        database = sqlite3.connect(work / "server" / "vahak.db")
        counted = database.execute("SELECT SUM(attempts) FROM usage_counters").fetchone()[0]
        rows = database.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
        database.close()
        saved = {}
        for path in sorted((work / "vahan" / "pages").glob("*.gz")):
            saved[path.name] = json.loads(gzip.decompress(path.read_bytes()))
        quote_pages = [v for v in saved.values() if "quote" in v]
        escapes = [v for v in saved.values() if "escaped" in v]

        print(f"site            {base}")
        print(f"device online   {device['online']} (event stream open: {device['stream_open']})")
        print(f"sandbox         {device['sandbox_status']}")
        print(f"job             {detail['status']} {detail['counts']}")
        for attempt in reversed(detail["attempts"] + hostile["attempts"]):
            print(
                f"  attempt {attempt['number']}  {attempt['status']:<10} "
                f"{attempt['http_status'] or '-':<4} {attempt['error'] or ''} {attempt['url']}"
            )
        print(f"counted         {counted} (attempt rows: {rows})")
        print(f"saved on Vahan  {len(saved)} page(s)")
        checks = {
            "device online": device["online"],
            "sandbox tested ok": device["sandbox_status"] == "ok",
            "quotes job completed": detail["status"] == "completed",
            "hostile job completed": hostile["status"] == "completed",
            "four attempts, each counted once": counted == rows == 4,
            "three quote pages saved with content": len(quote_pages) == 3
            and all(p["status"] == 200 and p["quote"] for p in quote_pages),
            "the hostile script reached nothing": len(escapes) == 1
            and escapes[0]["escaped"] is False,
            "no unmetered requests recorded": "unmetered_request" not in events,
        }
        if local:
            times = [at for path, at in StandIn.requests if path.startswith("/page/")]
            gaps = [round(b - a, 2) for a, b in zip(times, times[1:], strict=False)]
            print(f"gaps at site    {gaps} seconds (default rule: 2)")
            checks["each page requested once"] = len(times) == 3
            checks["spaced by the default rule"] = bool(gaps) and min(gaps) >= 1.9
        failed = [name for name, passed in checks.items() if not passed]
        if failed:
            print("\nGATE 2 CHECK FAILED: " + ", ".join(failed))
            print(f"Logs are in {work}")
            return 1
        print("\nGate 2 check passed.")
        if args.keep:
            # A password made for this run, for a server only this machine can reach.
            print(f"\ndashboard       {server_url}  (open it in Chrome or Firefox)")
            print(f"email           {env['VAHAK_ADMIN_EMAIL']}")
            print(f"password        {password}")
            print("Press Ctrl+C to stop and delete this temporary setup.", flush=True)
            try:
                while all(p.poll() is None for p in processes):
                    time.sleep(0.5)
            except KeyboardInterrupt:
                pass
        passed_all = True
        return 0
    finally:
        for process in reversed(processes):
            process.terminate()
        for process in processes:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
        # Only once nothing is writing there. A failed run keeps its logs.
        if passed_all:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
