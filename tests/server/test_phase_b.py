"""Phase B tests: cron/interval schedules, content-hash deltas, alerts, sinks, and MCP."""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

from vahak import setup
from vahak.auth.passwords import hash_password
from vahak.cli import app as cli_app
from vahak.commercial import alerts as alert_svc
from vahak.commercial import mcp
from vahak.commercial.keys import LicenseError, sign_license
from vahak.commercial.mcp import server as mcp_server
from vahak.commercial.models import LicenseClaims
from vahak.commercial.schedules import cron
from vahak.config import Config
from vahak.ids import utcnow
from vahak.models import User
from vahak.tasks import reaper


async def _enable_pro_license(admin, state) -> None:
    priv = Ed25519PrivateKey.generate()
    pub = base64.b64encode(
        priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ).decode("ascii")
    state.config = dataclasses.replace(state.config, license_public_key=pub)
    token = sign_license(
        priv,
        LicenseClaims(
            license_id=uuid4(),
            edition="pro",
            holder="PhaseB Test",
            email="pro@example.test",
            seats=1,
            lifetime=True,
            issued_at=datetime.now(timezone.utc),
        ),
    )
    res = await admin.put("/api/license", json={"license_key": token})
    assert res.status_code == 200, res.text


def test_cron_parser_handles_ranges_steps_aliases_and_dow():
    base = datetime(2026, 12, 8, 10, 14, 0, tzinfo=timezone.utc)
    nxt = cron.next_cron_time("*/15 * * * *", base)
    assert nxt == datetime(2026, 12, 8, 10, 15, 0, tzinfo=timezone.utc)

    daily = cron.next_cron_time("@daily", base)
    assert daily == datetime(2026, 12, 9, 0, 0, 0, tzinfo=timezone.utc)

    sunday = cron.next_cron_time("30 12 * * 7", datetime(2026, 12, 12, 0, 0, tzinfo=timezone.utc))
    assert sunday.weekday() == 6 and sunday.hour == 12 and sunday.minute == 30

    with pytest.raises(ValueError):
        cron.validate_cron("61 * * * *", base)


async def test_schedules_cron_interval_reaper_and_concurrency_guard(admin, make_vahan, state):
    # Unlicensed Community server blocks /api/schedules* with 403 license_required.
    unlicensed = await admin.get("/api/schedules")
    assert unlicensed.status_code == 403
    assert unlicensed.json()["error"]["code"] == "license_required"

    await _enable_pro_license(admin, state)

    source = (
        await admin.post(
            "/api/sources",
            json={"name": "ScheduledDocs", "base_url": "https://docs.example.com"},
        )
    ).json()

    bad = await admin.post(
        "/api/schedules",
        json={
            "source_id": source["id"],
            "name": "BadCron",
            "kind": "cron",
            "cron_expr": "bad expr",
            "urls": ["https://docs.example.com/a"],
        },
    )
    assert bad.status_code == 400

    sched = (
        await admin.post(
            "/api/schedules",
            json={
                "source_id": source["id"],
                "name": "Hourly",
                "kind": "interval",
                "interval_seconds": 300,
                "urls": ["https://docs.example.com/a"],
                "parameters": {"format": "md"},
            },
        )
    ).json()
    assert sched["kind"] == "interval"
    assert sched["parameters"] == {"format": "md"}

    # Unbundled source skips gracefully and records schedule_skipped.
    future = utcnow() + timedelta(minutes=6)
    await reaper.run_once(state, now=future)
    trail_events = (await admin.get("/api/trail?action=schedule_skipped")).json()["events"]
    assert len(trail_events) == 1

    # Give source a bundle instruction and run again.
    from sqlalchemy import select

    from vahak.models import Bundle, Source

    async with state.db.write() as session:
        src_row = await session.scalar(select(Source).where(Source.id == UUID(source["id"])))
        b = Bundle(
            org_id=src_row.org_id,
            name="sched-stub",
            version=1,
            sha256="0" * 64,
            size_bytes=1,
            manifest={
                "entrypoint": "main.py",
                "python_version": "3.12",
                "packages": [],
                "allowed_hosts": [],
                "limits": {
                    "memory_mb": 256,
                    "cpus": 1.0,
                    "pids": 64,
                    "timeout_s": 30,
                    "output_bytes": 1000000,
                },
                "needs_browser": False,
            },
            signature="{}",
            signing_key_fingerprint="stub",
        )
        session.add(b)
        await session.flush()
        src_row.instruction = {
            "bundle_id": str(b.id),
            "sha256": "0" * 64,
            "version": 1,
            "entrypoint": "main.py",
            "params": {},
        }
        src_row.instruction_version = 1

    # Manually nudge schedule back to due and trigger via reaper.
    future2 = future + timedelta(minutes=6)
    await reaper.run_once(state, now=future2)

    jobs_res = (await admin.get(f"/api/jobs?source_id={source['id']}")).json()["jobs"]
    assert len(jobs_res) == 1
    assert jobs_res[0]["schedule_id"] == sched["id"]
    assert jobs_res[0]["parameters"] == {"format": "md"}

    # Allow concurrent = False: a second due pass while first job is still queued skips.
    await reaper.run_once(state, now=future2 + timedelta(minutes=10))
    jobs_res2 = (await admin.get(f"/api/jobs?source_id={source['id']}")).json()["jobs"]
    assert len(jobs_res2) == 1

    # Manual trigger creates a new run immediately.
    triggered = await admin.post(f"/api/schedules/{sched['id']}/run")
    assert triggered.status_code == 200
    assert (await admin.get(f"/api/jobs?source_id={source['id']}")).json()["total"] == 2

    # Clean delete.
    assert (await admin.delete(f"/api/schedules/{sched['id']}")).status_code == 204


async def test_content_hash_delta_detection_and_alerts_and_sinks(
    admin, make_vahan, state, monkeypatch
):
    received_webhooks: list[tuple[str, dict[str, str], dict]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        received_webhooks.append(
            (str(req.url), {k.lower(): v for k, v in req.headers.items()}, json.loads(req.content))
        )
        return httpx.Response(200, json={"ok": True})

    state.alert_transport = httpx.MockTransport(handler)
    s3_puts: list[tuple[str, bytes]] = []

    def s3_handler(req: httpx.Request) -> httpx.Response:
        if req.method == "PUT":
            s3_puts.append((req.url.path, req.content))
        return httpx.Response(200)

    state.s3_transport = httpx.MockTransport(s3_handler)

    # Unlicensed Community server blocks /api/alerts* with 403 license_required.
    unlicensed_list = await admin.get("/api/alerts")
    assert unlicensed_list.status_code == 403
    assert unlicensed_list.json()["error"]["code"] == "license_required"
    unlicensed_create = await admin.post(
        "/api/alerts",
        json={
            "name": "Gated",
            "kind": "webhook",
            "events": ["content_changed"],
            "endpoint_url": "https://hooks.example.com/gated",
        },
    )
    assert unlicensed_create.status_code == 403
    assert unlicensed_create.json()["error"]["code"] == "license_required"

    await _enable_pro_license(admin, state)

    # SSRF guard still blocks loopback webhooks by default when ALLOW_PRIVATE_STORAGE is off.
    blocked_alert = await admin.post(
        "/api/alerts",
        json={
            "name": "LocalSSRF",
            "kind": "webhook",
            "events": ["content_changed"],
            "endpoint_url": "http://127.0.0.1:9999/hook",
        },
    )
    assert blocked_alert.status_code == 400

    # Create signed webhook alert + Slack alert.
    hook = (
        await admin.post(
            "/api/alerts",
            json={
                "name": "DeltaHook",
                "kind": "webhook",
                "events": ["content_changed", "job_completed", "job_failed", "device_offline"],
                "endpoint_url": "https://hooks.example.com/delta",
                "secret": "top-secret-key",
            },
        )
    ).json()
    slack = (
        await admin.post(
            "/api/alerts",
            json={
                "name": "SlackOps",
                "kind": "slack",
                "events": ["host_blocked"],
                "endpoint_url": "https://hooks.slack.com/services/T/B/X",
            },
        )
    ).json()
    assert slack["has_secret"] is False

    target = (
        await admin.post(
            "/api/storage-targets",
            json={
                "name": "S3Sink",
                "endpoint_url": "https://s3.example.com",
                "region": "us-east-1",
                "bucket": "vahak-sink",
                "access_key_id": "AKIATEST1234567890",
                "secret_access_key": "secret",
            },
        )
    ).json()
    source = (
        await admin.post(
            "/api/sources",
            json={
                "name": "DeltaSite",
                "base_url": "https://delta.example.com",
                "storage_target_id": target["id"],
                "storage_mode": "reactive",
            },
        )
    ).json()
    vahan = await make_vahan("delta-worker", "203.0.113.70")

    def page_payload(uid: str, body: bytes):
        digest = hashlib.sha256(body).hexdigest()
        return {
            "uid": uid,
            "url": "https://delta.example.com/feed",
            "http_status": 200,
            "fetched_at": "2026-12-08T10:00:00Z",
            "content_hash": f"sha256:{digest}",
            "size_bytes": len(body),
        }

    # Run 1: initial baseline (changed=True, previous_hash=None; no content_changed alert).
    j1 = (
        await admin.post(
            "/api/jobs",
            json={"source_id": source["id"], "urls": ["https://delta.example.com/feed"]},
        )
    ).json()
    g1 = (await vahan.next()).json()
    body1 = b'{"v": 1}'
    r1 = (await vahan.result(g1["attempt"]["id"], page=page_payload("uid1", body1))).json()
    assert r1["want_content"] is True
    assert (
        await vahan.client.post(f"/v1/pages/{r1['page_id']}/content", content=body1)
    ).status_code == 200

    p1 = (await admin.get(f"/api/pages?job_id={j1['id']}")).json()["pages"][0]
    assert p1["changed"] is True
    assert p1["previous_hash"] is None
    assert p1["previous_page_id"] is None
    # Job 1 fired job_completed, NOT content_changed.
    assert [w[2]["event"] for w in received_webhooks] == ["job_completed"]

    # Run 2: same hash -> changed=False.
    j2 = (
        await admin.post(
            "/api/jobs",
            json={"source_id": source["id"], "urls": ["https://delta.example.com/feed"]},
        )
    ).json()
    g2 = (await vahan.next()).json()
    r2 = (await vahan.result(g2["attempt"]["id"], page=page_payload("uid2", body1))).json()
    assert (
        await vahan.client.post(f"/v1/pages/{r2['page_id']}/content", content=body1)
    ).status_code == 200
    p2 = (await admin.get(f"/api/pages?job_id={j2['id']}")).json()["pages"][0]
    assert p2["changed"] is False
    assert p2["previous_hash"] == p1["content_hash"]
    assert p2["previous_page_id"] == p1["id"]

    # Run 3: modified body + completion sink (auto jsonl export + signed webhook).
    received_webhooks.clear()
    s3_puts.clear()
    j3 = (
        await admin.post(
            "/api/jobs",
            json={
                "source_id": source["id"],
                "urls": ["https://delta.example.com/feed"],
                "on_complete_export_format": "jsonl",
                "on_complete_storage_target_id": target["id"],
                "on_complete_webhook_url": "https://sink.example.com/complete",
                "on_complete_webhook_secret": "sink-secret",
            },
        )
    ).json()
    g3 = (await vahan.next()).json()
    body3 = b'{"v": 2}'
    r3 = (await vahan.result(g3["attempt"]["id"], page=page_payload("uid3", body3))).json()
    # Sink waits until the reactive page upload finishes!
    assert not any(url == "https://sink.example.com/complete" for url, _, _ in received_webhooks)

    assert (
        await vahan.client.post(f"/v1/pages/{r3['page_id']}/content", content=body3)
    ).status_code == 200

    p3 = (await admin.get(f"/api/pages?job_id={j3['id']}&changed=true")).json()["pages"]
    assert len(p3) == 1
    assert p3[0]["changed"] is True
    assert p3[0]["previous_hash"] == p1["content_hash"]

    events_sent = [w[2]["event"] for w in received_webhooks]
    assert "content_changed" in events_sent
    assert "job_completed" in events_sent
    assert "job_sink" in events_sent

    # Verify HMAC signature header on sink webhook.
    sink_call = next(w for w in received_webhooks if w[2]["event"] == "job_sink")
    assert sink_call[2]["data"]["export"]["format"] == "jsonl"
    assert sink_call[2]["data"]["changed_pages"] == 1
    assert any(path.endswith(".jsonl") for path, _ in s3_puts)
    assert "x-vahak-signature-256" in sink_call[1]

    # Verify Slack alert on host_blocked + alert delivery history on GET /alerts/{id}.
    g_block = (
        await admin.post(
            "/api/jobs", json={"source_id": source["id"], "urls": ["https://delta.example.com/403"]}
        )
    ).json()
    grant_b = (await vahan.next()).json()
    await vahan.result(grant_b["attempt"]["id"], status="failed", http_status=403, signal="blocked")
    assert any(
        url == "https://hooks.slack.com/services/T/B/X" and "Host blocked" in body["text"]
        for url, _, body in received_webhooks
    )
    assert len((await admin.get(f"/api/alerts/{hook['id']}")).json()["deliveries"]) >= 3

    # Verify device_offline fires once per offline transition and resets on next heartbeat.
    received_webhooks.clear()
    await reaper.run_once(state, now=utcnow() + timedelta(minutes=5))
    offline_events = [w for w in received_webhooks if w[2]["event"] == "device_offline"]
    assert len(offline_events) == 1
    await reaper.run_once(state, now=utcnow() + timedelta(minutes=6))
    assert len([w for w in received_webhooks if w[2]["event"] == "device_offline"]) == 1

    # Verify HMAC verification formula matches commercial.alerts.sign_payload.
    raw_test = json.dumps({"hello": "world"}).encode("utf-8")
    expected = "sha256=" + hmac.new(b"k", raw_test, hashlib.sha256).hexdigest()
    assert alert_svc.sign_payload("k", raw_test) == expected
    _ = g_block


async def test_mcp_http_and_read_only_guard(admin, app, make_vahan, monkeypatch, state):
    # Unlicensed blocks both HTTP /api/mcp and `vahak mcp` CLI.
    unlicensed_mcp = await admin.post(
        "/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}
    )
    assert unlicensed_mcp.status_code == 403
    assert unlicensed_mcp.json()["error"]["code"] == "license_required"

    with pytest.raises(LicenseError, match="MCP server requires an active Vahak Pro"):
        await mcp_server._serve_stdio_async(state.config, None)

    await _enable_pro_license(admin, state)

    source = (
        await admin.post(
            "/api/sources", json={"name": "MCPSrc", "base_url": "https://mcp.example.com"}
        )
    ).json()

    init = await admin.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init.status_code == 200
    assert init.json()["result"]["serverInfo"]["name"] == "vahak-mcp"

    listed = (
        await admin.post("/api/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    ).json()
    names = {t["name"] for t in listed["result"]["tools"]}
    assert {"list_sources", "create_job", "list_pages", "create_schedule", "list_alerts"} <= names

    created = (
        await admin.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "create_job",
                    "arguments": {
                        "source_id": source["id"],
                        "urls": ["https://mcp.example.com/1"],
                        "start": False,
                    },
                },
            },
        )
    ).json()
    assert created["result"]["isError"] is False
    job_data = json.loads(created["result"]["content"][0]["text"])
    assert job_data["source_id"] == source["id"]

    res_list = (
        await admin.post("/api/mcp", json={"jsonrpc": "2.0", "id": 4, "method": "resources/list"})
    ).json()
    assert any(
        r["uri"] == f"vahak://sources/{source['id']}" for r in res_list["result"]["resources"]
    )

    # Read-only demo account cannot call mutating MCP tools.
    from server_helpers import client_for, sign_in

    async with state.db.write() as session:
        state.config = state.config
        from sqlalchemy import select

        from vahak.models import Org

        org = await session.scalar(select(Org))
        session.add(
            User(
                org_id=org.id,
                email="demo@example.test",
                password_hash=hash_password("Correct-Horse-9"),
                read_only=True,
            )
        )
    async with client_for(app, "198.51.100.9") as demo:
        assert (await sign_in(demo, email="demo@example.test")).status_code == 200
        blocked = await mcp.handle_message(
            state,
            org.id,
            None,
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {
                    "name": "create_job",
                    "arguments": {"source_id": source["id"], "urls": ["https://mcp.example.com/2"]},
                },
            },
            read_only=True,
        )
        assert blocked["result"]["isError"] is True
    _ = make_vahan, monkeypatch, setup, UUID


def test_cli_mcp_requires_pro_license(monkeypatch, config):
    monkeypatch.setattr(Config, "from_env", classmethod(lambda cls: config))
    cli_res = CliRunner().invoke(cli_app, ["mcp"])
    assert cli_res.exit_code == 1
    assert "MCP server requires an active Vahak Pro" in cli_res.output
