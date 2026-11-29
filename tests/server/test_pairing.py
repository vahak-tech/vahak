import base64
import logging
from datetime import timedelta

from server_helpers import V1, client_for, identity
from sqlalchemy import func, select

from vahak.ids import utcnow
from vahak.models import Device, DeviceToken, Event, PairingCode
from vahak.services import settings
from vahak.tasks import reaper
from vahak_protocol.pairing import PAIRING_CODE_ALPHABET

OWNER_IP = "203.0.113.50"


async def complete(client, code, name="laptop"):
    return await client.post("/v1/pairing/complete", json={"code": code, **identity(name)})


async def test_admin_code_pairs_once_and_only_hashes_are_stored(app, state, admin):
    made = (await admin.post("/api/pairing-codes", json={"device_name": "laptop"})).json()
    code = made["code"]
    assert len(code) == 8 and set(code) <= set(PAIRING_CODE_ALPHABET)
    assert made["expires_at"] is None
    listed = await admin.get("/api/pairing-codes")
    assert code not in listed.text and "code_hash" not in listed.text
    async with client_for(app, OWNER_IP, headers=V1) as client:
        done = await complete(client, code)
        assert done.status_code == 200, done.text
        body = done.json()
        assert body["token"].startswith("vhn_") and body["pilot_key"] is None
        assert body["server"]["heartbeat_interval_s"] == 15
        # A repeat must never mint a second token.
        again = await complete(client, code)
        assert again.json()["error"]["code"] == "pairing_code_invalid"
    async with state.db.read() as session:
        assert await session.scalar(select(func.count()).select_from(DeviceToken)) == 1
        stored = str((await session.scalar(select(PairingCode))).code_hash)
        token_hash = (await session.scalar(select(DeviceToken))).token_hash
    assert code not in stored and body["token"] not in token_hash
    device = (await admin.get(f"/api/devices/{body['device_id']}")).json()
    assert device["status"] == "paired" and device["egress_ip"] == OWNER_IP


async def test_the_response_pins_the_pilot_key_when_one_is_set(app, state, admin):
    key = base64.b64encode(bytes(range(32))).decode()
    async with state.db.write() as session:
        await settings.put(session, settings.PILOT_PUBLIC_KEY, key)
    code = (await admin.post("/api/pairing-codes", json={"device_name": "a"})).json()["code"]
    async with client_for(app, OWNER_IP, headers=V1) as client:
        body = (await complete(client, code)).json()
    assert body["pilot_key"]["public_key"] == key
    assert body["pilot_key"]["fingerprint"].startswith("SHA256:")


async def test_an_unapproved_request_gets_no_code(app, state, admin):
    async with client_for(app, OWNER_IP, headers=V1) as client:
        asked = await client.post(
            "/v1/pairing/requests",
            json={**identity("pi"), "owner": {"name": "Asha", "contact": "asha@example.test"}},
        )
        assert asked.status_code == 201
        assert set(asked.json()) == {"pairing_request_id", "status"}
        async with state.db.read() as session:
            assert await session.scalar(select(func.count()).select_from(PairingCode)) == 0
        waiting = (await admin.get("/api/pairing-requests")).json()["requests"]
        assert [(w["device_name"], w["ip"]) for w in waiting] == [("pi", OWNER_IP)]
        approved = await admin.post(f"/api/pairing-requests/{waiting[0]['id']}/approve")
        assert approved.status_code == 201
        assert approved.json()["send_to"] == "asha@example.test"
        expires = approved.json()["expires_at"]
        assert expires is not None
        # Approving twice does not make a second code.
        twice = await admin.post(f"/api/pairing-requests/{waiting[0]['id']}/approve")
        assert twice.status_code == 409
        done = await complete(client, approved.json()["code"], "pi")
        assert done.status_code == 200
        assert done.json()["device_id"] == asked.json()["pairing_request_id"]


async def test_expired_revoked_and_rotated_codes_fail_the_same_way(app, state, admin):
    async def make(name):
        return (await admin.post("/api/pairing-codes", json={"device_name": name})).json()

    expired, revoked, rotated = await make("a"), await make("b"), await make("c")
    async with state.db.write() as session:
        row = (await session.scalars(select(PairingCode).order_by(PairingCode.created_at))).first()
        row.expires_at = utcnow() - timedelta(seconds=1)
    await admin.post(f"/api/pairing-codes/{revoked['id']}/revoke")
    fresh = (await admin.post(f"/api/pairing-codes/{rotated['id']}/rotate")).json()
    async with client_for(app, OWNER_IP, headers=V1) as client:
        answers = [
            await complete(client, c)
            for c in (expired["code"], revoked["code"], rotated["code"], "Wrong234")
        ]
        assert len({a.text for a in answers}) == 1
        assert answers[0].json()["error"]["code"] == "pairing_code_invalid"
        assert (await complete(client, fresh["code"], "c")).status_code == 200


async def test_wrong_codes_are_limited_on_both_endpoints(app, admin):
    code = (await admin.post("/api/pairing-codes", json={"device_name": "a"})).json()["code"]
    async with client_for(app, OWNER_IP, headers=V1) as client:
        statuses = [(await complete(client, "Wrong234")).status_code for _ in range(10)]
        assert statuses == [400] * 10
        blocked = await complete(client, code)
        assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0
        assert (await client.post("/v1/pairing/requests", json=identity("x"))).status_code == 429
    # Another address is not affected.
    async with client_for(app, "203.0.113.99", headers=V1) as other:
        assert (await complete(other, code, "a")).status_code == 200


async def test_pairing_requests_are_limited_per_address(app):
    async with client_for(app, OWNER_IP, headers=V1) as client:
        statuses = [
            (await client.post("/v1/pairing/requests", json=identity(f"d{i}"))).status_code
            for i in range(6)
        ]
    assert statuses == [201] * 5 + [429]


async def test_stale_requests_are_pruned(app, state, admin):
    async with client_for(app, OWNER_IP, headers=V1) as client:
        for name in ("never-approved", "approved-then-lapsed"):
            await client.post("/v1/pairing/requests", json=identity(name))
    await admin.post("/api/pairing-codes", json={"device_name": "admins-own"})
    waiting = (await admin.get("/api/pairing-requests")).json()["requests"]
    lapsed = next(w for w in waiting if w["device_name"] == "approved-then-lapsed")
    await admin.post(f"/api/pairing-requests/{lapsed['id']}/approve")
    await reaper.run_once(state, utcnow() + timedelta(hours=25))
    async with state.db.read() as session:
        left = list(await session.scalars(select(Device.name)))
    # The admin's own code does not expire, so its device stays.
    assert left == ["admins-own"]


async def test_rotated_token_overlaps_for_five_minutes(app, state, make_vahan):
    vahan = await make_vahan()
    old = vahan.token
    new = (await vahan.client.post("/v1/token/rotate")).json()["token"]
    assert new != old
    assert (await vahan.heartbeat()).status_code == 200  # the old one still works
    async with state.db.read() as session:
        tokens = list(await session.scalars(select(DeviceToken).order_by(DeviceToken.created_at)))
    assert tokens[1].expires_at is None
    assert timedelta(minutes=4) < tokens[0].expires_at - utcnow() <= timedelta(minutes=5)
    async with state.db.write() as session:
        (await session.get(DeviceToken, tokens[0].id)).expires_at = utcnow()
    assert (await vahan.heartbeat()).status_code == 401
    vahan.client.headers["Authorization"] = f"Bearer {new}"
    assert (await vahan.heartbeat()).status_code == 200


async def test_a_revoked_device_is_refused_everywhere(app, admin, make_vahan):
    vahan = await make_vahan()
    assert (await admin.post(f"/api/devices/{vahan.device_id}/revoke")).status_code == 204
    zero = "00000000-0000-0000-0000-000000000000"
    from vahak.api.device import router

    checked = 0
    for route in router.routes:
        if route.path.startswith("/v1/pairing/"):
            continue
        path = route.path.replace("{attempt_id}", zero).replace("{command_id}", zero)
        body = {
            "at": "2026-11-28T10:00:00Z",
            "cpu_percent": 1,
            "ram_percent": 1,
            "status": "succeeded",
        }
        for method in route.methods:
            response = await vahan.client.request(method, path, json=body)
            assert response.status_code == 403, (path, response.text)
            assert response.json()["error"]["code"] == "device_revoked"
            checked += 1
    assert checked >= 5


async def test_unknown_tokens_and_old_protocols_are_refused(app, make_vahan):
    vahan = await make_vahan()
    async with client_for(app, "203.0.113.77", headers=V1) as client:
        client.headers["Authorization"] = "Bearer vhn_nope"
        statuses = [
            (await client.post("/v1/attempts/next", json={})).status_code for _ in range(31)
        ]
    assert statuses == [401] * 30 + [429]
    for version in (None, "1.0", "3.0", "banana"):
        headers = dict(vahan.client.headers)
        headers.pop("x-vahak-protocol")
        if version:
            headers["x-vahak-protocol"] = version
        async with client_for(app) as bare:
            response = await bare.post("/v1/attempts/next", json={}, headers=headers)
        assert response.status_code == 426, version
        assert response.json()["error"]["details"] == {"min": "2.0", "max": "2.0"}


async def test_codes_and_tokens_never_reach_the_logs_or_the_trail(app, state, admin, caplog):
    caplog.set_level(logging.DEBUG)
    code = (await admin.post("/api/pairing-codes", json={"device_name": "a"})).json()["code"]
    async with client_for(app, OWNER_IP, headers=V1) as client:
        token = (await complete(client, code, "a")).json()["token"]
        client.headers["Authorization"] = f"Bearer {token}"
        new = (await client.post("/v1/token/rotate")).json()["token"]
    async with state.db.read() as session:
        events = list(await session.scalars(select(Event)))
    assert {"device_paired", "token_rotated"} <= {e.action for e in events}
    everything = caplog.text + str([e.detail for e in events])
    for secret in (code, token, new):
        assert secret not in everything
