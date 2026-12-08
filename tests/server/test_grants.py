"""Grants, results, spacing, lost attempts and job status, over the wire contract."""

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from vahak.ids import utcnow
from vahak.models import Attempt, Device, Event, Page, PageCopy, RateLimitState
from vahak.services.psl import registrable_domain
from vahak.tasks import reaper

SITE = "https://quotes.example.com"
RETRY = "x-vahak-retry-after-ms"


def urls(count, base=SITE):
    return [f"{base}/page/{i}" for i in range(1, count + 1)]


def page(uid, url=SITE, **extra):
    return {
        "uid": uid,
        "url": url,
        "http_status": 200,
        "fetched_at": "2026-11-29T10:00:00Z",
        "content_hash": "sha256:abc",
        "size_bytes": 10,
        **extra,
    }


async def attempts_recorded(state):
    """Attempt rows representing non-preflight execution attempts."""
    from vahak_protocol.jobs import PREFLIGHT_ERRORS

    async with state.db.read() as session:
        return (
            await session.scalar(
                select(func.count())
                .select_from(Attempt)
                .where(func.coalesce(Attempt.error, "").not_in(PREFLIGHT_ERRORS))
            )
            or 0
        )


async def rewind(state, seconds=3600):
    """Let the politeness interval pass without sleeping."""
    async with state.db.write() as session:
        for row in await session.scalars(select(RateLimitState)):
            if row.last_request_at:
                row.last_request_at -= timedelta(seconds=seconds)


async def test_one_attempt_runs_and_is_counted_once(state, admin, make_vahan, make_job):
    job = await make_job(urls(1))
    vahan = await make_vahan()
    granted = await vahan.next()
    assert granted.status_code == 200, granted.text
    grant = granted.json()
    assert grant["endpoint"] == urls(1)[0] and grant["resumed"] is False
    assert grant["attempt"]["number"] == 1 and grant["instruction"]["entrypoint"] == "main.py"
    assert 0 <= grant["wait_ms"] <= 10 and 59_000 <= grant["valid_for_ms"] <= 60_010

    # A lost response: the same attempt comes back with no duplicate row.
    again = (await vahan.next()).json()
    assert again["resumed"] is True and again["attempt"]["id"] == grant["attempt"]["id"]
    assert await attempts_recorded(state) == 1

    body = {"status": "succeeded", "http_status": 200, "page": page("u1")}
    first = await vahan.result(grant["attempt"]["id"], **body)
    repeat = await vahan.result(grant["attempt"]["id"], **body)
    assert first.status_code == 200 and first.json() == repeat.json()
    assert first.json()["page_id"] and first.json()["want_content"] is False
    late = await vahan.result(grant["attempt"]["id"], status="failed")
    assert late.status_code == 200  # a finished attempt does not change
    detail = (await admin.get(f"/api/jobs/{job['id']}")).json()
    assert detail["status"] == "completed" and detail["total_pages"] == 1
    assert [a["status"] for a in detail["attempts"]] == ["succeeded"]
    assert await attempts_recorded(state) == 1
    async with state.db.read() as session:
        assert await session.scalar(select(func.count()).select_from(Page)) == 1
        assert (await session.scalar(select(PageCopy))).location == "device"
    source = (await admin.get(f"/api/sources/{job['source_id']}")).json()
    assert source["total_runs"] == 1 and source["last_run_status"] == "completed"
    assert (await vahan.next()).status_code == 204


async def test_two_vahans_never_get_the_same_target(state, make_vahan, make_job):
    rules = [("host", "quotes.example.com", 0, 5)]
    await make_job(urls(3), rules=rules)
    a, b = await make_vahan("a", "203.0.113.1"), await make_vahan("b", "203.0.113.2")
    first, second = (await a.next()).json(), (await b.next()).json()
    assert first["endpoint"] != second["endpoint"]
    assert await attempts_recorded(state) == 2


async def test_concurrent_requests_cannot_double_grant(state, make_vahan, make_job):
    import asyncio

    await make_job(urls(1), rules=[("host", "quotes.example.com", 0, 20)])
    vahans = [await make_vahan(f"v{i}", f"203.0.113.{i + 1}") for i in range(6)]
    answers = await asyncio.gather(*(v.next() for v in vahans))
    assert sorted(a.status_code for a in answers) == [200] + [204] * 5
    assert await attempts_recorded(state) == 1


async def test_one_ip_is_spaced_by_the_rule(state, make_vahan, make_job):
    await make_job(urls(3), rules=[("host", "quotes.example.com", 5000, 1)])
    a, b = await make_vahan("a"), await make_vahan("b")  # the same address
    first = (await a.next()).json()
    full = await b.next()
    assert full.status_code == 204 and full.headers[RETRY] == "250"
    await a.result(first["attempt"]["id"], http_status=200)
    second = (await b.next()).json()
    assert 4000 < second["wait_ms"] <= 5000
    assert 59_000 <= second["valid_for_ms"] <= 60_010


async def test_the_default_rule_is_two_seconds_and_one_at_a_time(make_vahan, make_job):
    await make_job(urls(3))
    a = await make_vahan("a")
    first = (await a.next()).json()
    await a.result(first["attempt"]["id"])
    assert 1500 < (await a.next()).json()["wait_ms"] <= 2000


async def test_two_vahans_behind_one_ip_get_the_strictest_rule(make_vahan, make_job):
    """Host and registrable-domain rules both apply, across two sources on one site."""
    await make_job(
        urls(2, "https://a.shop.example.co.uk"),
        name="A",
        rules=[
            ("host", "a.shop.example.co.uk", 100, 5),
            ("registrable_domain", "example.co.uk", 7000, 5),
        ],
    )
    await make_job(
        urls(2, "https://b.shop.example.co.uk"),
        name="B",
        rules=[("registrable_domain", "example.co.uk", 7000, 5)],
    )
    a, b = await make_vahan("a"), await make_vahan("b")
    first = (await a.next()).json()
    jobs_b = (await b.next()).json()
    assert first["wait_ms"] <= 10 and 6000 < jobs_b["wait_ms"] <= 7000


async def test_domain_concurrency_is_shared_between_hosts(make_vahan, make_job):
    await make_job(
        ["https://a.example.com/1", "https://b.example.com/1"],
        rules=[("registrable_domain", "example.com", 0, 1)],
    )
    a, b = await make_vahan("a"), await make_vahan("b")
    assert (await a.next()).status_code == 200
    assert (await b.next()).status_code == 204


async def test_two_orgs_share_one_rate_entry(config, state, make_vahan, make_job):

    from server_helpers import PASSWORD, client_for, sign_in

    from vahak.app import create_app
    from vahak.auth.passwords import hash_password
    from vahak.models import Org, User

    await make_job(urls(2), rules=[("host", "quotes.example.com", 9000, 1)])
    mine = await make_vahan("mine", "203.0.113.40")
    assert (await mine.next()).status_code == 200

    async with state.db.write() as session:
        org = Org(name="Other")
        session.add(org)
        await session.flush()
        session.add(
            User(org_id=org.id, email="other@example.test", password_hash=hash_password(PASSWORD))
        )
    other_app = create_app(config)
    try:
        async with client_for(other_app, "198.51.100.9") as boss:
            await sign_in(boss, email="other@example.test")
            theirs = await _pair(other_app, boss, "theirs", "203.0.113.40")
            source = (
                await boss.post("/api/sources", json={"name": "Same site", "base_url": SITE})
            ).json()
            await boss.post("/api/jobs", json={"source_id": source["id"], "urls": urls(1)})
            blocked = await theirs.next()
            assert blocked.status_code == 204  # the other org's slot is still held
        async with state.db.read() as session:
            entries = list(
                await session.scalars(select(RateLimitState).where(RateLimitState.scope == "host"))
            )
        assert len(entries) == 1 and entries[0].in_flight == 1
    finally:
        await other_app.state.vahak.db.dispose()


async def _pair(app, boss, name, ip):
    from server_helpers import V1, FakeVahan, client_for, identity

    code = (await boss.post("/api/pairing-codes", json={"device_name": name})).json()["code"]
    client = client_for(app, ip, headers=V1)
    done = (await client.post("/v1/pairing/complete", json={"code": code, **identity(name)})).json()
    client.headers["Authorization"] = f"Bearer {done['token']}"
    return FakeVahan(client, done["device_id"], done["token"])


async def test_429_with_retry_after_pauses_the_source_on_that_ip(
    state, admin, make_vahan, make_job
):
    await make_job(urls(3), rules=[("host", "quotes.example.com", 0, 1)])
    a, b = await make_vahan("a"), await make_vahan("b")
    far = await make_vahan("far", "203.0.113.200")
    first = (await a.next()).json()
    await a.result(
        first["attempt"]["id"],
        status="failed",
        http_status=429,
        retry_after_s=20,
        signal="rate_limited",
    )
    waiting = await b.next()
    assert waiting.status_code == 204 and 18_000 < int(waiting.headers[RETRY]) <= 20_001
    rate = (await admin.get("/api/rate-state")).json()["entries"]
    assert [(e["host"], e["state"]) for e in rate] == [("quotes.example.com", "backing_off")]
    # Another IP carries on.
    assert (await far.next()).status_code == 200


async def test_backoff_doubles_without_a_retry_after_and_a_success_resets_it(
    state, make_vahan, make_job
):
    await make_job(urls(5), rules=[("host", "quotes.example.com", 0, 1)])
    vahan = await make_vahan()
    seen = []
    for _ in range(3):
        grant = (await vahan.next()).json()
        await vahan.result(grant["attempt"]["id"], status="failed", http_status=503)
        async with state.db.write() as session:
            row = await session.scalar(select(RateLimitState).where(RateLimitState.scope == "host"))
            seen.append(round((row.backoff_until - utcnow()).total_seconds()))
            row.backoff_until = None
    assert seen == [30, 60, 120]
    grant = (await vahan.next()).json()
    await vahan.result(grant["attempt"]["id"], http_status=200)
    assert state.memory.refusals == {}


async def test_a_block_holds_until_the_admin_lifts_it(state, admin, make_vahan, make_job):
    await make_job(urls(3), rules=[("host", "quotes.example.com", 0, 1)])
    vahan = await make_vahan()
    grant = (await vahan.next()).json()
    await vahan.result(grant["attempt"]["id"], status="failed", http_status=403, signal="blocked")
    assert (await vahan.next()).status_code == 204
    await rewind(state, 10**6)
    assert (await vahan.next()).status_code == 204
    entry = (await admin.get("/api/rate-state")).json()["entries"][0]
    assert entry["state"] == "blocked" and entry["backoff_until"] is None
    lifted = await admin.post(
        "/api/rate-state/unblock", json={"host": entry["host"], "egress_ip": entry["egress_ip"]}
    )
    assert lifted.status_code == 204
    assert (await vahan.next()).status_code == 200


async def test_a_very_long_retry_after_becomes_a_block(admin, make_vahan, make_job):
    await make_job(urls(2))
    vahan = await make_vahan()
    grant = (await vahan.next()).json()
    await vahan.result(
        grant["attempt"]["id"], status="failed", http_status=429, retry_after_s=86_400
    )
    assert (await admin.get("/api/rate-state")).json()["entries"][0]["state"] == "blocked"


async def test_crawl_delay_stretches_the_interval(make_vahan, make_job):
    await make_job(urls(3))
    vahan = await make_vahan()
    first = (await vahan.next()).json()
    await vahan.result(first["attempt"]["id"])
    second = (await vahan.next(crawl_delay_s=10)).json()
    assert 9000 < second["wait_ms"] <= 10_000


async def test_robots_blocked_results_are_aborted_without_page(state, admin, make_vahan, make_job):
    job = await make_job(urls(2), rules=[("host", "quotes.example.com", 0, 1)])
    vahan = await make_vahan()
    first = (await vahan.next()).json()
    await vahan.result(first["attempt"]["id"], status="blocked", error="blocked_by_robots")
    assert await attempts_recorded(state) == 0
    second = (await vahan.next()).json()
    await vahan.result(second["attempt"]["id"], http_status=200)
    assert await attempts_recorded(state) == 1
    detail = (await admin.get(f"/api/jobs/{job['id']}")).json()
    assert sorted(t["status"] for t in detail["targets"]) == ["blocked", "succeeded"]
    assert detail["status"] == "partially_completed"
    # A blocked endpoint is retried only when it is named.
    assert (await admin.post(f"/api/jobs/{job['id']}/retry-failed", json={})).json()["counts"][
        "blocked"
    ] == 1
    blocked = next(t for t in detail["targets"] if t["status"] == "blocked")
    reopened = await admin.post(
        f"/api/jobs/{job['id']}/retry-failed", json={"target_ids": [blocked["id"]]}
    )
    assert reopened.json()["status"] == "running"


async def test_all_blocked_job_is_partially_completed_and_blocked_targets_can_be_split_or_ignored(
    admin, make_vahan, make_job
):
    job = await make_job(urls(2), rules=[("host", "quotes.example.com", 0, 1)])
    follow = (
        await admin.post(
            "/api/jobs",
            json={
                "source_id": job["source_id"],
                "urls": urls(1, "https://quotes.example.com/follow"),
                "start": False,
                "parent_job_id": job["id"],
                "start_mode": "after_endpoints",
            },
        )
    ).json()
    vahan = await make_vahan()
    for _ in range(2):
        grant = (await vahan.next()).json()
        await vahan.result(grant["attempt"]["id"], status="blocked", error="blocked_by_owner")

    detail = (await admin.get(f"/api/jobs/{job['id']}")).json()
    assert detail["status"] == "partially_completed"
    assert detail["counts"] == {"blocked": 2}
    # Follow-up stays prepared because the parent did not complete cleanly.
    assert (await admin.get(f"/api/jobs/{follow['id']}")).json()["status"] == "prepared"

    blocked_ids = [t["id"] for t in detail["targets"]]
    split = await admin.post(
        f"/api/jobs/{job['id']}/split-failed", json={"target_ids": [blocked_ids[0]]}
    )
    assert split.status_code == 201 and split.json()["counts"] == {"pending": 1}
    ignored = await admin.post(
        f"/api/jobs/{job['id']}/ignore-failed", json={"target_ids": [blocked_ids[1]]}
    )
    assert ignored.json()["status"] == "completed"


async def test_rate_state_escalation_and_crawl_delay_survive_memory_reset(
    state, make_vahan, make_job
):
    await make_job(urls(6), rules=[("host", "quotes.example.com", 0, 1)])
    vahan = await make_vahan()
    seen = []
    for _ in range(3):
        grant = (await vahan.next()).json()
        await vahan.result(grant["attempt"]["id"], status="failed", http_status=503)
        async with state.db.write() as session:
            row = await session.scalar(select(RateLimitState).where(RateLimitState.scope == "host"))
            seen.append(round((row.backoff_until - utcnow()).total_seconds()))
            row.backoff_until = None
        # Simulate a server restart dropping in-memory RateMemory.
        state.memory.refusals.clear()
        state.memory.backoffs.clear()
    assert seen == [30, 60, 120]

    grant = (await vahan.next()).json()
    await vahan.result(grant["attempt"]["id"], http_status=200)
    assert state.memory.refusals == {}

    # Crawl-delay survives an in-memory clear too.
    g2 = (await vahan.next(crawl_delay_s=9)).json()
    state.memory._crawl_delay.clear()
    await vahan.result(g2["attempt"]["id"], http_status=200)
    await rewind(state, seconds=9)
    g3 = (await vahan.next()).json()
    assert 8000 < g3["wait_ms"] <= 9000


async def test_blocked_for_another_reason_is_a_failed_attempt(state, make_vahan, make_job):
    await make_job(urls(1))
    vahan = await make_vahan()
    grant = (await vahan.next()).json()
    await vahan.result(grant["attempt"]["id"], status="blocked", error="something_else")
    assert await attempts_recorded(state) == 1


async def test_a_page_that_loads_with_an_error_status_fails_the_endpoint(
    admin, make_vahan, make_job
):
    job = await make_job(urls(1))
    vahan = await make_vahan()
    grant = (await vahan.next()).json()
    await vahan.result(grant["attempt"]["id"], http_status=404, page=page("u", http_status=404))
    detail = (await admin.get(f"/api/jobs/{job['id']}")).json()
    assert detail["status"] == "partially_completed" and detail["total_failed_urls"] == 1
    assert detail["attempts"][0]["status"] == "succeeded"
    assert detail["attempts"][0]["error"] == "http_404"


async def test_another_devices_attempt_is_not_found(make_vahan, make_job):
    await make_job(urls(1))
    a, b = await make_vahan("a", "203.0.113.1"), await make_vahan("b", "203.0.113.2")
    grant = (await a.next()).json()
    assert (await b.result(grant["attempt"]["id"])).status_code == 404


async def test_a_silent_vahan_loses_its_attempt_and_another_retries(
    state, admin, make_vahan, make_job
):
    job = await make_job(urls(1), rules=[("host", "quotes.example.com", 0, 1)])
    dead, alive = await make_vahan("dead", "203.0.113.1"), await make_vahan("alive", "203.0.113.2")
    first = (await dead.next()).json()
    # Four minutes of silence is not enough; five is.
    assert await reaper.run_once(state, utcnow() + timedelta(minutes=4)) == []
    lost = await reaper.run_once(state, utcnow() + timedelta(minutes=6))
    assert [str(a.id) for a in lost] == [first["attempt"]["id"]]
    retry = (await alive.next()).json()
    assert retry["attempt"]["number"] == 2
    assert retry["attempt"]["retry_of"] == first["attempt"]["id"]
    assert await attempts_recorded(state) == 2

    # The late result is refused, but the work is kept.
    late = await dead.result(first["attempt"]["id"], http_status=200, page=page("late"))
    assert late.status_code == 409
    assert late.json()["error"]["details"]["state"] == "lost"
    page_id = late.json()["error"]["details"]["page_id"]
    assert page_id
    stored = (await admin.get(f"/api/pages?job_id={job['id']}")).json()["pages"]
    assert [p["id"] for p in stored] == [page_id]
    again = await dead.result(first["attempt"]["id"], http_status=200, page=page("late"))
    assert again.json() == late.json()


async def test_a_vahan_that_stays_in_touch_keeps_its_attempt(state, make_vahan, make_job):
    await make_job(urls(1))
    vahan = await make_vahan()
    await vahan.next()
    later = utcnow() + timedelta(minutes=30)
    async with state.db.write() as session:
        (await session.scalar(select(Device))).last_seen_at = later - timedelta(seconds=20)
    assert await reaper.run_once(state, later) == []


async def test_an_endpoint_that_keeps_getting_lost_is_given_up(state, admin, make_vahan, make_job):
    job = await make_job(urls(1), rules=[("host", "quotes.example.com", 0, 1)])
    vahan = await make_vahan()
    for _ in range(4):  # the default allows three retries after losses
        assert (await vahan.next()).status_code == 200
        await reaper.run_once(state, utcnow() + timedelta(minutes=6))
        await rewind(state)
    assert (await vahan.next()).status_code == 204
    detail = (await admin.get(f"/api/jobs/{job['id']}")).json()
    assert detail["status"] == "partially_completed"
    assert detail["last_error"] == "lost_retry_limit"
    async with state.db.read() as session:
        actions = list(await session.scalars(select(Event.action)))
    assert actions.count("attempt_lost") == 4


async def test_an_expired_slot_frees_concurrency(state, make_vahan, make_job):
    await make_job(urls(2), rules=[("host", "quotes.example.com", 0, 1)])
    a, b = await make_vahan("a"), await make_vahan("b")
    first = (await a.next()).json()
    assert (await b.next()).status_code == 204
    async with state.db.write() as session:
        (await session.scalar(select(Attempt))).started_at -= timedelta(seconds=61)
    assert (await b.next()).status_code == 200
    # The first device comes back: its slot is gone, so it must wait for a new one.
    assert (await a.next()).status_code == 204
    assert first["attempt"]["id"]


async def test_job_controls(admin, make_vahan, make_job):
    rules = [("host", "quotes.example.com", 0, 5)]
    job = await make_job(urls(3), rules=rules, start=False)
    vahan = await make_vahan()
    assert job["status"] == "prepared"
    assert (await vahan.next()).status_code == 204
    base = f"/api/jobs/{job['id']}"
    assert (await admin.post(f"{base}/start", json={})).json()["status"] == "queued"
    assert (await admin.post(f"{base}/pause")).json()["status"] == "paused"
    assert (await vahan.next()).status_code == 204
    assert (await admin.post(f"{base}/resume")).json()["status"] == "queued"
    for _ in range(2):
        grant = (await vahan.next()).json()
        await vahan.result(grant["attempt"]["id"], status="failed", error="timeout")
    grant = (await vahan.next()).json()
    await vahan.result(grant["attempt"]["id"], http_status=200)
    done = (await admin.get(base)).json()
    assert done["status"] == "partially_completed" and done["total_failed_urls"] == 2
    failed = [t["id"] for t in done["targets"] if t["status"] == "failed"]
    split = await admin.post(f"{base}/split-failed", json={"target_ids": failed[:1]})
    assert split.json()["status"] == "prepared" and split.json()["counts"] == {"pending": 1}
    assert (await admin.post(f"{base}/ignore-failed", json={})).json()["status"] == "completed"
    added = await admin.post(f"{base}/targets", json={"urls": urls(5)})
    assert added.json() == {"added": 2}
    reopened = (await admin.get(base)).json()
    assert reopened["status"] == "running" and reopened["finished_at"] is None
    held = (await vahan.next()).json()
    aborted = await admin.post(f"{base}/abort")
    assert aborted.json()["status"] == "aborted"
    stopped = await vahan.result(held["attempt"]["id"], status="aborted")
    assert stopped.status_code == 200
    final = (await admin.get(base)).json()
    assert final["status"] == "aborted" and "pending" not in final["counts"]
    # It ended three times, and the source counted it once. The split job never ran.
    after = (await admin.get(f"/api/sources/{job['source_id']}")).json()
    assert after["total_runs"] == 1 and after["last_run_status"] == "aborted"


async def test_bad_endpoints_are_refused(admin):
    source = (await admin.post("/api/sources", json={"name": "s", "base_url": SITE})).json()
    for bad in (
        "ftp://example.com/x",
        "https://user:pw@example.com/",
        "not a url",
        "file:///etc/passwd",
        "https://",
    ):
        response = await admin.post("/api/jobs", json={"source_id": source["id"], "urls": [bad]})
        assert response.status_code == 400, bad


@pytest.mark.real_bundles
async def test_a_job_without_a_bundle_cannot_start(admin, make_job, make_vahan):
    job = await make_job(urls(1), start=False)
    refused = await admin.post(f"/api/jobs/{job['id']}/start", json={})
    assert refused.status_code == 409
    vahan = await make_vahan()
    vahan.ready = False
    unavailable = await vahan.next()
    assert unavailable.json()["error"]["code"] == "sandbox_unavailable"
    await vahan.heartbeat(sandbox="ok")
    assert (await vahan.next()).status_code == 204


async def test_risky_rules_warn_but_are_allowed(admin):
    source = (await admin.post("/api/sources", json={"name": "s", "base_url": SITE})).json()
    put = await admin.put(
        f"/api/sources/{source['id']}/rate-limits",
        json={
            "scope": "host",
            "name": "QUOTES.example.com.",
            "min_interval_ms": 200,
            "max_concurrency": 3,
        },
    )
    assert put.status_code == 200
    assert put.json()["rate_rules"][0]["name"] == "quotes.example.com"
    assert {w["kind"] for w in put.json()["warnings"]} == {"short_interval", "concurrency"}
    wrong = await admin.put(
        f"/api/sources/{source['id']}/rate-limits",
        json={
            "scope": "registrable_domain",
            "name": "quotes.example.com",
            "min_interval_ms": 2000,
            "max_concurrency": 1,
        },
    )
    assert wrong.status_code == 400


def test_registrable_domains():
    for host, expected in [
        ("quotes.toscrape.com", "toscrape.com"),
        ("a.b.example.co.uk", "example.co.uk"),
        ("user.github.io", "user.github.io"),
        ("localhost", "localhost"),
        ("127.0.0.1", "127.0.0.1"),
        ("co.uk", "co.uk"),
        ("www.city.kobe.jp", "city.kobe.jp"),
        ("a.b.something.ck", "b.something.ck"),
        ("host.unknownsuffix", "host.unknownsuffix"),
    ]:
        assert registrable_domain(host) == expected, host


async def test_future_wait_is_bounded_and_in_flight_drops_on_completion(
    state, admin, make_vahan, make_job
):
    await make_job(urls(4), rules=[("host", "quotes.example.com", 20_000, 5)])
    a = await make_vahan("a", "203.0.113.10")
    b = await make_vahan("b", "203.0.113.10")
    c = await make_vahan("c", "203.0.113.10")

    g1 = (await a.next()).json()
    assert g1["wait_ms"] <= 100
    g2 = (await b.next()).json()
    assert 19_000 <= g2["wait_ms"] <= 20_000
    assert g2["valid_for_ms"] <= 60_010
    # Third queued worker would exceed MAX_WAIT_MS (30s), so it gets 204 instead.
    g3 = await c.next()
    assert g3.status_code == 204 and int(g3.headers[RETRY]) <= 30_000

    # Verify started_at marks issue time while scheduled_start_at holds future wait target.
    from uuid import UUID

    async with state.db.read() as session:
        att_b = await session.get(Attempt, UUID(g2["attempt"]["id"]))
        assert att_b.scheduled_start_at is not None
        assert att_b.scheduled_start_at > att_b.started_at
        assert (att_b.scheduled_start_at - att_b.started_at) >= timedelta(seconds=19)

    # When `a` finishes, in_flight reflects only `b` (1) immediately without waiting for reaper.
    await a.result(g1["attempt"]["id"], http_status=200)
    async with state.db.read() as session:
        row = await session.scalar(select(RateLimitState).where(RateLimitState.scope == "host"))
    assert row.in_flight == 1

    # Without last_seen_at, silent `b` is reaped after lost_after from started_at (no +wait_ms).
    async with state.db.write() as session:
        dev_b = await session.get(Device, UUID(b.device_id))
        dev_b.last_seen_at = None
    lost = await reaper.run_once(state, utcnow() + timedelta(minutes=5, seconds=5))
    assert [str(x.id) for x in lost] == [g2["attempt"]["id"]]
    async with state.db.read() as session:
        row = await session.scalar(select(RateLimitState).where(RateLimitState.scope == "host"))
    assert row.in_flight == 0


@pytest.mark.real_bundles
async def test_needs_browser_jobs_skip_headless_workers(config, state, admin, make_vahan):
    import base64
    from uuid import UUID

    from bundle_helpers import Pilot, bundle

    from vahak import signing
    from vahak_protocol.sandbox import BundleLimits, BundleManifest

    key = Pilot()
    await signing.install(config, key.public)
    org_id = UUID((await admin.get("/api/me")).json()["org"]["id"])
    manifest = BundleManifest(
        entrypoint="main.py",
        python_version="3.12",
        limits=BundleLimits(memory_mb=256, cpus=1.0, pids=64, timeout_s=30, output_bytes=1_000_000),
        needs_browser=True,
    )
    data = bundle({"main.py": "def handle(ctx, e): pass\n"})
    uploaded = (
        await admin.post(
            "/api/bundles",
            content=data,
            headers={
                "X-Vahak-Signature": base64.b64encode(
                    key.sign(data, manifest, org=org_id).encode()
                ).decode(),
                "X-Vahak-Bundle-Name": "browser",
            },
        )
    ).json()
    src = (await admin.post("/api/sources", json={"name": "js", "base_url": SITE})).json()
    await admin.patch(f"/api/sources/{src['id']}", json={"bundle_id": uploaded["id"]})
    await admin.post("/api/jobs", json={"source_id": src["id"], "urls": urls(1)})

    headless = await make_vahan("headless", "203.0.113.11")
    assert (await headless.next()).status_code == 204

    browser = await make_vahan("browser", "203.0.113.12")
    await browser.client.post(
        "/v1/heartbeat",
        json={
            "at": utcnow().isoformat(),
            "cpu_percent": 1,
            "ram_percent": 1,
            "sandbox": {"status": "ok", "has_browser": True},
        },
    )
    browser._beaten = True
    granted = await browser.next()
    assert granted.status_code == 200
