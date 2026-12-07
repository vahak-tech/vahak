"""What the independent review of 30 November found on the server side."""

import asyncio
from datetime import timedelta

from server_helpers import ADMIN_EMAIL, ORIGIN, PASSWORD, V1, client_for, identity, sign_in
from sqlalchemy import select
from test_grants import SITE, counted, page, rewind, urls
from test_org_isolation import MARK, pair, populate, two_orgs  # noqa: F401  (fixture)

from vahak.ids import utcnow
from vahak.models import Attempt, Device, RateLimitState
from vahak.tasks import reaper

OTHER = "https://other.example.net"


async def test_a_vahan_cannot_escape_a_block_by_naming_a_proxy(make_vahan, make_job):
    await make_job(urls(3))
    vahan = await make_vahan()
    grant = (await vahan.next()).json()
    await vahan.result(grant["attempt"]["id"], status="failed", signal="blocked")
    for invented in ("a", "b", "c"):
        assert (await vahan.next(proxy_id=invented)).status_code == 204


async def test_parallel_password_guesses_cannot_pass_the_limit(app):
    async with client_for(app, "198.51.100.9", headers={"Origin": ORIGIN}) as client:
        body = {"email": ADMIN_EMAIL, "password": "Wrong-Guess-123"}
        answers = await asyncio.gather(
            *(client.post("/api/auth/login", json=body) for _ in range(40))
        )
    statuses = sorted(a.status_code for a in answers)
    assert statuses == [401] * 10 + [429] * 30


async def test_successful_sign_ins_do_not_use_up_the_address_limit(app):
    for _ in range(35):
        async with client_for(app, "198.51.100.9") as client:
            assert (await sign_in(client, password=PASSWORD)).status_code == 200


async def test_parallel_pairing_guesses_cannot_pass_the_limit(app):
    async with client_for(app, "203.0.113.66", headers=V1) as client:
        answers = await asyncio.gather(
            *(
                client.post("/v1/pairing/complete", json={"code": "Wrong234", **identity("x")})
                for _ in range(40)
            )
        )
    assert [a.status_code for a in answers].count(400) <= 10
    assert {a.status_code for a in answers} == {400, 429}


async def test_an_aborted_job_is_not_handed_back_for_its_request(
    state, admin, make_vahan, make_job
):
    job = await make_job(urls(2))
    vahan = await make_vahan()
    first = (await vahan.next()).json()
    assert (await admin.post(f"/api/jobs/{job['id']}/abort")).status_code == 200
    again = await vahan.next()  # the grant's answer was lost, say
    assert again.status_code == 204, again.text
    async with state.db.read() as session:
        attempt = await session.scalar(select(Attempt))
    assert str(attempt.id) == first["attempt"]["id"] and attempt.status == "aborted"
    detail = (await admin.get(f"/api/jobs/{job['id']}")).json()
    assert detail["status"] == "aborted"


async def test_a_refusal_after_a_redirect_backs_off_both_hosts(admin, make_vahan, make_job):
    await make_job(urls(2))
    vahan = await make_vahan()
    grant = (await vahan.next()).json()
    await vahan.result(
        grant["attempt"]["id"],
        status="failed",
        http_status=429,
        retry_after_s=60,
        page=page("p1", grant["endpoint"], final_url=f"{OTHER}/landing", http_status=429),
    )
    entries = (await admin.get("/api/rate-state")).json()["entries"]
    assert {e["host"] for e in entries} == {"quotes.example.com", "other.example.net"}


async def test_a_refusal_after_a_redirect_without_page_backs_off_both_hosts(
    admin, make_vahan, make_job
):
    await make_job(urls(2))
    vahan = await make_vahan()
    grant = (await vahan.next()).json()
    await vahan.result(
        grant["attempt"]["id"],
        status="failed",
        http_status=429,
        final_url=f"{OTHER}/landing",
        retry_after_s=60,
    )
    entries = (await admin.get("/api/rate-state")).json()["entries"]
    assert {e["host"] for e in entries} == {"quotes.example.com", "other.example.net"}


async def unreadable(vahan, grant, **extra):
    return await vahan.result(
        grant["attempt"]["id"], status="blocked", error="robots_unavailable", **extra
    )


async def test_an_unreadable_robots_file_pauses_the_host_and_keeps_the_endpoints(
    state, admin, make_vahan, make_job
):
    job = await make_job(urls(5))
    vahan = await make_vahan()
    grant = (await vahan.next()).json()
    assert (await unreadable(vahan, grant)).status_code == 200
    await rewind(state)
    assert (await vahan.next()).status_code == 204  # the whole host waits
    detail = (await admin.get(f"/api/jobs/{job['id']}")).json()
    assert [t["status"] for t in detail["targets"]] == ["pending"] * 5
    assert (await counted(state))[0] == 0  # nothing was requested, so nothing is billed
    async with state.db.read() as session:
        row = await session.scalar(select(RateLimitState).where(RateLimitState.scope == "host"))
    assert timedelta(seconds=290) < row.backoff_until - utcnow() <= timedelta(seconds=300)


async def test_an_endpoint_is_given_up_after_three_unreadable_robots_files(
    state, admin, make_vahan, make_job
):
    job = await make_job(urls(1))
    vahan = await make_vahan()
    seen = []
    for _ in range(3):
        grant = (await vahan.next()).json()
        await unreadable(vahan, grant, retry_after_s=900)
        detail = (await admin.get(f"/api/jobs/{job['id']}")).json()
        seen.append(detail["targets"][0]["status"])
        async with state.db.write() as session:
            for row in await session.scalars(select(RateLimitState)):
                row.backoff_until = None
        await rewind(state)
    assert seen == ["pending", "pending", "blocked"]


async def test_another_org_neither_sees_nor_lifts_a_block_on_a_shared_address(two_orgs):  # noqa: F811
    app, a, b = two_orgs
    vahan, _, grant, _ = await populate(app, a)
    await vahan.result(grant["attempt"]["id"], status="failed", signal="blocked")
    # Org B has a Vahan behind the same address, working on a different site.
    neighbour = await pair(app, b, "neighbour", "203.0.113.1")
    source = (await b.post("/api/sources", json={"name": "b", "base_url": SITE})).json()
    await b.post("/api/jobs", json={"source_id": source["id"], "urls": urls(1)})
    mine = (await neighbour.next()).json()
    assert mine["endpoint"] == urls(1)[0]
    assert (await b.get("/api/rate-state")).json() == {"entries": []}
    host = {"host": f"{MARK}.example.com", "egress_ip": "203.0.113.1"}
    assert (await b.post("/api/rate-state/unblock", json=host)).status_code == 404
    assert len((await a.get("/api/rate-state")).json()["entries"]) == 1
    assert (await a.post("/api/rate-state/unblock", json=host)).status_code == 204
    await neighbour.client.aclose()
    await vahan.client.aclose()


async def test_a_block_two_orgs_share_cannot_be_lifted_by_one(two_orgs):  # noqa: F811
    app, a, b = two_orgs
    ids = []
    for boss, name in ((a, "one"), (b, "two")):
        vahan = await pair(app, boss, name, "203.0.113.50")
        source = (await boss.post("/api/sources", json={"name": name, "base_url": SITE})).json()
        await boss.post("/api/jobs", json={"source_id": source["id"], "urls": urls(1)})
        ids.append(vahan)
    first = (await ids[0].next()).json()
    await ids[0].result(first["attempt"]["id"])
    await rewind(app.state.vahak)
    second = (await ids[1].next()).json()
    await ids[1].result(second["attempt"]["id"], status="failed", signal="blocked")
    host = {"host": "quotes.example.com", "egress_ip": "203.0.113.50"}
    refused = await a.post("/api/rate-state/unblock", json=host)
    assert refused.status_code == 409, refused.text
    for vahan in ids:
        await vahan.client.aclose()


async def test_revoked_request_codes_do_not_fill_the_queue_for_good(app, state, admin):
    for number in range(20):
        async with client_for(app, f"203.0.113.{100 + number}", headers=V1) as owner:
            asked = await owner.post("/v1/pairing/requests", json=identity(f"r{number}"))
        made = await admin.post(
            f"/api/pairing-requests/{asked.json()['pairing_request_id']}/approve"
        )
        await admin.post(f"/api/pairing-codes/{made.json()['id']}/revoke")
    await reaper.run_once(state, utcnow() + timedelta(minutes=1))
    async with client_for(app, "203.0.113.250", headers=V1) as owner:
        fresh = await owner.post("/v1/pairing/requests", json=identity("fresh"))
    assert fresh.status_code == 201, fresh.text
    async with state.db.read() as session:
        assert [d.name for d in await session.scalars(select(Device))] == ["fresh"]
