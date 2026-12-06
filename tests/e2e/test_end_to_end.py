"""The whole loop on one machine: server, website and Vahans, all real."""

import asyncio
import gzip
import json
from datetime import timedelta

from e2e_helpers import TEST_IMAGE, Reply, needs_podman, upload_bundle
from sqlalchemy import func, select

from vahak.ids import utcnow
from vahak.models import Attempt, UsageCounter
from vahak.tasks import reaper
from vahan import config as vahan_config
from vahan.gate import Gate
from vahan.grant_loop import Stop
from vahan.sandbox.manager import SandboxManager


async def start_job(pilot, urls, *, interval_ms=None, name="local"):
    source = (await pilot.post("/api/sources", json={"name": name, "base_url": urls[0]})).json()
    if interval_ms is not None:
        await pilot.put(
            f"/api/sources/{source['id']}/rate-limits",
            json={
                "scope": "host",
                "name": "127.0.0.1",
                "min_interval_ms": interval_ms,
                "max_concurrency": 1,
            },
        )
    linked = await pilot.patch(f"/api/sources/{source['id']}", json={"bundle_id": pilot.bundle_id})
    assert linked.status_code == 200, linked.text
    made = await pilot.post("/api/jobs", json={"source_id": source["id"], "urls": urls})
    assert made.status_code == 201, made.text
    return made.json()


def job_reaches(pilot, job_id, status):
    async def check():
        detail = (await pilot.get(f"/api/jobs/{job_id}")).json()
        return detail if detail["status"] == status else None

    return check


async def billed(server):
    async with server.state.db.read() as session:
        counter = await session.scalar(select(func.sum(UsageCounter.attempts))) or 0
        rows = await session.scalar(select(func.count()).select_from(Attempt))
    return counter, rows


async def test_a_vahan_pairs_and_shows_online(pilot, make_machine, eventually):
    machine = await make_machine("laptop")

    async def online():
        device = (await pilot.get(f"/api/devices/{machine.device_id}")).json()
        ready = device["online"] and device["stream_open"] and device["capabilities"].get("sandbox")
        return device if ready else None

    device = await eventually(online)
    assert device["status"] == "paired" and device["egress_ip"] == "127.0.0.1"
    assert device["sandbox_status"] == "ok"


async def test_one_attempt_runs_and_is_counted_once(server, pilot, site, make_machine, eventually):
    site.routes["/quote"] = Reply(body=b"<span class='text'>hello</span>")
    machine = await make_machine("laptop")
    job = await start_job(pilot, [site.url("/quote")])
    detail = await eventually(job_reaches(pilot, job["id"], "completed"))
    assert [(a["status"], a["http_status"]) for a in detail["attempts"]] == [("succeeded", 200)]
    assert await billed(server) == (1, 1)
    assert site.paths() == ["/robots.txt", "/quote"]
    # The content stayed on the Vahan; the server holds only the record.
    saved = list((machine.home / "pages").glob("*.gz"))
    assert len(saved) == 1
    pages = (await pilot.get(f"/api/pages?job_id={job['id']}")).json()["pages"]
    assert pages[0]["size_bytes"] == len(b"<span class='text'>hello</span>")
    assert "hello" not in str(pages)


async def test_two_vahans_behind_one_ip_are_spaced_by_the_rule(
    server, pilot, site, make_machine, eventually
):
    await make_machine("a")
    await make_machine("b")
    urls = [site.url(f"/p{i}") for i in range(5)]
    job = await start_job(pilot, urls, interval_ms=700)
    await eventually(job_reaches(pilot, job["id"], "completed"), timeout=20)
    assert await billed(server) == (5, 5)
    times = [at for path, at, _ in site.requests if path.startswith("/p")]
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert len(times) == 5 and min(gaps) >= 0.65, gaps


async def test_a_killed_vahan_is_recovered_by_another(
    server, pilot, site, make_machine, eventually
):
    site.routes["/slow"] = Reply(delay=1.5)
    first = await make_machine("unplugged")
    job = await start_job(pilot, [site.url("/slow")], interval_ms=100)

    async def requested():
        return "/slow" in site.paths()

    await eventually(requested)
    await first.kill()
    second = await make_machine("survivor")
    # Five minutes of silence, without waiting for them.
    assert (await reaper.run_once(server.state, utcnow() + timedelta(minutes=6))) != []
    site.routes["/slow"] = Reply()
    detail = await eventually(job_reaches(pilot, job["id"], "completed"), timeout=20)
    attempts = sorted(detail["attempts"], key=lambda a: a["number"])
    assert [a["status"] for a in attempts] == ["lost", "succeeded"]
    assert attempts[1]["retry_of"] == attempts[0]["id"]
    assert attempts[1]["device_id"] == second.device_id
    assert await billed(server) == (2, 2)
    trail = (await pilot.get("/api/trail")).json()["events"]
    assert "attempt_lost" in [e["action"] for e in trail]


async def test_a_restarted_vahan_does_not_repeat_the_request(
    server, pilot, site, make_machine, eventually
):
    site.routes["/slow"] = Reply(delay=1.0)
    machine = await make_machine("restarts")
    job = await start_job(pilot, [site.url("/slow")], interval_ms=100)

    async def requested():
        return "/slow" in site.paths()

    await eventually(requested)
    await machine.kill()
    machine.start()
    detail = await eventually(job_reaches(pilot, job["id"], "partially_completed"), timeout=20)
    assert [(a["status"], a["error"]) for a in detail["attempts"]] == [("failed", "interrupted")]
    assert site.paths().count("/slow") == 1
    assert await billed(server) == (1, 1)


async def test_work_survives_a_server_restart(server, pilot, site, make_machine, eventually):
    site.routes["/slow"] = Reply(delay=1.0)
    await make_machine("patient")
    job = await start_job(pilot, [site.url("/slow")])

    async def requested():
        return "/slow" in site.paths()

    await eventually(requested)
    await server.stop()  # the result has nowhere to go
    await server.start()
    detail = await eventually(job_reaches(pilot, job["id"], "completed"), timeout=30)
    assert [a["status"] for a in detail["attempts"]] == ["succeeded"]
    assert site.paths().count("/slow") == 1


async def test_pause_and_resume_from_the_dashboard(pilot, site, make_machine, eventually):
    machine = await make_machine("pausable")

    async def connected():
        return (await pilot.get(f"/api/devices/{machine.device_id}")).json()["stream_open"]

    await eventually(connected)
    await pilot.post(f"/api/devices/{machine.device_id}/pause")

    async def paused():
        return machine.worker.paused

    await eventually(paused)
    job = await start_job(pilot, [site.url("/a")])
    await asyncio.sleep(0.5)
    assert site.requests == []
    await pilot.post(f"/api/devices/{machine.device_id}/resume")
    await eventually(job_reaches(pilot, job["id"], "completed"))


async def test_revoking_stops_the_vahan(pilot, make_machine, eventually):
    machine = await make_machine("revoked")

    async def connected():
        return (await pilot.get(f"/api/devices/{machine.device_id}")).json()["stream_open"]

    await eventually(connected)
    await pilot.post(f"/api/devices/{machine.device_id}/revoke")

    async def stopped():
        return machine.task.done()

    await eventually(stopped)
    assert isinstance(machine.task.exception(), Stop)


async def test_robots_is_honoured_end_to_end(server, pilot, site, make_machine, eventually):
    site.routes["/robots.txt"] = Reply(body=b"User-agent: *\nDisallow: /no\n")
    await make_machine("polite")
    job = await start_job(pilot, [site.url("/no/entry"), site.url("/yes")], interval_ms=100)
    detail = await eventually(job_reaches(pilot, job["id"], "completed"))
    assert detail["counts"] == {"blocked": 1, "succeeded": 1}
    assert "/no/entry" not in site.paths()
    async with server.state.db.read() as session:
        assert await session.scalar(select(func.sum(UsageCounter.attempts))) == 1


async def test_a_slow_robots_file_does_not_squeeze_the_gap_between_pages(
    pilot, site, make_machine, eventually
):
    # The first page leaves late because robots.txt is read first. The next one must
    # still wait the whole interval after it.
    site.routes["/robots.txt"] = Reply(404, delay=0.6)
    await make_machine("laptop")
    job = await start_job(pilot, [site.url("/1"), site.url("/2")], interval_ms=1000)
    await eventually(job_reaches(pilot, job["id"], "completed"))
    first, second = [at for path, at, _ in site.requests if path != "/robots.txt"]
    assert second - first >= 0.98


# --- the real sandbox, end to end ---------------------------------------------------

REAL_SCRIPT = """
def handle(ctx, endpoint):
    page = ctx.fetch(endpoint.url)
    ctx.save({"title": page.css("title::text").get(), "status": page.status})
    ctx.endpoints(page.css("a::attr(href)").getall())
"""


@needs_podman
async def test_a_real_script_runs_in_a_real_container_and_its_page_stays_on_the_device(
    server, pilot, site, make_machine, eventually
):
    site.routes["/q"] = Reply(
        body=b"<html><title>Quotes</title><a href='/next'>n</a><a href='/other'>o</a></html>"
    )
    bundle_id = await upload_bundle(pilot, server, REAL_SCRIPT)
    source = (
        await pilot.post("/api/sources", json={"name": "real", "base_url": site.url("/q")})
    ).json()
    await pilot.patch(f"/api/sources/{source['id']}", json={"bundle_id": bundle_id})

    machine = await make_machine("boxed", start=False)
    vahan_config.update(machine.home, runtime_image=TEST_IMAGE)
    machine.worker.manager = SandboxManager(
        Gate(), lambda: vahan_config.load(machine.home), ports=(site.port, 80, 443)
    )
    machine.start()
    made = await pilot.post("/api/jobs", json={"source_id": source["id"], "urls": [site.url("/q")]})
    detail = await eventually(job_reaches(pilot, made.json()["id"], "completed"), timeout=90)
    assert [(a["status"], a["http_status"]) for a in detail["attempts"]] == [("succeeded", 200)]
    saved = list((machine.home / "pages").glob("*.gz"))
    assert len(saved) == 1
    assert json.loads(gzip.decompress(saved[0].read_bytes())) == {"title": "Quotes", "status": 200}
    # The script's links became endpoints on a prepared follow-up job.
    assert {t["url"] for t in detail["targets"]} == {site.url("/q")}
    all_jobs = (await pilot.get("/api/jobs")).json()["jobs"]
    follow_ups = [j for j in all_jobs if j.get("parent_job_id") == made.json()["id"]]
    assert len(follow_ups) == 1 and follow_ups[0]["status"] == "prepared"
    follow_detail = (await pilot.get(f"/api/jobs/{follow_ups[0]['id']}")).json()
    assert {t["url"] for t in follow_detail["targets"]} == {
        site.url("/next"),
        site.url("/other"),
    }
    assert all(t["origin"] == "parsed" for t in follow_detail["targets"])
