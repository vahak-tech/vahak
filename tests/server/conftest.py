"""A real database in a temp directory, and helpers that act as admin and Vahan."""

import asyncio
import socket

import httpx
import pytest
import uvicorn
from server_helpers import (
    ADMIN_EMAIL,
    ORIGIN,
    PASSWORD,
    V1,
    FakeVahan,
    client_for,
    identity,
    sign_in,
)

from vahak import setup
from vahak.app import create_app
from vahak.config import Config

STUB_SHA = "0" * 64
STUB_MANIFEST = {
    "entrypoint": "main.py",
    "python_version": "3.12",
    "packages": [],
    "allowed_hosts": [],
    "limits": {"memory_mb": 256, "cpus": 1.0, "pids": 64, "timeout_s": 30, "output_bytes": 1000000},
    "needs_browser": False,
}


@pytest.fixture(autouse=True)
def stub_bundle(request, monkeypatch):
    """Grant and rate tests care about scheduling, not scripts. A job made from a source that
    has no bundle gets a stand-in one, unless the test is about bundles (mark: real_bundles)."""
    if request.node.get_closest_marker("real_bundles"):
        return
    from sqlalchemy import select

    from vahak.models import Bundle, Source
    from vahak.services import jobs

    real = jobs.create

    async def create(session, org_id, user_id, source_id, urls, **kwargs):
        source = await session.get(Source, source_id)
        if source is not None and source.instruction is None:
            bundle = await session.scalar(
                select(Bundle).where(Bundle.org_id == org_id, Bundle.sha256 == STUB_SHA)
            )
            if bundle is None:
                bundle = Bundle(
                    org_id=org_id, name="stub", version=1, sha256=STUB_SHA, size_bytes=1,
                    manifest=STUB_MANIFEST, signature="{}", signing_key_fingerprint="stub",
                )  # fmt: skip
                session.add(bundle)
                await session.flush()
            source.instruction = {
                "bundle_id": str(bundle.id), "sha256": STUB_SHA, "version": 1,
                "entrypoint": "main.py", "params": {},
            }  # fmt: skip
            source.instruction_version = 1
        return await real(session, org_id, user_id, source_id, urls, **kwargs)

    monkeypatch.setattr(jobs, "create", create)


@pytest.fixture
def config(tmp_path, monkeypatch) -> Config:
    monkeypatch.delenv("VAHAK_SECRET_KEY", raising=False)
    config = Config(data_dir=tmp_path / "data", public_url=ORIGIN)
    setup.migrate(config)
    asyncio.run(setup.create_instance(config, ADMIN_EMAIL, PASSWORD))
    return config


@pytest.fixture
async def app(config):
    application = create_app(config)
    yield application
    application.state.vahak.hub.close_all()
    await application.state.vahak.db.dispose()


@pytest.fixture
def state(app):
    return app.state.vahak


@pytest.fixture
async def admin(app):
    async with client_for(app, "198.51.100.1") as client:
        assert (await sign_in(client)).status_code == 200
        yield client


@pytest.fixture
async def make_vahan(app, admin):
    """Pair a fake Vahan from the given address, the way a real one does."""
    clients: list[httpx.AsyncClient] = []

    async def make(name: str = "laptop", ip: str = "203.0.113.10") -> FakeVahan:
        made = await admin.post("/api/pairing-codes", json={"device_name": name})
        assert made.status_code == 201, made.text
        client = client_for(app, ip, headers=V1)
        clients.append(client)
        done = await client.post(
            "/v1/pairing/complete", json={"code": made.json()["code"], **identity(name)}
        )
        assert done.status_code == 200, done.text
        token = done.json()["token"]
        client.headers["Authorization"] = f"Bearer {token}"
        return FakeVahan(client, done.json()["device_id"], token)

    yield make
    for client in clients:
        await client.aclose()


@pytest.fixture
def make_job(admin):
    async def make(
        urls, *, name="Quotes", rules=(), start=True, auto_follow_up=False, job_name=None
    ) -> dict:
        source = await admin.post("/api/sources", json={"name": name, "base_url": urls[0]})
        assert source.status_code == 201, source.text
        for scope, host, interval, concurrency in rules:
            put = await admin.put(
                f"/api/sources/{source.json()['id']}/rate-limits",
                json={
                    "scope": scope,
                    "name": host,
                    "min_interval_ms": interval,
                    "max_concurrency": concurrency,
                },
            )
            assert put.status_code == 200, put.text
        body = {"source_id": source.json()["id"], "urls": urls, "start": start}
        if auto_follow_up:
            body["auto_follow_up"] = True
        if job_name is not None:
            body["name"] = job_name
        job = await admin.post("/api/jobs", json=body)
        assert job.status_code == 201, job.text
        return job.json()

    return make


@pytest.fixture
async def live_server(config):
    """A real server on a random port. SSE needs one: the in-process transport buffers."""
    application = create_app(config)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            application,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            proxy_headers=False,
            timeout_graceful_shutdown=1,
        )
    )
    task = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            break
        if task.done():
            task.result()
        await asyncio.sleep(0.02)
    assert server.started
    yield application, f"http://127.0.0.1:{port}"
    application.state.vahak.hub.close_all()
    server.should_exit = True
    await task
