"""Two organisations/workspaces on one server: neither can see or touch the other."""

import base64
import dataclasses
import json
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from server_helpers import PASSWORD, V1, FakeVahan, client_for, identity, sign_in

from vahak.api import admin as admin_api
from vahak.app import create_app
from vahak.auth.passwords import hash_password
from vahak.commercial.keys import sign_license
from vahak.commercial.models import LicenseClaims
from vahak.commercial.store import install_license
from vahak.models import Org, User

MARK = "orgasecret"


async def pair(app, boss, name, ip):
    code = (await boss.post("/api/pairing-codes", json={"device_name": name})).json()["code"]
    client = client_for(app, ip, headers=V1)
    done = (await client.post("/v1/pairing/complete", json={"code": code, **identity(name)})).json()
    client.headers["Authorization"] = f"Bearer {done['token']}"
    return FakeVahan(client, done["device_id"], done["token"])


@pytest.fixture
async def two_orgs(config):
    priv = Ed25519PrivateKey.generate()
    pub = base64.b64encode(
        priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ).decode("ascii")
    cfg = dataclasses.replace(config, license_public_key=pub)
    app = create_app(cfg)
    state = app.state.vahak
    async with state.db.write() as session:
        token = sign_license(
            priv,
            LicenseClaims(
                license_id=uuid4(),
                edition="pro",
                holder="IsoTest",
                email="iso@example.test",
                seats=1,
                lifetime=True,
                issued_at=datetime.now(timezone.utc),
            ),
        )
        await install_license(session, cfg, token)
        for letter in ("a", "b"):
            org = Org(name=letter)
            session.add(org)
            await session.flush()
            session.add(
                User(
                    org_id=org.id,
                    email=f"{letter}@example.test",
                    password_hash=hash_password(PASSWORD),
                )
            )
    async with client_for(app, "198.51.100.1") as a, client_for(app, "198.51.100.2") as b:
        await sign_in(a, email="a@example.test")
        await sign_in(b, email="b@example.test")
        yield app, a, b
    await state.db.dispose()


async def populate(app, boss):
    """One of everything, belonging to org A."""
    vahan = await pair(app, boss, f"{MARK}-device", "203.0.113.1")
    source = (
        await boss.post(
            "/api/sources", json={"name": MARK, "base_url": f"https://{MARK}.example.com"}
        )
    ).json()
    source = (
        await boss.put(
            f"/api/sources/{source['id']}/rate-limits",
            json={
                "scope": "host",
                "name": f"{MARK}.example.com",
                "min_interval_ms": 0,
                "max_concurrency": 1,
            },
        )
    ).json()
    job = (
        await boss.post(
            "/api/jobs",
            json={
                "source_id": source["id"],
                "urls": [f"https://{MARK}.example.com/1", f"https://{MARK}.example.com/2"],
            },
        )
    ).json()
    grant = (await vahan.next()).json()
    from uuid import UUID

    import httpx as _httpx
    from sqlalchemy import select

    from vahak.ids import new_id, utcnow
    from vahak.models import DeviceCommand, Export, Page

    code = (await boss.post("/api/pairing-codes", json={"device_name": f"{MARK}-spare"})).json()
    await boss.post(f"/api/devices/{vahan.device_id}/pause")
    state = app.state.vahak
    state.s3_transport = _httpx.MockTransport(lambda req: _httpx.Response(200))
    state.alert_transport = _httpx.MockTransport(lambda req: _httpx.Response(200))
    storage_target = (
        await boss.post(
            "/api/storage-targets",
            json={
                "name": f"{MARK}-s3",
                "endpoint_url": "https://s3.example.com",
                "region": "us-east-1",
                "bucket": "iso-bucket",
                "access_key_id": "AKIAISO1234567890",
                "secret_access_key": "iso-secret",
            },
        )
    ).json()
    async with state.db.read() as session:
        command = await session.scalar(select(DeviceCommand))
    async with client_for(app, "203.0.113.3", headers=V1) as owner:
        await owner.post("/v1/pairing/requests", json=identity("asks"))
    detail = (await boss.get(f"/api/jobs/{job['id']}")).json()
    async with state.db.write() as session:
        org_uuid = command.org_id
        exp_row = Export(
            id=new_id(),
            org_id=org_uuid,
            job_id=UUID(job["id"]),
            format="zip",
            status="ready",
            total_pages=0,
            created_at=utcnow(),
        )
        page_row = Page(
            id=new_id(),
            org_id=org_uuid,
            job_id=UUID(job["id"]),
            attempt_id=UUID(grant["attempt"]["id"]),
            device_id=UUID(vahan.device_id),
            client_uid="iso-page-uid",
            url=grant["endpoint"],
            fetched_at=utcnow(),
        )
        session.add(exp_row)
        session.add(page_row)
    schedule = (
        await boss.post(
            "/api/schedules",
            json={
                "source_id": source["id"],
                "name": f"{MARK}-sched",
                "kind": "interval",
                "interval_seconds": 3600,
                "urls": [f"https://{MARK}.example.com/1"],
            },
        )
    ).json()
    alert = (
        await boss.post(
            "/api/alerts",
            json={
                "name": f"{MARK}-alert",
                "kind": "webhook",
                "events": ["job_completed"],
                "endpoint_url": "https://hooks.example.com/iso",
            },
        )
    ).json()
    ids = {
        "code_id": code["id"],
        "device_id": vahan.device_id,
        "source_id": source["id"],
        "rule_id": source["rate_rules"][0]["id"],
        "job_id": job["id"],
        "target_id": detail["targets"][0]["id"],
        "request_id": code["device_id"],
        "export_id": str(exp_row.id),
        "page_id": str(page_row.id),
        "schedule_id": schedule["id"],
        "channel_id": alert["id"],
    }
    _ = storage_target
    return vahan, ids, grant, str(command.id)


VALID_BODIES = {
    "/api/pairing-codes": {"device_name": "x"},
    "/api/sources/{source_id}": {"name": "taken"},
    "/api/sources/{source_id}/rate-limits": {
        "scope": "host",
        "name": "x.example.com",
        "min_interval_ms": 1,
        "max_concurrency": 1,
    },
    "/api/jobs/{job_id}/targets": {"urls": ["https://x.example.com/"]},
    "/api/storage-targets/{target_id}": {"name": "taken"},
}


async def test_the_other_org_gets_404_on_every_route_with_an_id(two_orgs):
    app, a, b = two_orgs
    vahan, ids, *_ = await populate(app, a)
    tried = 0
    for route in admin_api.router.routes:
        if "{" not in route.path:
            continue
        path = route.path
        for name, value in ids.items():
            path = path.replace("{" + name + "}", value)
        assert "{" not in path, route.path
        for method in route.methods:
            response = await b.request(method, path, json=VALID_BODIES.get(route.path, {}))
            assert response.status_code == 404, (method, route.path, response.text)
            tried += 1
    assert tried > 15
    assert (await b.get(f"/api/schedules/{ids['schedule_id']}")).status_code == 404
    assert (await b.get(f"/api/schedules/{ids['schedule_id']}/runs")).status_code == 404
    assert (
        await b.patch(f"/api/schedules/{ids['schedule_id']}", json={"name": "hijack"})
    ).status_code == 404
    assert (await b.post(f"/api/schedules/{ids['schedule_id']}/run")).status_code == 404
    assert (await b.delete(f"/api/schedules/{ids['schedule_id']}")).status_code == 404
    assert (await b.get(f"/api/pages?job_id={ids['job_id']}")).status_code == 404
    made = await b.post(
        "/api/jobs", json={"source_id": ids["source_id"], "urls": ["https://x.example.com/"]}
    )
    assert made.status_code == 404
    await vahan.client.aclose()


async def test_the_other_orgs_lists_show_nothing(two_orgs):
    app, a, b = two_orgs
    vahan, ids, grant, _ = await populate(app, a)
    await vahan.result(grant["attempt"]["id"], status="failed", http_status=429, retry_after_s=60)
    listed = [
        "/api/pairing-codes",
        "/api/pairing-requests",
        "/api/devices",
        "/api/sources",
        "/api/jobs",
        "/api/rate-state",
        "/api/trail",
    ]
    for path in listed:
        text = (await b.get(path)).text
        assert MARK not in text, path
        for value in ids.values():
            assert value not in text, path
    unblock = await b.post(
        "/api/rate-state/unblock",
        json={"host": f"{MARK}.example.com", "egress_ip": "203.0.113.1"},
    )
    assert unblock.status_code == 404
    # Neither workspace sees another workspace's owner pairing requests.
    assert json.loads((await b.get("/api/pairing-requests")).text) == {"requests": []}
    assert json.loads((await a.get("/api/pairing-requests")).text) == {"requests": []}
    await vahan.client.aclose()


async def test_another_orgs_device_cannot_touch_attempts_commands_or_jobs(two_orgs):
    app, a, b = two_orgs
    vahan, ids, grant, command_id = await populate(app, a)
    outsider = await pair(app, b, "outsider", "203.0.113.200")
    assert (await outsider.result(grant["attempt"]["id"])).status_code == 404
    ack = await outsider.client.post(f"/v1/commands/{command_id}/ack", json={"status": "completed"})
    assert ack.status_code == 404
    assert (await outsider.next(job_id=ids["job_id"])).status_code == 404
    # With A's endpoint still pending, B's device is offered nothing.
    await vahan.result(grant["attempt"]["id"])
    assert (await outsider.next()).status_code == 204
    beat = await outsider.heartbeat(active_attempt_id=grant["attempt"]["id"])
    assert beat.status_code == 200
    await outsider.client.aclose()
    await vahan.client.aclose()


async def test_the_database_refuses_a_cross_org_reference(two_orgs):
    from sqlalchemy import select
    from sqlalchemy.exc import IntegrityError

    from vahak.models import Job, Source

    app, a, _ = two_orgs
    source = (
        await a.post("/api/sources", json={"name": "s", "base_url": "https://example.com"})
    ).json()
    state = app.state.vahak
    with pytest.raises(IntegrityError):
        async with state.db.write() as session:
            other = await session.scalar(select(Org).where(Org.name == "b"))
            mine = await session.scalar(select(Source))
            assert str(mine.id) == source["id"]
            session.add(Job(org_id=other.id, source_id=mine.id))
