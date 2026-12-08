"""Tests for Storage Targets, Page Content Offload, Data Relay, Exports & Purges."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import zipfile
from datetime import timedelta
from uuid import UUID

import httpx
from server_helpers import ADMIN_EMAIL, ORIGIN, PASSWORD, V1, client_for, identity, sign_in
from sqlalchemy import func, select

from vahak import setup
from vahak.app import create_app
from vahak.config import Config
from vahak.ids import utcnow
from vahak.models import DeviceCommand, Org, PageBody, PageCopy, RelayRequest, User
from vahak.services import settings
from vahak.tasks import reaper


class MockS3:
    """In-memory S3 endpoint via httpx.MockTransport verifying SigV4 headers."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.transport = httpx.MockTransport(self._handle)

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        headers = {k.lower(): v for k, v in request.headers.items()}
        self.requests.append((request.method, request.url.path, headers))
        auth = headers.get("authorization", "")
        if not auth.startswith("AWS4-HMAC-SHA256 "):
            return httpx.Response(403, text="Missing SigV4 header")

        parts = [p for p in request.url.path.split("/") if p]
        if not parts:
            return httpx.Response(404)
        bucket = parts[0]
        key = "/".join(parts[1:])

        if request.method == "HEAD" and not key:
            return httpx.Response(200)
        if request.method == "PUT" and key:
            self.objects[(bucket, key)] = request.content
            return httpx.Response(200, headers={"ETag": '"mock"'})
        if request.method == "GET" and key:
            data = self.objects.get((bucket, key))
            if data is None:
                return httpx.Response(404, text="NoSuchKey")
            return httpx.Response(200, content=data)
        if request.method == "DELETE" and key:
            self.objects.pop((bucket, key), None)
            return httpx.Response(204)
        return httpx.Response(404)


def _page_payload(uid: str, body: bytes, *, url: str = "https://quotes.example.com/1") -> dict:
    digest = "sha256:" + hashlib.sha256(body).hexdigest()
    return {
        "uid": uid,
        "url": url,
        "final_url": url,
        "http_status": 200,
        "fetched_at": utcnow().isoformat(),
        "content_hash": digest,
        "size_bytes": len(body),
    }


async def _run_single_attempt(vahan, body: bytes, uid: str = "uid-1") -> tuple[str, dict]:
    grant = await vahan.next()
    assert grant.status_code == 200, grant.text
    g = grant.json()
    attempt_id = g["attempt"]["id"]
    url = g["endpoint"]
    res = await vahan.result(
        attempt_id,
        status="succeeded",
        http_status=200,
        final_url=url,
        bytes_in=len(body),
        bytes_out=100,
        navigations_seen=1,
        page=_page_payload(uid, body, url=url),
    )
    assert res.status_code == 200, res.text
    return attempt_id, res.json()


async def test_storage_target_crud_ssrf_and_archive(app, state, admin):
    s3 = MockS3()
    state.s3_transport = s3.transport

    # SSRF rejection for private/loopback URLs when ALLOW_PRIVATE_STORAGE is False.
    for bad_url in (
        "http://127.0.0.1:9000",
        "http://localhost:9000",
        "http://169.254.169.254",
        "http://10.0.0.5:9000",
    ):
        bad = await admin.post(
            "/api/storage-targets",
            json={
                "name": "Local",
                "endpoint_url": bad_url,
                "region": "us-east-1",
                "bucket": "bkt",
                "access_key_id": "AKIA1234567890ABCD",
                "secret_access_key": "super-secret-value",
            },
        )
        assert bad.status_code == 400, bad.text

    # Enabling ALLOW_PRIVATE_STORAGE permits private endpoint URLs.
    async with state.db.write() as session:
        await settings.put(session, settings.ALLOW_PRIVATE_STORAGE, True)

    priv = await admin.post(
        "/api/storage-targets",
        json={
            "name": "MinIO",
            "endpoint_url": "http://127.0.0.1:9000/",
            "region": "us-east-1",
            "bucket": "vahak-test",
            "prefix": "prod/",
            "access_key_id": "AKIA1234567890ABCD",
            "secret_access_key": "super-secret-value",
        },
    )
    assert priv.status_code == 201, priv.text
    target = priv.json()
    assert target["access_key_preview"] == "AKIA...ABCD"
    assert "secret_ciphertext" not in target
    assert "access_key_id" not in target
    assert "super-secret-value" not in priv.text

    tested = await admin.post(f"/api/storage-targets/{target['id']}/test")
    assert tested.status_code == 200, tested.text
    assert tested.json() == {"ok": True}
    assert s3.requests[-1][0] == "HEAD"

    # Attach to source -> cannot archive target while active source uses it.
    src = await admin.post(
        "/api/sources",
        json={
            "name": "Quotes",
            "base_url": "https://quotes.example.com",
            "storage_target_id": target["id"],
        },
    )
    assert src.status_code == 201, src.text
    assert src.json()["storage_mode"] == "reactive"  # defaults to reactive once S3 set

    conflict = await admin.post(f"/api/storage-targets/{target['id']}/archive")
    assert conflict.status_code == 409

    # Detach target then archive.
    detached = await admin.patch(
        f"/api/sources/{src.json()['id']}",
        json={"storage_target_id": None},
    )
    assert detached.status_code == 200
    assert detached.json()["storage_target_id"] is None
    assert detached.json()["storage_mode"] is None

    archived = await admin.post(f"/api/storage-targets/{target['id']}/archive")
    assert archived.status_code == 204
    listed = await admin.get("/api/storage-targets")
    assert listed.json()["targets"] == []


async def test_reactive_s3_offload_and_hash_verification(app, state, admin, make_vahan):
    s3 = MockS3()
    state.s3_transport = s3.transport

    t_res = await admin.post(
        "/api/storage-targets",
        json={
            "name": "R2",
            "endpoint_url": "https://s3.example.com",
            "region": "auto",
            "bucket": "scrapes",
            "prefix": "org1",
            "access_key_id": "KEYID12345678",
            "secret_access_key": "secret-key-val",
        },
    )
    assert t_res.status_code == 201
    target_id = t_res.json()["id"]

    src = await admin.post(
        "/api/sources",
        json={
            "name": "ReactiveSource",
            "base_url": "https://quotes.example.com/1",
            "storage_target_id": target_id,
        },
    )
    assert src.status_code == 201
    job = await admin.post(
        "/api/jobs",
        json={"source_id": src.json()["id"], "urls": ["https://quotes.example.com/1"]},
    )
    assert job.status_code == 201
    job_id = job.json()["id"]

    vahan = await make_vahan()
    raw = b"<html><body><h1>Hello Vahak</h1></body></html>"
    _, result = await _run_single_attempt(vahan, raw, uid="reactive-1")
    page_id = result["page_id"]
    assert page_id is not None
    assert result["want_content"] is True

    # Corrupted upload is rejected.
    bad_up = await vahan.client.post(f"/v1/pages/{page_id}/content", content=b"tampered")
    assert bad_up.status_code == 400

    # Valid upload forwards directly to S3 and stores nothing in PageBody.
    up = await vahan.client.post(f"/v1/pages/{page_id}/content", content=raw)
    assert up.status_code == 200, up.text
    assert up.json()["stored_locations"] == ["s3"]
    assert len(s3.objects) == 1

    async with state.db.read() as session:
        assert await session.scalar(select(func.count(PageBody.id))) == 0

    # Admin reads back content from S3 without needing the Vahan online.
    content = await admin.get(f"/api/pages/{page_id}/content")
    assert content.status_code == 200
    assert content.content == raw
    assert "text/html" in content.headers["content-type"]

    pages_res = await admin.get(f"/api/pages?job_id={job_id}")
    assert pages_res.status_code == 200
    p_view = pages_res.json()["pages"][0]
    assert sorted(p_view["locations"]) == ["device", "s3"]


async def test_store_on_server_enabled_on_sources(tmp_path):
    cfg = Config(data_dir=tmp_path / "srv", public_url=ORIGIN)
    setup.migrate(cfg)
    await setup.create_instance(cfg, ADMIN_EMAIL, PASSWORD)
    srv_app = create_app(cfg)
    try:
        async with client_for(srv_app, "198.51.100.1") as client:
            assert (await sign_in(client)).status_code == 200
            res = await client.post(
                "/api/sources",
                json={
                    "name": "ServerStorage",
                    "base_url": "https://quotes.example.com",
                    "store_on_server": True,
                },
            )
            assert res.status_code == 201
            assert res.json()["store_on_server"] is True
    finally:
        srv_app.state.vahak.hub.close_all()
        await srv_app.state.vahak.db.dispose()


async def test_self_hosted_server_storage_exports_and_purges(app, state, admin, make_vahan):
    src = await admin.post(
        "/api/sources",
        json={
            "name": "SelfHosted",
            "base_url": "https://quotes.example.com/a",
            "store_on_server": True,
        },
    )
    assert src.status_code == 201
    source_id = src.json()["id"]

    job = await admin.post(
        "/api/jobs",
        json={"source_id": source_id, "urls": ["https://quotes.example.com/a"]},
    )
    job_id = job.json()["id"]
    vahan = await make_vahan()
    raw = b'{"quote":"Keep moving"}'
    _, res = await _run_single_attempt(vahan, raw, uid="srv-1")
    page_id = res["page_id"]
    assert res["want_content"] is True

    # Before upload, export fails with 409 because no offloaded bytes exist.
    no_exp = await admin.post("/api/exports", json={"job_id": job_id, "format": "zip"})
    assert no_exp.status_code == 409

    # Before offload, non-forced local purge is blocked for safety.
    unsafe_purge = await admin.post("/api/purges", json={"scope": "job", "target_id": job_id})
    assert unsafe_purge.status_code == 409

    up = await vahan.client.post(f"/v1/pages/{page_id}/content", content=raw)
    assert up.status_code == 200
    assert up.json()["stored_locations"] == ["server"]

    # Export ZIP & JSONL to self-hosted exports_dir and download them.
    exp_zip = await admin.post("/api/exports", json={"job_id": job_id, "format": "zip"})
    assert exp_zip.status_code == 201, exp_zip.text
    assert exp_zip.json()["status"] == "ready"
    assert exp_zip.json()["total_pages"] == 1
    assert exp_zip.json()["stored_locally"] is True

    dl_zip = await admin.get(f"/api/exports/{exp_zip.json()['id']}/download")
    assert dl_zip.status_code == 200
    with zipfile.ZipFile(io.BytesIO(dl_zip.content)) as zf:
        assert "manifest.jsonl" in zf.namelist()
        assert f"pages/{page_id}.json" in zf.namelist()
        assert zf.read(f"pages/{page_id}.json") == raw

    exp_jsonl = await admin.post("/api/exports", json={"source_id": source_id, "format": "jsonl"})
    assert exp_jsonl.status_code == 201
    dl_jsonl = await admin.get(f"/api/exports/{exp_jsonl.json()['id']}/download")
    assert dl_jsonl.status_code == 200
    line = json.loads(dl_jsonl.text.strip())
    assert line["id"] == page_id
    assert json.loads(line["content"]) == {"quote": "Keep moving"}

    # Now safe purge succeeds because page is backed on server.
    purge = await admin.post("/api/purges", json={"scope": "job", "target_id": job_id})
    assert purge.status_code == 201, purge.text
    purge_id = purge.json()["id"]
    assert purge.json()["status"] == "pending"
    assert purge.json()["total_requested"] == 1

    # Verify purge_pages command queued for device, then ack it.
    async with state.db.read() as session:
        cmd = await session.scalar(select(DeviceCommand).where(DeviceCommand.type == "purge_pages"))
        assert cmd is not None
        assert cmd.payload["purge_request_id"] == purge_id
        assert cmd.payload["client_uids"] == ["srv-1"]

    ack = await vahan.client.post(
        f"/v1/purges/{purge_id}/ack",
        json={"deleted_uids": ["srv-1"], "missing_uids": []},
    )
    assert ack.status_code == 204

    purges_list = await admin.get("/api/purges")
    assert purges_list.json()["purges"][0]["status"] == "completed"
    assert purges_list.json()["purges"][0]["deleted_count"] == 1

    # Content is STILL served seamlessly from server PageBody!
    still_there = await admin.get(f"/api/pages/{page_id}/content")
    assert still_there.status_code == 200
    assert still_there.content == raw

    # Include offloaded purge deletes PageBody and offloaded PageCopy too.
    wipe = await admin.post(
        "/api/purges",
        json={"scope": "page", "target_id": page_id, "include_offloaded": True},
    )
    assert wipe.status_code == 201
    assert wipe.json()["status"] == "completed"
    gone = await admin.get(f"/api/pages/{page_id}/content")
    assert gone.status_code == 410


async def test_live_sse_data_relay_and_offline_handling(live_server):
    from vahak.auth import sessions

    application, base = live_server
    async with httpx.AsyncClient(base_url=base, timeout=10.0) as admin_client:
        res = await admin_client.post(
            "/api/auth/login",
            headers={"Origin": ORIGIN},
            json={"email": ADMIN_EMAIL, "password": PASSWORD},
        )
        assert res.status_code == 200
        cookie_val = res.cookies[sessions.COOKIE]
        admin_client.headers.update(
            {
                "Origin": ORIGIN,
                "Cookie": f"{sessions.COOKIE}={cookie_val}",
                "X-CSRF-Token": res.json()["csrf_token"],
            }
        )

        code_res = await admin_client.post("/api/pairing-codes", json={"device_name": "relay-dev"})
        assert code_res.status_code == 201
        code = code_res.json()["code"]

        async with httpx.AsyncClient(base_url=base, headers=V1, timeout=10.0) as dev_client:
            pair = await dev_client.post(
                "/v1/pairing/complete", json={"code": code, **identity("relay-dev")}
            )
            assert pair.status_code == 200
            dev_client.headers["Authorization"] = f"Bearer {pair.json()['token']}"

            hb = await dev_client.post(
                "/v1/heartbeat",
                json={
                    "at": utcnow().isoformat(),
                    "cpu_percent": 2,
                    "ram_percent": 30,
                    "sandbox": {"status": "ok"},
                },
            )
            assert hb.status_code == 200

            src = await admin_client.post(
                "/api/sources",
                json={"name": "RelayOnly", "base_url": "https://quotes.example.com/r1"},
            )
            job_res = await admin_client.post(
                "/api/jobs",
                json={"source_id": src.json()["id"], "urls": ["https://quotes.example.com/r1"]},
            )
            assert job_res.status_code == 201
            grant = await dev_client.post("/v1/attempts/next", json={})
            assert grant.status_code == 200
            g = grant.json()
            attempt_id = g["attempt"]["id"]
            raw = b"<html><body>Relayed Live!</body></html>"
            att = await dev_client.post(
                f"/v1/attempts/{attempt_id}/result",
                json={
                    "status": "succeeded",
                    "http_status": 200,
                    "final_url": g["endpoint"],
                    "bytes_in": len(raw),
                    "bytes_out": 50,
                    "navigations_seen": 1,
                    "page": _page_payload("relay-uid-1", raw, url=g["endpoint"]),
                },
            )
            assert att.status_code == 200
            assert att.json()["want_content"] is False
            page_id = att.json()["page_id"]

            # Offline device (before SSE opens) returns 503.
            offline = await admin_client.get(f"/api/pages/{page_id}/content")
            assert offline.status_code == 503

            # Open device SSE stream and trigger on-demand Data Relay.
            sse_ready = asyncio.Event()

            async def _device_sse_worker():
                async with dev_client.stream("GET", "/v1/events", timeout=None) as stream:
                    event_name = None
                    async for line in stream.aiter_lines():
                        if line.startswith("event:"):
                            event_name = line.split(":", 1)[1].strip()
                            if event_name == "hello":
                                sse_ready.set()
                        elif line.startswith("data:") and event_name == "command":
                            cmd = json.loads(line.split(":", 1)[1].strip())
                            if cmd["type"] == "fetch_page":
                                req_id = cmd["payload"]["request_id"]
                                up = await dev_client.post(f"/v1/relay/{req_id}", content=raw)
                                assert up.status_code == 200, up.text
                                return

            listener = asyncio.create_task(_device_sse_worker())
            await asyncio.wait_for(sse_ready.wait(), 3.0)

            fetched = await admin_client.get(f"/api/pages/{page_id}/content?timeout_s=5")
            assert fetched.status_code == 200, fetched.text
            assert fetched.content == raw
            await asyncio.wait_for(listener, 3.0)

            # Confirm server stored NOTHING on disk or DB.
            async with application.state.vahak.db.read() as session:
                assert await session.scalar(select(func.count(PageBody.id))) == 0
                req = await session.scalar(select(RelayRequest))
                assert req is not None and req.status == "completed"


async def test_periodic_and_one_time_push_and_local_purge_notice(
    app, state, admin, make_vahan, make_job
):
    s3 = MockS3()
    state.s3_transport = s3.transport

    tgt = (
        await admin.post(
            "/api/storage-targets",
            json={
                "name": "S3Push",
                "endpoint_url": "https://s3.example.com",
                "region": "us-east-1",
                "bucket": "pushbkt",
                "access_key_id": "AKIA1234567890ABCD",
                "secret_access_key": "sec",
            },
        )
    ).json()

    src = (
        await admin.post(
            "/api/sources",
            json={
                "name": "Periodic",
                "base_url": "https://quotes.example.com/p1",
                "storage_target_id": tgt["id"],
                "storage_mode": "one_time",
            },
        )
    ).json()
    job = (
        await admin.post(
            "/api/jobs",
            json={"source_id": src["id"], "urls": ["https://quotes.example.com/p1"]},
        )
    ).json()

    vahan = await make_vahan()
    raw = b"<html>periodic</html>"
    _, r = await _run_single_attempt(vahan, raw, uid="push-uid-1")
    assert r["want_content"] is False
    page_id = r["page_id"]

    # Manual one-time push queues push_pages command.
    pushed = await admin.post(f"/api/jobs/{job['id']}/push-pages", json={"delete_after": True})
    assert pushed.status_code == 200
    assert pushed.json() == {"commands_queued": 1}

    # Switch to periodic and verify reaper queues push when none created in interval.
    await admin.patch(
        f"/api/sources/{src['id']}",
        json={"storage_mode": "periodic", "storage_interval": 60},
    )
    async with state.db.write() as session:
        # Backdate existing push RelayRequest so reaper thinks interval elapsed.
        old = await session.scalar(select(RelayRequest))
        old.created_at = utcnow() - timedelta(minutes=5)
    await reaper.run_once(state)

    async with state.db.read() as session:
        push_cmds = list(
            await session.scalars(select(DeviceCommand).where(DeviceCommand.type == "push_pages"))
        )
        assert len(push_cmds) == 2

    # Local purge notice from Vahan marks PageCopy.location='device' deleted_at.
    notice = await vahan.client.post("/v1/pages/purged", json={"client_uids": ["push-uid-1"]})
    assert notice.status_code == 204
    async with state.db.read() as session:
        c = await session.scalar(
            select(PageCopy).where(PageCopy.page_id == UUID(page_id), PageCopy.location == "device")
        )
        assert c.deleted_at is not None


async def test_storage_and_exports_are_tenant_isolated(app, state, admin, make_vahan, make_job):
    state.s3_transport = MockS3().transport
    res_tgt = await admin.post(
        "/api/storage-targets",
        json={
            "name": "OrgA",
            "endpoint_url": "https://s3.example.com",
            "region": "us-east-1",
            "bucket": "orga",
            "access_key_id": "AKIA1234567890ABCD",
            "secret_access_key": "sec",
        },
    )
    assert res_tgt.status_code == 201, res_tgt.text
    tgt = res_tgt.json()

    # Create a second org & admin session.
    from vahak.auth.passwords import hash_password

    async with state.db.write() as session:
        org_b = Org(name="OrgB")
        session.add(org_b)
        await session.flush()
        user_b = User(
            org_id=org_b.id, email="b@example.test", password_hash=hash_password(PASSWORD)
        )
        session.add(user_b)

    async with client_for(app, "198.51.100.2") as admin_b:
        assert (
            await sign_in(admin_b, email="b@example.test", password=PASSWORD)
        ).status_code == 200
        assert (await admin_b.get("/api/storage-targets")).json()["targets"] == []
        assert (await admin_b.post(f"/api/storage-targets/{tgt['id']}/test")).status_code == 404
        assert (
            await admin_b.patch(f"/api/storage-targets/{tgt['id']}", json={"name": "Steal"})
        ).status_code == 404
        assert (await admin_b.post(f"/api/storage-targets/{tgt['id']}/archive")).status_code == 404
        assert (await admin_b.get("/api/exports")).json()["exports"] == []
        assert (await admin_b.get("/api/purges")).json()["purges"] == []
