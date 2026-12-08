"""Signed bundles on the server: who may add one, who may fetch one, what results record."""

import base64
import hashlib
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from bundle_helpers import Pilot, bundle, manifest
from sqlalchemy import select

from vahak import signing
from vahak.models import Device, Event, JobTarget

pytestmark = pytest.mark.real_bundles

SITE = "https://quotes.example.com"
SCRIPT = {"script.py": "def handle(ctx, endpoint): pass\n"}


@pytest.fixture
async def org_id(admin):
    return UUID((await admin.get("/api/me")).json()["org"]["id"])


@pytest.fixture
async def pilot_key(config, state):
    key = Pilot()
    await signing.install(config, key.public)
    return key


def header(envelope: str) -> dict:
    return {
        "X-Vahak-Signature": base64.b64encode(envelope.encode()).decode(),
        "X-Vahak-Bundle-Name": "quotes",
    }


async def upload(admin, data, envelope):
    return await admin.post("/api/bundles", content=data, headers=header(envelope))


@pytest.fixture
async def added(admin, pilot_key, org_id):
    data = bundle(SCRIPT)
    made = await upload(admin, data, pilot_key.sign(data, manifest(), org=org_id))
    assert made.status_code == 201, made.text
    return made.json(), data


async def test_a_signed_bundle_is_accepted_and_listed_with_its_fingerprint(
    admin, added, pilot_key, org_id
):
    view, data = added
    assert view["sha256"] == hashlib.sha256(data).hexdigest()
    assert view["signing_key_fingerprint"] == pilot_key.fingerprint
    assert view["manifest"]["entrypoint"] == "script.py" and view["expires_at"]
    listed = (await admin.get("/api/bundles")).json()["bundles"]
    assert [b["id"] for b in listed] == [view["id"]]
    again = await upload(admin, data, pilot_key.sign(data, manifest(), org=org_id))
    assert again.status_code == 201 and again.json()["id"] == view["id"]  # the same bundle


@pytest.mark.parametrize(
    "fault", ["other_key", "tampered", "other_org", "no_key", "expired", "junk"]
)
async def test_a_bundle_no_vahan_would_run_is_refused_here(admin, org_id, config, fault):
    pilot = Pilot()
    if fault != "no_key":
        await signing.install(config, pilot.public)
    data = bundle(SCRIPT)
    signer = Pilot() if fault == "other_key" else pilot
    expires = datetime.now(timezone.utc) - timedelta(days=1) if fault == "expired" else None
    envelope = signer.sign(
        data, manifest(), org=UUID(int=1) if fault == "other_org" else org_id, expires=expires
    )
    if fault == "tampered":
        data = bundle({"script.py": "import os\n"})
    if fault == "junk":
        envelope = "not json"
    refused = await upload(admin, data, envelope)
    assert refused.status_code == 400, refused.text
    assert (await admin.get("/api/bundles")).json() == {"bundles": []}


async def test_a_big_archive_passes_the_body_cap_and_a_huge_one_does_not(admin, pilot_key, org_id):
    import os

    big = bundle({"script.py": "pass\n", "data.bin": os.urandom(3_000_000)})
    ok = await upload(admin, big, pilot_key.sign(big, manifest(), org=org_id))
    assert ok.status_code == 201, ok.text
    huge = os.urandom(22_000_000)
    refused = await upload(admin, huge, "{}")
    assert refused.status_code == 413


async def test_a_source_with_a_bundle_starts_jobs_that_carry_it(admin, added, make_job, make_vahan):
    view, _ = added
    source = (await admin.post("/api/sources", json={"name": "s", "base_url": SITE})).json()
    linked = await admin.patch(f"/api/sources/{source['id']}", json={"bundle_id": view["id"]})
    assert linked.status_code == 200
    assert linked.json()["instruction"]["sha256"] == view["sha256"]
    job = (
        await admin.post("/api/jobs", json={"source_id": source["id"], "urls": [SITE + "/1"]})
    ).json()
    vahan = await make_vahan()
    grant = (await vahan.next()).json()
    assert grant["job"]["id"] == job["id"]
    assert grant["instruction"]["sha256"] == view["sha256"]
    assert grant["instruction"]["entrypoint"] == "script.py"


async def test_a_device_gets_only_the_bundle_of_the_job_it_is_running(admin, added, make_vahan):
    view, data = added
    sha = view["sha256"]
    source = (await admin.post("/api/sources", json={"name": "s", "base_url": SITE})).json()
    await admin.patch(f"/api/sources/{source['id']}", json={"bundle_id": view["id"]})
    await admin.post("/api/jobs", json={"source_id": source["id"], "urls": [SITE + "/1"]})
    working, idle = (
        await make_vahan("working", "203.0.113.10"),
        await make_vahan("idle", "203.0.113.11"),
    )
    # Before any attempt, nobody may fetch it.
    assert (await working.client.get(f"/v1/bundles/{sha}")).status_code == 404
    assert (await working.next()).status_code == 200
    got = await working.client.get(f"/v1/bundles/{sha}")
    assert got.status_code == 200 and got.content == data
    envelope = base64.b64decode(got.headers["X-Vahak-Signature"]).decode()
    assert pilot_fingerprint(envelope) == view["signing_key_fingerprint"]
    assert (await idle.client.get(f"/v1/bundles/{sha}")).status_code == 404
    assert (await working.client.get(f"/v1/bundles/{'0' * 64}")).status_code == 404


def pilot_fingerprint(envelope: str) -> str:
    import json

    return json.loads(envelope)["key_fingerprint"]


async def started(admin, added, make_vahan):
    view, _ = added
    source = (await admin.post("/api/sources", json={"name": "s", "base_url": SITE})).json()
    await admin.patch(f"/api/sources/{source['id']}", json={"bundle_id": view["id"]})
    await admin.post("/api/jobs", json={"source_id": source["id"], "urls": [SITE + "/1"]})
    vahan = await make_vahan()
    return vahan, (await vahan.next()).json()


async def actions(state):
    async with state.db.read() as session:
        return list(await session.scalars(select(Event.action).order_by(Event.at)))


async def test_a_second_navigation_is_recorded_for_the_pilot(admin, added, make_vahan, state):
    vahan, grant = await started(admin, added, make_vahan)
    sent = await vahan.result(
        grant["attempt"]["id"],
        status="failed",
        error="extra_navigation",
        navigations_seen=2,
        sandbox={"refused_connections": 1, "refused_hosts": ["evil.example"]},
    )
    assert sent.status_code == 200
    assert "ungranted_request" in await actions(state)
    trail = (await admin.get("/api/trail")).json()["events"]
    event = next(e for e in trail if e["action"] == "ungranted_request")
    assert event["detail"]["refused_hosts"] == ["evil.example"]


async def test_an_unsafe_sandbox_voids_the_attempt_and_frees_the_endpoint(
    admin, added, make_vahan, state
):
    vahan, grant = await started(admin, added, make_vahan)
    await vahan.result(grant["attempt"]["id"], status="blocked", error="sandbox_unsafe")
    async with state.db.read() as session:
        target = await session.scalar(select(JobTarget))
        device = await session.scalar(select(Device))
    assert target.status == "pending" and device.sandbox_status == "unsafe"
    assert "sandbox_unsafe" in await actions(state)
    # An unsafe device is given nothing more.
    assert (await vahan.next()).json()["error"]["code"] == "sandbox_unavailable"
    from vahak.models import Attempt

    async with state.db.read() as session:
        att = await session.scalar(select(Attempt))
        assert att is not None and att.status == "aborted" and att.error == "sandbox_unsafe"


async def test_a_rejected_bundle_is_recorded(admin, added, make_vahan, state):
    vahan, grant = await started(admin, added, make_vahan)
    await vahan.result(grant["attempt"]["id"], status="failed", error="bundle_rejected")
    assert "bundle_rejected" in await actions(state)


async def test_read_only_logins_cannot_add_bundles(admin, pilot_key, org_id, app):
    from server_helpers import client_for, sign_in

    from vahak import setup

    await setup.add_user(
        app.state.vahak.config, "viewer@example.test", "Viewer-pass-1234!", read_only=True
    )
    data = bundle(SCRIPT)
    async with client_for(app, "198.51.100.7") as viewer:
        await sign_in(viewer, email="viewer@example.test", password="Viewer-pass-1234!")
        refused = await upload(viewer, data, pilot_key.sign(data, manifest(), org=org_id))
        assert refused.status_code == 403
