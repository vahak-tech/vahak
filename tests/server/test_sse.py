"""The event stream, against a real server."""

import asyncio
import json
from datetime import timedelta

import httpx
import pytest
from httpx_sse import aconnect_sse
from server_helpers import ADMIN_EMAIL, ORIGIN, PASSWORD, V1, identity
from sqlalchemy import select

from vahak.auth import sessions
from vahak.ids import utcnow
from vahak.models import DeviceCommand
from vahak.tasks import reaper


class Pilot:
    """Signs in over plain http, so it carries the Secure cookie by hand."""

    def __init__(self, base):
        self.client = httpx.AsyncClient(base_url=base, headers={"Origin": ORIGIN})

    async def __aenter__(self):
        response = await self.client.post(
            "/api/auth/login", json={"email": ADMIN_EMAIL, "password": PASSWORD}
        )
        token = response.cookies[sessions.COOKIE]
        self.client.headers.update(
            {
                "Cookie": f"{sessions.COOKIE}={token}",
                "X-CSRF-Token": response.json()["csrf_token"],
            }
        )
        return self.client

    async def __aexit__(self, *_):
        await self.client.aclose()


async def pair(pilot, base, name="laptop"):
    code = (await pilot.post("/api/pairing-codes", json={"device_name": name})).json()[
        "code"
    ]
    client = httpx.AsyncClient(base_url=base, headers=V1, timeout=10)
    done = (
        await client.post("/v1/pairing/complete", json={"code": code, **identity(name)})
    ).json()
    client.headers["Authorization"] = f"Bearer {done['token']}"
    return client, done["device_id"]


async def next_event(events, name=None, timeout=5):
    async def read():
        async for event in events:
            if name is None or event.event == name:
                return event.event, json.loads(event.data)
        return None

    return await asyncio.wait_for(read(), timeout)


async def test_the_stream_starts_with_hello_and_shows_the_device_online(live_server):
    app, base = live_server
    async with Pilot(base) as pilot:
        vahan, device_id = await pair(pilot, base)
        async with aconnect_sse(vahan, "GET", "/v1/events") as source:
            events = source.aiter_sse()
            name, hello = await next_event(events)
            assert name == "hello"
            assert (
                hello["heartbeat_interval_s"] == 15 and hello["ping_interval_s"] == 20
            )
            device = (await pilot.get(f"/api/devices/{device_id}")).json()
            assert device["online"] and device["stream_open"]


async def test_commands_arrive_are_resent_until_acked_and_expire(live_server):
    app, base = live_server
    state = app.state.vahak
    async with Pilot(base) as pilot:
        vahan, device_id = await pair(pilot, base)
        # Sent while the device is away: delivered when it connects.
        await pilot.post(f"/api/devices/{device_id}/pause")
        async with aconnect_sse(vahan, "GET", "/v1/events") as source:
            _, first = await next_event(source.aiter_sse(), "command")
            assert first["type"] == "pause"
        async with aconnect_sse(vahan, "GET", "/v1/events") as source:
            events = source.aiter_sse()
            _, again = await next_event(events, "command")
            assert again["id"] == first["id"]  # not acked, so resent
            ack = f"/v1/commands/{first['id']}/ack"
            assert (
                await vahan.post(ack, json={"status": "received"})
            ).status_code == 204
            assert (
                await vahan.post(ack, json={"status": "completed"})
            ).status_code == 204
            assert (await vahan.post(ack, json={"status": "failed"})).status_code == 204
            await pilot.post(f"/api/devices/{device_id}/resume")
            _, live = await next_event(events, "command")
            assert live["type"] == "resume"
        async with state.db.read() as session:
            row = await session.scalar(
                select(DeviceCommand).where(DeviceCommand.type == "pause")
            )
        assert row.status == "acked"  # the first final status won
        await reaper.run_once(state, utcnow() + timedelta(minutes=11))
        async with state.db.read() as session:
            statuses = {
                r.type: r.status for r in await session.scalars(select(DeviceCommand))
            }
        assert statuses == {"pause": "acked", "resume": "expired"}
        device = (await pilot.get(f"/api/devices/{device_id}")).json()
        assert device["paused"] is False


async def test_paused_device_survives_command_expiry_and_syncs_on_heartbeat(
    live_server,
):
    app, base = live_server
    state = app.state.vahak
    async with Pilot(base) as pilot:
        vahan, device_id = await pair(pilot, base)
        await pilot.post(f"/api/devices/{device_id}/pause")
        # Expire the pause command before the offline device connects.
        await reaper.run_once(state, utcnow() + timedelta(minutes=11))
        device = (await pilot.get(f"/api/devices/{device_id}")).json()
        assert device["paused"] is True
        hb = await vahan.post(
            "/v1/heartbeat",
            json={
                "at": "2026-11-28T10:00:00+00:00",
                "cpu_percent": 1,
                "ram_percent": 1,
                "paused": False,
                "sandbox": {"status": "ok"},
            },
        )
        assert hb.status_code == 200
        assert hb.json()["paused"] is True
        # Also verify the server refuses grants while paused.
        assert (await vahan.post("/v1/attempts/next", json={})).status_code == 204

        await pilot.post(f"/api/devices/{device_id}/resume")
        await reaper.run_once(state, utcnow() + timedelta(minutes=22))
        device = (await pilot.get(f"/api/devices/{device_id}")).json()
        assert device["paused"] is False
        hb2 = await vahan.post(
            "/v1/heartbeat",
            json={
                "at": "2026-11-28T10:00:00+00:00",
                "cpu_percent": 1,
                "ram_percent": 1,
                "paused": True,
                "sandbox": {"status": "ok"},
            },
        )
        assert hb2.status_code == 200
        assert hb2.json()["paused"] is False


async def test_backoff_expiry_after_memory_clear_pushes_source_state(live_server):
    app, base = live_server
    state = app.state.vahak
    async with Pilot(base) as pilot:
        vahan, _ = await pair(pilot, base)
        source = (
            await pilot.post(
                "/api/sources", json={"name": "s", "base_url": "https://example.com"}
            )
        ).json()
        await pilot.post(
            "/api/jobs",
            json={
                "source_id": source["id"],
                "urls": ["https://example.com/1", "https://example.com/2"],
            },
        )
        await vahan.post(
            "/v1/heartbeat",
            json={
                "at": "2026-11-28T10:00:00+00:00",
                "cpu_percent": 1,
                "ram_percent": 1,
                "sandbox": {"status": "ok"},
            },
        )
        async with aconnect_sse(vahan, "GET", "/v1/events") as stream:
            events = stream.aiter_sse()
            await next_event(events, "hello")
            grant = (await vahan.post("/v1/attempts/next", json={})).json()
            await next_event(events, "source_state")
            await vahan.post(
                f"/v1/attempts/{grant['attempt']['id']}/result",
                json={"status": "failed", "http_status": 429, "retry_after_s": 30},
            )
            backing = await next_event(events, "source_state")
            assert backing[1]["hosts"][0]["state"] == "backing_off"
            # Wipe RateMemory to simulate a restart, then let the reaper expire the backoff.
            state.memory.backoffs.clear()
            await reaper.run_once(state, utcnow() + timedelta(seconds=31))
            _, recovered = await next_event(events, "source_state")
            assert recovered["hosts"][0]["state"] == "healthy"


async def test_a_new_stream_closes_the_old_one_and_revoking_closes_it(live_server):
    app, base = live_server
    async with Pilot(base) as pilot:
        vahan, device_id = await pair(pilot, base)
        async with aconnect_sse(vahan, "GET", "/v1/events") as old:
            old_events = old.aiter_sse()
            await next_event(old_events, "hello")
            async with aconnect_sse(vahan, "GET", "/v1/events") as new:
                new_events = new.aiter_sse()
                await next_event(new_events, "hello")
                assert await next_event(old_events) is None  # closed by the server
                await pilot.post(f"/api/devices/{device_id}/revoke")
                assert await next_event(new_events) is None
            refused = await vahan.get("/v1/events")
            assert refused.json()["error"]["code"] == "device_revoked"


async def test_job_available_and_source_state_reach_the_vahan(live_server):
    app, base = live_server
    async with Pilot(base) as pilot:
        vahan, _ = await pair(pilot, base)
        async with aconnect_sse(vahan, "GET", "/v1/events") as stream:
            events = stream.aiter_sse()
            await next_event(events, "hello")
            source = (
                await pilot.post(
                    "/api/sources",
                    json={"name": "s", "base_url": "https://example.com"},
                )
            ).json()
            await pilot.post(
                "/api/jobs",
                json={
                    "source_id": source["id"],
                    "urls": ["https://example.com/1", "https://example.com/2"],
                },
            )
            await next_event(events, "job_available")
            await vahan.post(
                "/v1/heartbeat",
                json={
                    "at": "2026-11-28T10:00:00+00:00",
                    "cpu_percent": 1,
                    "ram_percent": 1,
                    "sandbox": {"status": "ok"},
                },
            )
            grant = (await vahan.post("/v1/attempts/next", json={})).json()
            _, current = await next_event(events, "source_state")
            assert [(h["name"], h["state"]) for h in current["hosts"]] == [
                ("example.com", "healthy")
            ]
            await vahan.post(
                f"/v1/attempts/{grant['attempt']['id']}/result",
                json={"status": "failed", "http_status": 429, "retry_after_s": 60},
            )
            _, backing = await next_event(events, "source_state")
            assert backing["hosts"][0]["state"] == "backing_off"
            assert backing["hosts"][0]["backoff_until"]


async def test_the_dashboard_feed_says_what_changed(live_server):
    app, base = live_server
    async with Pilot(base) as pilot:
        async with aconnect_sse(pilot, "GET", "/api/events", timeout=10) as feed:
            events = feed.aiter_sse()
            await next_event(events, "hello")
            async with Pilot(base) as second:
                vahan, device_id = await pair(second, base)
                await vahan.aclose()
            _, change = await next_event(events, "change")
            assert change == {"type": "device", "id": device_id}


async def test_the_feed_needs_a_session(live_server):
    _, base = live_server
    async with httpx.AsyncClient(base_url=base) as stranger:
        assert (await stranger.get("/api/events")).status_code == 401
        assert (await stranger.get("/v1/events", headers=V1)).status_code == 401


async def test_the_dashboard_feed_ends_when_the_session_does(live_server):
    from dataclasses import replace

    app, base = live_server
    app.state.vahak.config = replace(app.state.vahak.config, feed_recheck_s=0.1)
    async with Pilot(base) as pilot:
        async with aconnect_sse(pilot, "GET", "/api/events", timeout=10) as feed:
            events = feed.aiter_sse()
            await next_event(events, "hello")
            assert (await pilot.post("/api/auth/logout")).status_code == 204
            assert await next_event(events) is None


async def test_acked_commands_prune_after_one_day_and_backoff_recovery_is_scoped(live_server):
    app, base = live_server
    state = app.state.vahak
    async with Pilot(base) as pilot:
        v1, d1 = await pair(pilot, base, "worker-a")
        v2, d2 = await pair(pilot, base, "worker-b")

        await pilot.post(f"/api/devices/{d1}/pause")
        async with aconnect_sse(v1, "GET", "/v1/events") as s1:
            e1 = s1.aiter_sse()
            _, cmd = await next_event(e1, "command")
            await v1.post(f"/v1/commands/{cmd['id']}/ack", json={"status": "completed"})
        await pilot.post(f"/api/devices/{d1}/resume")
        async with aconnect_sse(v1, "GET", "/v1/events") as s1:
            e1 = s1.aiter_sse()
            _, cmd2 = await next_event(e1, "command")
            await v1.post(f"/v1/commands/{cmd2['id']}/ack", json={"status": "completed"})

        # Old acked commands are cleaned up after EXPIRED_COMMAND_LIFE (1 day).
        await reaper.run_once(state, utcnow() + timedelta(days=2))
        async with state.db.read() as session:
            assert list(await session.scalars(select(DeviceCommand))) == []

        # Scoped backoff recovery: only source A receives recovery source_state, not source B.
        src_a = (
            await pilot.post("/api/sources", json={"name": "A", "base_url": "https://a.example"})
        ).json()
        src_b = (
            await pilot.post("/api/sources", json={"name": "B", "base_url": "https://b.example"})
        ).json()
        await pilot.post(
            "/api/jobs",
            json={"source_id": src_a["id"], "urls": ["https://a.example/1", "https://a.example/2"]},
        )
        await pilot.post(
            "/api/jobs",
            json={"source_id": src_b["id"], "urls": ["https://b.example/1", "https://b.example/2"]},
        )
        for v in (v1, v2):
            await v.post(
                "/v1/heartbeat",
                json={
                    "at": utcnow().isoformat(),
                    "cpu_percent": 1,
                    "ram_percent": 1,
                    "sandbox": {"status": "ok"},
                },
            )
        async with aconnect_sse(v1, "GET", "/v1/events") as s1, aconnect_sse(
            v2, "GET", "/v1/events"
        ) as s2:
            e1, e2 = s1.aiter_sse(), s2.aiter_sse()
            await next_event(e1, "hello")
            await next_event(e2, "hello")
            g1 = (await v1.post("/v1/attempts/next", json={})).json()
            g2 = (await v2.post("/v1/attempts/next", json={})).json()
            assert g1["source"]["id"] != g2["source"]["id"]
            await next_event(e1, "source_state")
            await next_event(e2, "source_state")

            failing = g1 if g1["source"]["id"] == src_a["id"] else g2
            failing_events = e1 if failing is g1 else e2
            other_events = e2 if failing is g1 else e1
            failing_client = v1 if failing is g1 else v2

            await failing_client.post(
                f"/v1/attempts/{failing['attempt']['id']}/result",
                json={"status": "failed", "http_status": 429, "retry_after_s": 30},
            )
            _, backing = await next_event(failing_events, "source_state")
            assert backing["hosts"][0]["state"] == "backing_off"

            state.memory.backoffs.clear()
            await reaper.run_once(state, utcnow() + timedelta(seconds=31))
            _, recovered = await next_event(failing_events, "source_state")
            assert recovered["hosts"][0]["state"] == "healthy"
            with pytest.raises(asyncio.TimeoutError):
                await next_event(other_events, "source_state", timeout=0.3)


pytestmark = pytest.mark.filterwarnings("error::RuntimeWarning")
