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
    assert {
        "list_bundles",
        "list_sources",
        "create_source",
        "update_source",
        "create_job",
        "list_pages",
        "create_schedule",
        "list_alerts",
    } <= names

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
        blocked_source = await mcp.handle_message(
            state,
            org.id,
            None,
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "create_source",
                    "arguments": {
                        "name": "BlockedSrc",
                        "base_url": "https://mcp.example.com",
                    },
                },
            },
            read_only=True,
        )
        assert blocked_source["result"]["isError"] is True
        blocked_update = await mcp.handle_message(
            state,
            org.id,
            None,
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "update_source",
                    "arguments": {
                        "source_id": source["id"],
                        "name": "UpdatedSrc",
                    },
                },
            },
            read_only=True,
        )
        assert blocked_update["result"]["isError"] is True
    _ = make_vahan, monkeypatch, setup, UUID


async def test_mcp_bundles_create_source_followups_discovered_and_zip_unpack(
    admin, make_vahan, state
):
    import io
    import zipfile

    from bundle_helpers import Pilot, bundle, manifest

    from vahak import signing

    await _enable_pro_license(admin, state)
    org_id = UUID((await admin.get("/api/me")).json()["org"]["id"])
    pilot = Pilot()
    await signing.install(state.config, pilot.public)

    pkg = bundle({"script.py": "def handle(ctx, ep): pass\n"})
    man = manifest(
        allowed_hosts=["mcp-e2e.example.com"],
        parameters_schema={"type": "object", "properties": {"max_links": {"type": "integer"}}},
    )
    envelope = pilot.sign(pkg, man, org=org_id)
    up_bundle = await admin.post(
        "/api/bundles",
        content=pkg,
        headers={
            "X-Vahak-Signature": base64.b64encode(envelope.encode()).decode(),
            "X-Vahak-Bundle-Name": "news-watcher",
        },
    )
    assert up_bundle.status_code == 201, up_bundle.text
    bundle_row = up_bundle.json()

    async def call_mcp(tool_name: str, arguments: dict, req_id: int = 1):
        resp = await admin.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            },
        )
        assert resp.status_code == 200, resp.text
        res = resp.json()["result"]
        text = res["content"][0]["text"]
        return res["isError"], text

    is_err, txt = await call_mcp("list_bundles", {})
    assert not is_err
    listed_bundles = json.loads(txt)["bundles"]
    assert len(listed_bundles) == 1
    b_info = listed_bundles[0]
    assert b_info["id"] == bundle_row["id"]
    assert b_info["name"] == "news-watcher"
    assert b_info["signer_fingerprint"] == bundle_row["signing_key_fingerprint"]
    assert b_info["allowed_hosts"] == ["mcp-e2e.example.com"]
    assert b_info["params_schema"] == man.parameters_schema

    # Reject unknown bundle_id cleanly.
    is_err, err_txt = await call_mcp(
        "create_source",
        {
            "name": "Bad Bundle Source",
            "base_url": "https://mcp-e2e.example.com",
            "bundle_id": str(uuid4()),
        },
    )
    assert is_err and err_txt

    # Create source bound to the approved signed bundle.
    is_err, src_txt = await call_mcp(
        "create_source",
        {
            "name": "MCP Bundle Source",
            "base_url": "https://mcp-e2e.example.com",
            "bundle_id": bundle_row["id"],
            "params": {"max_links": 5},
            "store_on_server": True,
            "target_tags": ["us-east"],
            "fanout_mode": "per_tag",
        },
    )
    assert not is_err, src_txt
    created_source = json.loads(src_txt)
    assert created_source["instruction"]["bundle_id"] == bundle_row["id"]
    assert created_source["instruction"]["params"] == {"max_links": 5}
    assert created_source["store_on_server"] is True
    assert created_source["target_tags"] == ["us-east"]
    assert created_source["fanout_mode"] == "per_tag"

    # Start parent job via enhanced create_job.
    start_url = "https://mcp-e2e.example.com/start"
    plain_url = "https://mcp-e2e.example.com/plain"
    is_err, job_txt = await call_mcp(
        "create_job",
        {
            "source_id": created_source["id"],
            "urls": [start_url, plain_url],
            "name": "Parent Crawl",
            "start": True,
            "target_tags": ["us-east"],
            "fanout_mode": "per_tag",
            "on_complete_changed_only": True,
            "on_complete_unwrap_json": True,
        },
    )
    assert not is_err, job_txt
    parent_job = json.loads(job_txt)
    assert parent_job["name"] == "Parent Crawl"
    assert parent_job["on_complete_changed_only"] is True
    assert parent_job["on_complete_unwrap_json"] is True

    # Worker uploads a multi-artifact ZIP (result.json + story.md + binary preview.pdf)
    # plus extracted endpoints, and a plain single-file UTF-8 payload.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("result.json", json.dumps({"title": "Story 1"}))
        zf.writestr("story.md", "# Story 1\n\nFull markdown story.")
        zf.writestr("preview.pdf", b"%PDF-1.4\xff\xfe\x00binary")
    zip_bytes = buf.getvalue()
    plain_bytes = b"plain utf-8 text"

    v = await make_vahan("mcp-worker")
    await v.heartbeat(sandbox="ok", tags=["us-east"])
    page_ids: dict[str, str] = {}
    for _ in range(2):
        g = (await v.next()).json()
        raw = zip_bytes if g["endpoint"] == start_url else plain_bytes
        uid = "zip-1" if g["endpoint"] == start_url else "plain-1"
        extra = (
            [start_url, "https://mcp-e2e.example.com/follow-1"]
            if g["endpoint"] == start_url
            else []
        )
        res = (
            await v.result(
                g["attempt"]["id"],
                http_status=200,
                extracted_endpoints=extra,
                page={
                    "uid": uid,
                    "url": g["endpoint"],
                    "http_status": 200,
                    "fetched_at": utcnow().isoformat(),
                    "content_hash": f"sha256:{hashlib.sha256(raw).hexdigest()}",
                    "size_bytes": len(raw),
                },
            )
        ).json()
        page_ids[g["endpoint"]] = res["page_id"]
        up = await v.client.post(f"/v1/pages/{res['page_id']}/content", content=raw)
        assert up.status_code == 200

    # get_page_content unpacks multi-artifact ZIP cleanly.
    is_err, zip_content_txt = await call_mcp("get_page_content", {"page_id": page_ids[start_url]})
    assert not is_err, zip_content_txt
    zip_payload = json.loads(zip_content_txt)
    assert zip_payload["encoding"] == "utf-8"
    assert zip_payload["primary_artifact"] == "result.json"
    assert json.loads(zip_payload["content"]) == {"title": "Story 1"}
    assert zip_payload["artifacts"]["story.md"] == "# Story 1\n\nFull markdown story."
    assert json.loads(zip_payload["artifacts"]["result.json"]) == {"title": "Story 1"}
    assert zip_payload["artifacts"]["preview.pdf"].startswith("base64:")

    # Single-file get_page_content remains backwards compatible.
    is_err, plain_txt = await call_mcp("get_page_content", {"page_id": page_ids[plain_url]})
    assert not is_err
    plain_payload = json.loads(plain_txt)
    assert plain_payload["encoding"] == "utf-8"
    assert plain_payload["content"] == "plain utf-8 text"
    assert "artifacts" not in plain_payload

    # get_job includes discovered_links + accurate discovered_count.
    is_err, get_job_txt = await call_mcp("get_job", {"job_id": parent_job["id"]})
    assert not is_err
    job_detail = json.loads(get_job_txt)
    assert job_detail["discovered_count"] == 2
    by_url = {d["url"]: d for d in job_detail["discovered_links"]}
    assert by_url[start_url]["already_seen_in_chain"] is True
    assert by_url["https://mcp-e2e.example.com/follow-1"]["already_seen_in_chain"] is False

    # Create follow-up job from unseen discovered URL via MCP.
    is_err, follow_txt = await call_mcp(
        "create_job",
        {
            "source_id": created_source["id"],
            "urls": ["https://mcp-e2e.example.com/follow-1"],
            "name": "Child Follow-up",
            "parent_job_id": parent_job["id"],
            "start": False,
        },
    )
    assert not is_err, follow_txt
    follow_job = json.loads(follow_txt)
    assert follow_job["parent_job_id"] == parent_job["id"]
    assert follow_job["name"] == "Child Follow-up"


def test_cli_mcp_requires_pro_license(monkeypatch, config):
    monkeypatch.setattr(Config, "from_env", classmethod(lambda cls: config))
    cli_res = CliRunner().invoke(cli_app, ["mcp"])
    assert cli_res.exit_code == 1
    assert "MCP server requires an active Vahak Pro" in cli_res.output


async def test_mcp_update_source(admin, state):
    from bundle_helpers import Pilot, bundle, manifest

    from vahak import signing

    await _enable_pro_license(admin, state)
    org_id = UUID((await admin.get("/api/me")).json()["org"]["id"])
    pilot = Pilot()
    await signing.install(state.config, pilot.public)

    pkg = bundle({"script.py": "def handle(ctx, ep): pass\n"})
    man = manifest(
        allowed_hosts=["mcp-update.example.com"],
        parameters_schema={"type": "object", "properties": {"max_items": {"type": "integer"}}},
    )
    envelope = pilot.sign(pkg, man, org=org_id)
    up_bundle = await admin.post(
        "/api/bundles",
        content=pkg,
        headers={
            "X-Vahak-Signature": base64.b64encode(envelope.encode()).decode(),
            "X-Vahak-Bundle-Name": "update-watcher",
        },
    )
    assert up_bundle.status_code == 201, up_bundle.text
    bundle_row = up_bundle.json()

    async def call_mcp(tool_name: str, arguments: dict, req_id: int = 1):
        resp = await admin.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments},
            },
        )
        assert resp.status_code == 200, resp.text
        res = resp.json()["result"]
        return res["isError"], res["content"][0]["text"]

    # Create an unbundled source first.
    is_err, created_txt = await call_mcp(
        "create_source",
        {
            "name": "Original Source",
            "base_url": "https://mcp-update.example.com/v1",
            "store_on_server": False,
        },
    )
    assert not is_err, created_txt
    created = json.loads(created_txt)

    # Setting params without a bundle is rejected.
    is_err, err_txt = await call_mcp(
        "update_source",
        {"source_id": created["id"], "params": {"max_items": 3}},
    )
    assert is_err and "Choose a bundle" in err_txt

    # Attach bundle and update core fields in one call.
    is_err, updated_txt = await call_mcp(
        "update_source",
        {
            "source_id": created["id"],
            "name": "Updated Source",
            "base_url": "https://mcp-update.example.com/v2",
            "bundle_id": bundle_row["id"],
            "params": {"max_items": 3},
            "block_policy": "pause",
            "store_on_server": True,
            "target_tags": ["us-east", "eu-west"],
            "fanout_mode": "per_tag",
        },
    )
    assert not is_err, updated_txt
    updated = json.loads(updated_txt)
    assert updated["name"] == "Updated Source"
    assert updated["base_url"] == "https://mcp-update.example.com/v2"
    assert updated["block_policy"] == "pause"
    assert updated["store_on_server"] is True
    assert updated["target_tags"] == ["us-east", "eu-west"]
    assert updated["fanout_mode"] == "per_tag"
    assert updated["instruction"]["bundle_id"] == bundle_row["id"]
    assert updated["instruction"]["params"] == {"max_items": 3}

    # Update params alone on an already-bundled source.
    is_err, params_txt = await call_mcp(
        "update_source",
        {"source_id": created["id"], "params": {"max_items": 10}},
    )
    assert not is_err, params_txt
    params_updated = json.loads(params_txt)
    assert params_updated["instruction"]["params"] == {"max_items": 10}
    assert params_updated["name"] == "Updated Source"

    # Reject unknown source_id and archived sources.
    is_err, missing_txt = await call_mcp("update_source", {"source_id": str(uuid4())})
    assert is_err and missing_txt

    archived = await admin.post(f"/api/sources/{created['id']}/archive")
    assert archived.status_code == 204
    is_err, archived_txt = await call_mcp(
        "update_source", {"source_id": created["id"], "name": "After Archive"}
    )
    assert is_err and "archived" in archived_txt.lower()


async def test_mcp_internal_nudge_auth_discovery_and_stdio_wiring(
    admin, app, make_vahan, monkeypatch, state, tmp_path
):
    import io
    import sys

    from vahak.app import _clear_server_url, _write_server_url
    from vahak.cli import _local_server_url

    # 1. URL resolution priority: server_url > server.url file > public_url > default.
    cfg_dir = tmp_path / "url-prio"
    cfg_dir.mkdir()
    cfg = Config(data_dir=cfg_dir, public_url="https://public.example.test/")
    assert mcp_server.resolve_server_url(cfg) == "https://public.example.test"

    cfg_listen = dataclasses.replace(cfg, listen_url=_local_server_url("0.0.0.0", 8085))
    assert cfg_listen.listen_url == "http://127.0.0.1:8085"
    _write_server_url(cfg_listen)
    assert mcp_server.resolve_server_url(cfg) == "http://127.0.0.1:8085"

    cfg_explicit = dataclasses.replace(cfg, server_url="http://127.0.0.1:9090/")
    assert mcp_server.resolve_server_url(cfg_explicit) == "http://127.0.0.1:9090"

    _clear_server_url(cfg_listen)
    assert not cfg_listen.server_url_path.exists()
    assert mcp_server.resolve_server_url(Config(data_dir=cfg_dir)) == "http://127.0.0.1:8000"

    # 2. /api/internal/nudge rejects missing/bad tokens and unlicensed servers.
    org_id = UUID((await admin.get("/api/me")).json()["org"]["id"])
    no_auth = await admin.post("/api/internal/nudge", json={"org_id": str(org_id)})
    assert no_auth.status_code == 401

    bad_auth = await admin.post(
        "/api/internal/nudge",
        json={"org_id": str(org_id)},
        headers={"Authorization": "Bearer wrong-token"},
    )
    assert bad_auth.status_code == 401

    valid_headers = {"Authorization": f"Bearer {state.keys.internal_nudge_token()}"}
    unlicensed = await admin.post(
        "/api/internal/nudge",
        json={"org_id": str(org_id)},
        headers=valid_headers,
    )
    assert unlicensed.status_code == 403
    assert unlicensed.json()["error"]["code"] == "license_required"

    # 3. With Pro license, valid nudge delivers job_available to connected device stream.
    await _enable_pro_license(admin, state)
    vahan = await make_vahan("nudge-vahan")
    vahan_uuid = UUID(str(vahan.device_id))
    stream = state.hub.open_device(vahan_uuid)
    try:
        nudged = await admin.post(
            "/api/internal/nudge",
            json={"org_id": str(org_id)},
            headers=valid_headers,
        )
        assert nudged.status_code == 204
        msg = stream.queue.get_nowait()
        assert msg is not None and msg.event == "job_available"
    finally:
        state.hub.drop_device(vahan_uuid, stream)

    # 4. nudge_server succeeds via ASGITransport and fails silently when unreachable.
    state.config = dataclasses.replace(state.config, server_url="http://127.0.0.1:8000")
    state.nudge_transport = httpx.ASGITransport(app=app)
    stream = state.hub.open_device(vahan_uuid)
    try:
        ok = await mcp_server.nudge_server(state, org_id)
        assert ok is True
        msg = stream.queue.get_nowait()
        assert msg is not None and msg.event == "job_available"
    finally:
        state.hub.drop_device(vahan_uuid, stream)
        state.nudge_transport = None

    unreachable_state = dataclasses.replace(
        state,
        config=dataclasses.replace(state.config, server_url="http://127.0.0.1:1"),
        nudge_transport=httpx.MockTransport(
            lambda _req: (_ for _ in ()).throw(httpx.ConnectError("refused"))
        ),
    )
    assert await mcp_server.nudge_server(unreachable_state, org_id) is False

    # 5. _serve_stdio_async wires nudge for create_job(start=True) & trigger_schedule,
    #    skips nudge when start=False, and succeeds silently when server is unreachable.
    src = (
        await admin.post(
            "/api/sources", json={"name": "StdioNudgeSrc", "base_url": "https://example.com"}
        )
    ).json()
    sched = (
        await admin.post(
            "/api/schedules",
            json={
                "source_id": src["id"],
                "name": "StdioNudgeSched",
                "kind": "interval",
                "interval_seconds": 300,
                "urls": ["https://example.com/sched"],
            },
        )
    ).json()

    nudge_calls: list[UUID] = []

    async def fake_nudge(st, oid, **_kw):
        nudge_calls.append(oid)
        return True

    monkeypatch.setattr(mcp_server, "nudge_server", fake_nudge)
    monkeypatch.setattr(mcp_server.AppState, "open", classmethod(lambda cls, _cfg: state))
    monkeypatch.setattr(state.db, "dispose", lambda: _noop_async())

    stdio_requests = "\n".join(
        [
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "create_job",
                        "arguments": {
                            "source_id": src["id"],
                            "urls": ["https://example.com/no-start"],
                            "start": False,
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "create_job",
                        "arguments": {
                            "source_id": src["id"],
                            "urls": ["https://example.com/start"],
                            "start": True,
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "trigger_schedule",
                        "arguments": {"schedule_id": sched["id"]},
                    },
                }
            ),
        ]
    )
    out_buf = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdio_requests + "\n"))
    monkeypatch.setattr(sys, "stdout", out_buf)
    await mcp_server._serve_stdio_async(state.config, None)
    responses = [json.loads(line) for line in out_buf.getvalue().strip().splitlines()]
    assert len(responses) == 3
    assert all(r["result"]["isError"] is False for r in responses)
    assert nudge_calls == [org_id, org_id]


async def _noop_async() -> None:
    return None
