import base64
import json
import socket
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from server_helpers import ADMIN_EMAIL, ORIGIN, PASSWORD, client_for, sign_in
from sqlalchemy import select

from vahak import setup
from vahak.api import views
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

    # Admin sees all real values.
    admin_devs = (await admin.get("/api/devices")).json()["devices"]
    assert admin_devs[0]["egress_ip"] == real_ip
    assert admin_devs[0]["owner"]["contact"] == "alice-ops@secret-corp.example"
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
        assert me_data["docs_url"] == "https://vahak.tech/docs"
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

        codes = (await demo.get("/api/pairing-codes")).json()["codes"]
        assert codes == []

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


async def test_demo_login_opt_in_and_docs_url(app, state, monkeypatch, tmp_path):
    async with client_for(app) as client:
        # Disabled by default.
        assert (await client.get("/api/auth/mode")).json() == {"demo_enabled": False}
        denied = await client.post("/api/auth/demo-login", headers={"Origin": ORIGIN})
        assert denied.status_code == 403

        # Refuses non-read_only admin user even if configured.
        state.config = replace(state.config, demo_login_email=ADMIN_EMAIL)
        assert (await client.get("/api/auth/mode")).json() == {"demo_enabled": False}
        refused_admin = await client.post("/api/auth/demo-login", headers={"Origin": ORIGIN})
        assert refused_admin.status_code == 403

        # Succeeds when pointing to a read_only=True user.
        await setup.add_user(state.config, "demo@example.test", PASSWORD, read_only=True)
        state.config = replace(
            state.config,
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

    # Config.from_env reads VAHAK_DEMO_LOGIN_EMAIL and VAHAK_DOCS_URL.
    monkeypatch.setenv("VAHAK_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("VAHAK_DEMO_LOGIN_EMAIL", "Demo@Example.Test ")
    monkeypatch.setenv("VAHAK_DOCS_URL", "https://vahak.tech/custom-docs")
    cfg = Config.from_env()
    assert cfg.demo_login_email == "demo@example.test"
    assert cfg.docs_url == "https://vahak.tech/custom-docs"
