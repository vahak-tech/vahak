import base64
import json
import socket
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from server_helpers import ADMIN_EMAIL, ORIGIN, PASSWORD, V1, client_for, identity, sign_in
from sqlalchemy import func, select
from typer.testing import CliRunner

from vahak import setup
from vahak.api import views
from vahak.cli import app as cli_app
from vahak.commercial import mcp
from vahak.commercial.keys import sign_license
from vahak.commercial.models import LicenseClaims
from vahak.config import Config
from vahak.ids import utcnow
from vahak.models import Device, Org, RateLimitState


async def _enable_pro_license(admin, state, *, email: str = "billing@secret-corp.example") -> None:
    priv = Ed25519PrivateKey.generate()
    pub_b64 = base64.b64encode(
        priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ).decode("ascii")
    state.config = replace(state.config, license_public_key=pub_b64)
    now = utcnow()
    token = sign_license(
        priv,
        LicenseClaims(
            license_id=uuid4(),
            edition="pro",
            holder="Secret Corp",
            email=email,
            seats=1,
            lifetime=False,
            issued_at=now - timedelta(days=1),
            expires_at=now + timedelta(days=30),
        ),
    )
    res = await admin.put("/api/license", json={"license_key": token})
    assert res.status_code == 200, res.text


async def test_read_only_privacy_redaction_and_live_vahan(
    admin, app, make_vahan, state, monkeypatch
):
    await _enable_pro_license(admin, state)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 443))
        ],
    )

    # Create a storage target, source, alert channel, schedule, and job with webhooks.
    st_res = await admin.post(
        "/api/storage-targets",
        json={
            "name": "PrivateS3",
            "endpoint_url": "https://s3.internal.secret-corp.example:9000",
            "region": "us-east-1",
            "bucket": "secret-bucket",
            "access_key_id": "AKIASECRETKEY123456",
            "secret_access_key": "super-secret-value-123456",
        },
    )
    assert st_res.status_code == 201, st_res.text
    st = st_res.json()

    src_res = await admin.post(
        "/api/sources",
        json={"name": "DemoSrc", "base_url": "https://example.com"},
    )
    assert src_res.status_code == 201, src_res.text
    src = src_res.json()

    alert_res = await admin.post(
        "/api/alerts",
        json={
            "name": "SlackOps",
            "kind": "slack",
            "events": ["job_completed"],
            "endpoint_url": "https://hooks.slack.com/services/T000/B000/SECRETTOKEN",
            "config": {"host": "smtp.internal.local", "username": "ops-mailer", "port": 587},
        },
    )
    assert alert_res.status_code == 201, alert_res.text
    alert = alert_res.json()

    sched_res = await admin.post(
        "/api/schedules",
        json={
            "source_id": src["id"],
            "name": "Hourly",
            "kind": "interval",
            "interval_seconds": 300,
            "urls": ["https://example.com/1"],
            "on_complete_webhook_url": "https://hooks.secret-corp.example/sched-done",
        },
    )
    assert sched_res.status_code == 201, sched_res.text
    sched = sched_res.json()

    # Connect a real Vahan worker on a real IP and give it an owner contact.
    real_ip = "198.51.100.42"
    vahan = await make_vahan("worker-alpha", ip=real_ip)
    async with state.db.write() as session:
        dev = await session.scalar(select(Device).where(Device.name == "worker-alpha"))
        dev.owner_contact = "alice-ops@secret-corp.example"

    job_res = await admin.post(
        "/api/jobs",
        json={
            "source_id": src["id"],
            "urls": ["https://example.com/1"],
            "start": True,
            "on_complete_webhook_url": "https://hooks.secret-corp.example/job-done",
        },
    )
    assert job_res.status_code == 201, job_res.text
    job = job_res.json()

    # Real /v1/* worker still fetches and reports an attempt normally.
    nxt_res = await vahan.next()
    assert nxt_res.status_code == 200, nxt_res.text
    nxt = nxt_res.json()
    assert nxt["attempt"]["id"]
    res_report = await vahan.result(nxt["attempt"]["id"], status="succeeded", http_status=200)
    assert res_report.status_code == 200

    async with state.db.write() as session:
        rate_row = await session.scalar(
            select(RateLimitState).where(
                RateLimitState.scope == "host",
                RateLimitState.name == "example.com",
                RateLimitState.egress_ip == real_ip,
            )
        )
        rate_row.backoff_until = utcnow() + timedelta(minutes=5)

    # Also create a pending pairing request before testing redaction so we verify
    # admin sees pairing requests/codes while read_only gets empty lists for both.
    async with client_for(app, "198.51.100.77", headers=V1) as stranger:
        req_res = await stranger.post(
            "/v1/pairing/requests",
            json={
                **identity("pending-worker"),
                "owner": {
                    "name": "Ops",
                    "contact": "pending-ops@secret-corp.example",
                    "note": "hi",
                },
            },
        )
        assert req_res.status_code == 201, req_res.text

    # Admin sees all real values.
    admin_devs = (await admin.get("/api/devices")).json()["devices"]
    assert admin_devs[0]["egress_ip"] == real_ip
    assert admin_devs[0]["owner"]["contact"] == "alice-ops@secret-corp.example"
    assert len((await admin.get("/api/pairing-codes")).json()["codes"]) >= 1
    assert len((await admin.get("/api/pairing-requests")).json()["requests"]) == 1
    assert (await admin.get("/api/storage-targets")).json()["targets"][0][
        "endpoint_url"
    ] == "https://s3.internal.secret-corp.example:9000"
    assert (await admin.get("/api/alerts")).json()["alerts"][0][
        "endpoint_url"
    ] == "https://hooks.slack.com/services/T000/B000/SECRETTOKEN"
    assert (await admin.get("/api/license")).json()["license"][
        "email"
    ] == "billing@secret-corp.example"
    assert (await admin.get("/api/rate-state")).json()["entries"][0]["egress_ip"] == real_ip

    # Create a read_only demo user and verify redaction across endpoints.
    await setup.add_user(state.config, "demo@example.test", PASSWORD, read_only=True)
    async with client_for(app, "198.51.100.99") as demo:
        assert (await sign_in(demo, email="demo@example.test")).status_code == 200

        me_data = (await demo.get("/api/me")).json()
        assert me_data["user"]["read_only"] is True
        assert me_data["docs_url"] == "https://vahak.tech/docs/"
        assert me_data["entitlements"]["email"] == views.DEMO_CONTACT

        lic_data = (await demo.get("/api/license")).json()
        assert lic_data["license"]["email"] == views.DEMO_CONTACT

        devs = (await demo.get("/api/devices")).json()["devices"]
        assert devs[0]["egress_ip"] == views.mask_ip(real_ip)
        assert devs[0]["egress_ip"].startswith("203.0.113.")
        assert devs[0]["owner"]["contact"] == views.DEMO_CONTACT

        job_detail = (await demo.get(f"/api/jobs/{job['id']}")).json()
        assert job_detail["on_complete_webhook_url"] == views.DEMO_URL
        assert job_detail["attempts"][0]["egress_ip"] == views.mask_ip(real_ip)

        targets = (await demo.get("/api/storage-targets")).json()["targets"]
        assert targets[0]["id"] == st["id"]
        assert targets[0]["endpoint_url"] == views.DEMO_URL
        assert targets[0]["access_key_preview"] == views.DEMO_REDACTED

        alerts_list = (await demo.get("/api/alerts")).json()["alerts"]
        assert alerts_list[0]["id"] == alert["id"]
        assert alerts_list[0]["endpoint_url"] == views.DEMO_URL
        assert alerts_list[0]["config"]["host"] == views.DEMO_REDACTED
        assert alerts_list[0]["config"]["username"] == views.DEMO_REDACTED
        assert alerts_list[0]["config"]["port"] == 587

        sched_detail = (await demo.get(f"/api/schedules/{sched['id']}")).json()
        assert sched_detail["on_complete_webhook_url"] == views.DEMO_URL

        rates = (await demo.get("/api/rate-state")).json()["entries"]
        assert rates[0]["egress_ip"] == views.mask_ip(real_ip)

        assert (await demo.get("/api/pairing-codes")).json()["codes"] == []
        assert (await demo.get("/api/pairing-requests")).json()["requests"] == []

        trail_events = (await demo.get("/api/trail")).json()["events"]
        assert all(
            (ev["detail"] or {}).get("ip") != real_ip
            and (ev["detail"] or {}).get("ip") != "198.51.100.99"
            for ev in trail_events
        )

        # MCP read_only caller also receives redacted job/schedule/alert views.
        async with state.db.read() as session:
            org = await session.scalar(select(Org))
        mcp_alerts = await mcp.handle_message(
            state,
            org.id,
            None,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "list_alerts", "arguments": {}},
            },
            read_only=True,
        )
        parsed_alerts = json.loads(mcp_alerts["result"]["content"][0]["text"])
        assert parsed_alerts["alerts"][0]["endpoint_url"] == views.DEMO_URL
    _ = monkeypatch


async def test_demo_mode_blocks_pairing_while_paired_workers_run(admin, app, make_vahan, state):
    # Pair a demo worker before activating demo_mode / lock_pairing.
    vahan = await make_vahan("paired-demo-worker", ip="198.51.100.50")
    code = (await admin.post("/api/pairing-codes", json={"device_name": "new-one"})).json()["code"]

    async with state.db.read() as session:
        before_devices = await session.scalar(select(func.count()).select_from(Device))

    state.config = replace(state.config, demo_mode=True)
    async with client_for(app, "198.51.100.88", headers=V1) as unauth:
        blocked_req = await unauth.post(
            "/v1/pairing/requests",
            json={
                **identity("unsolicited"),
                "owner": {"name": "Mallory", "contact": "mallory@example.com"},
            },
        )
        assert blocked_req.status_code == 403
        assert (
            blocked_req.json()["error"]["message"]
            == "Unsolicited pairing requests are disabled in demo mode."
        )

        # lock_pairing=True blocks /v1/pairing/complete even if an admin generated a code.
        state.config = replace(state.config, demo_mode=True, lock_pairing=True)
        locked_complete = await unauth.post(
            "/v1/pairing/complete",
            json={"code": code, **identity("new-one")},
        )
        assert locked_complete.status_code == 403
        assert locked_complete.json()["error"]["code"] == "pairing_locked"

    async with state.db.read() as session:
        after_devices = await session.scalar(select(func.count()).select_from(Device))
    # Zero Device rows were created by blocked `/v1/pairing/requests` or `/v1/pairing/complete`.
    assert after_devices == before_devices

    # Already-paired worker keeps operating normally on /v1/*.
    hb = await vahan.heartbeat(sandbox="ok")
    assert hb.status_code == 200
    nxt = await vahan.next()
    assert nxt.status_code == 204


async def test_demo_login_opt_in_cli_and_docs_url(app, state, monkeypatch, tmp_path):
    await setup.add_user(state.config, "demo@example.test", PASSWORD, read_only=True)

    async with client_for(app) as client:
        # Refused when demo_mode=False even if demo_login_email points to a read_only user.
        state.config = replace(state.config, demo_mode=False, demo_login_email="demo@example.test")
        assert (await client.get("/api/auth/mode")).json() == {"demo_enabled": False}
        denied = await client.post("/api/auth/demo-login", headers={"Origin": ORIGIN})
        assert denied.status_code == 403

        # Refuses non-read_only admin user even when demo_mode=True.
        state.config = replace(state.config, demo_mode=True, demo_login_email=ADMIN_EMAIL)
        assert (await client.get("/api/auth/mode")).json() == {"demo_enabled": False}
        refused_admin = await client.post("/api/auth/demo-login", headers={"Origin": ORIGIN})
        assert refused_admin.status_code == 403

        # Auto-selects the read_only=True user when demo_mode=True and demo_login_email is omitted.
        state.config = replace(state.config, demo_mode=True, demo_login_email=None)
        assert (await client.get("/api/auth/mode")).json() == {"demo_enabled": True}
        auto_ok = await client.post("/api/auth/demo-login", headers={"Origin": ORIGIN})
        assert auto_ok.status_code == 200, auto_ok.text
        assert auto_ok.json()["user"]["email"] == "demo@example.test"
        assert auto_ok.json()["user"]["read_only"] is True

        # Succeeds with explicit email + custom docs_url.
        state.config = replace(
            state.config,
            demo_mode=True,
            demo_login_email="demo@example.test",
            docs_url="https://docs.example.test/vahak",
        )
        assert (await client.get("/api/auth/mode")).json() == {"demo_enabled": True}
        ok = await client.post("/api/auth/demo-login", headers={"Origin": ORIGIN})
        assert ok.status_code == 200, ok.text
        body = ok.json()
        assert body["user"]["email"] == "demo@example.test"
        assert body["user"]["read_only"] is True
        assert body["docs_url"] == "https://docs.example.test/vahak"

    # Config.from_env reads VAHAK_DEMO, VAHAK_LOCK_PAIRING, VAHAK_DEMO_LOGIN_EMAIL, VAHAK_DOCS_URL.
    monkeypatch.setenv("VAHAK_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("VAHAK_DEMO", "1")
    monkeypatch.setenv("VAHAK_LOCK_PAIRING", "true")
    monkeypatch.setenv("VAHAK_DEMO_LOGIN_EMAIL", "Demo@Example.Test ")
    monkeypatch.setenv("VAHAK_DOCS_URL", "https://vahak.tech/custom-docs")
    cfg = Config.from_env()
    assert cfg.demo_mode is True
    assert cfg.lock_pairing is True
    assert cfg.demo_login_email == "demo@example.test"
    assert cfg.docs_url == "https://vahak.tech/custom-docs"

    # CLI flags on `vahak serve` override Config values.
    captured: dict[str, Config] = {}
    import uvicorn

    import vahak.app as vahak_app

    monkeypatch.setattr(
        vahak_app, "create_app", lambda c: captured.setdefault("config", c) or object()
    )
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: None)
    cli_res = CliRunner().invoke(
        cli_app,
        [
            "serve",
            "--no-demo",
            "--no-lock-pairing",
            "--demo-email",
            "viewer@example.test",
            "--docs-url",
            "https://vahak.tech/cli-docs",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert captured["config"].demo_mode is False
    assert captured["config"].lock_pairing is False
    assert captured["config"].demo_login_email == "viewer@example.test"
    assert captured["config"].docs_url == "https://vahak.tech/cli-docs"
