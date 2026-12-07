import logging
from datetime import timedelta

import pytest
from server_helpers import ADMIN_EMAIL, ORIGIN, PASSWORD, V1, client_for, sign_in
from sqlalchemy import select

from vahak import setup
from vahak.auth import sessions
from vahak.auth.passwords import meets_rule
from vahak.ids import utcnow
from vahak.models import AdminSession, Event, User


async def test_login_works_and_sets_a_hardened_cookie(app, state):
    async with client_for(app) as client:
        response = await sign_in(client)
        assert response.status_code == 200, response.text
        cookie = response.headers["set-cookie"]
        assert cookie.startswith("__Host-vahak_session=")
        for part in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"):
            assert part.lower() in cookie.lower()
        assert "domain=" not in cookie.lower()
        me = await client.get("/api/me")
        assert me.json()["user"] == {"email": ADMIN_EMAIL, "name": None, "read_only": False}
        # Neither the password nor the session id is stored.
        async with state.db.read() as session:
            user = await session.scalar(select(User))
            stored = await session.scalar(select(AdminSession))
        assert user.password_hash.startswith("$argon2id$")
        assert client.cookies[sessions.COOKIE] != stored.token_hash


async def test_wrong_password_and_unknown_account_look_the_same(app):
    async with client_for(app) as client:
        wrong = await sign_in(client, password="Wrong-Password-1")
        unknown = await sign_in(client, email="nobody@example.test")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


async def test_login_is_throttled(app):
    async with client_for(app) as client:
        codes = [
            (await sign_in(client, password="Wrong-Password-1")).status_code for _ in range(11)
        ]
        assert codes == [401] * 10 + [429]
        blocked = await sign_in(client)
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0


async def test_state_changes_need_the_origin_and_the_csrf_token(app):
    async with client_for(app) as client:
        for headers in ({}, {"Origin": "https://evil.test"}, {"Origin": "null"}):
            refused = await client.post(
                "/api/auth/login",
                headers=headers,
                json={"email": ADMIN_EMAIL, "password": PASSWORD},
            )
            assert refused.status_code == 403, headers
        await sign_in(client)
        token = client.headers.pop("X-CSRF-Token")
        body = {"device_name": "x"}
        assert (await client.post("/api/pairing-codes", json=body)).status_code == 403
        bad = await client.post("/api/pairing-codes", json=body, headers={"X-CSRF-Token": "0" * 64})
        assert bad.json()["error"]["code"] == "csrf_failed"
        client.headers["X-CSRF-Token"] = token
        client.headers["Origin"] = "https://evil.test"
        assert (await client.post("/api/pairing-codes", json=body)).status_code == 403
        client.headers["Origin"] = ORIGIN
        assert (await client.post("/api/pairing-codes", json=body)).status_code == 201


async def test_a_csrf_token_from_another_session_is_refused(app):
    async with client_for(app) as first, client_for(app) as second:
        await sign_in(first)
        await sign_in(second)
        second.headers["X-CSRF-Token"] = first.headers["X-CSRF-Token"]
        refused = await second.post("/api/pairing-codes", json={"device_name": "x"})
    assert refused.status_code == 403


async def test_logout_ends_the_session(app):
    async with client_for(app) as client:
        await sign_in(client)
        cookie = client.cookies[sessions.COOKIE]
        assert (await client.post("/api/auth/logout")).status_code == 204
        client.cookies.set(sessions.COOKIE, cookie)
        assert (await client.get("/api/me")).status_code == 401


@pytest.mark.parametrize(
    "change",
    [
        {"last_seen_at": timedelta(hours=-9)},
        {"expires_at": timedelta(seconds=-1)},
        {"revoked_at": timedelta(0)},
    ],
)
async def test_idle_expired_and_revoked_sessions_are_refused(app, state, change):
    async with client_for(app) as client:
        await sign_in(client)
        async with state.db.write() as session:
            row = await session.scalar(select(AdminSession))
            for name, delta in change.items():
                setattr(row, name, utcnow() + delta)
        assert (await client.get("/api/me")).status_code == 401


async def test_resetting_the_password_ends_every_session(app, config):
    async with client_for(app) as client:
        await sign_in(client)
        await setup.reset_password(config, ADMIN_EMAIL, "Another-Horse-10")
        assert (await client.get("/api/me")).status_code == 401
        assert (await sign_in(client, password=PASSWORD)).status_code == 401
        assert (await sign_in(client, password="Another-Horse-10")).status_code == 200


async def test_the_read_only_login_gets_403_on_every_write_route(app, config):
    from vahak.api import admin as admin_api

    await setup.add_user(config, "demo@example.test", PASSWORD, read_only=True)
    writes = [
        (method, route.path)
        for route in admin_api.router.routes
        for method in route.methods - {"GET", "HEAD", "OPTIONS"}
    ]
    assert len(writes) > 15  # the list comes from the router, so new routes are covered
    zero = "00000000-0000-0000-0000-000000000000"
    async with client_for(app) as client:
        assert (await sign_in(client, email="demo@example.test")).status_code == 200
        for method, path in writes:
            for name in (
                "code_id",
                "request_id",
                "device_id",
                "source_id",
                "rule_id",
                "job_id",
                "target_id",
            ):
                path = path.replace("{" + name + "}", zero)
            response = await client.request(method, path, json={})
            assert response.status_code == 403, (method, path, response.text)
            assert response.json()["error"]["code"] == "read_only", (method, path)
        for path in (
            "/api/devices",
            "/api/jobs",
            "/api/sources",
            "/api/pairing-codes",
            "/api/pairing-requests",
            "/api/trail",
            "/api/rate-state",
            "/api/me",
        ):
            assert (await client.get(path)).status_code == 200, path
        assert (await client.post("/api/auth/logout")).status_code == 204


async def test_every_admin_route_needs_a_session(app):
    from vahak.api import admin as admin_api

    zero = "00000000-0000-0000-0000-000000000000"
    async with client_for(app) as client:
        for route in admin_api.router.routes:
            path = route.path
            while "{" in path:
                path = path[: path.index("{")] + zero + path[path.index("}") + 1 :]
            for method in route.methods:
                response = await client.request(method, path)
                assert response.status_code == 401, (method, path, response.text)


async def test_sessions_do_not_work_on_v1_and_tokens_do_not_work_on_api(app, make_vahan):
    vahan = await make_vahan()
    async with client_for(app, headers=V1) as client:
        await sign_in(client)
        assert (await client.post("/v1/attempts/next", json={})).status_code == 401
    token_only = await vahan.client.get("/api/devices")
    assert token_only.status_code == 401


async def test_password_rule():
    assert meets_rule(PASSWORD)
    for weak in (
        "Short-1a",
        "alllowercase-123",
        "ALLUPPERCASE-123",
        "NoSymbolsHere123",
        "No Symbol Only Spaces 12",
    ):
        assert not meets_rule(weak), weak


async def test_validation_errors_never_echo_the_input(app):
    async with client_for(app) as client:
        response = await client.post(
            "/api/auth/login",
            headers={"Origin": ORIGIN},
            json={"email": 7, "password": {"secret": "hunter2-Hunter2"}},
        )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"
    assert "hunter2" not in response.text


async def test_security_headers_and_body_cap(app):
    async with client_for(app) as client:
        response = await client.get("/healthz")
        assert "script-src 'self'" in response.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        assert response.headers["x-content-type-options"] == "nosniff"
        assert "access-control-allow-origin" not in response.headers
        big = await client.post(
            "/api/auth/login", content=b"x" * 1_000_001, headers={"Origin": ORIGIN}
        )
    assert big.status_code == 413

    async def chunks():
        for _ in range(12):
            yield b"x" * 100_000

    async with client_for(app) as client:
        streamed_big = await client.post(
            "/api/auth/login", content=chunks(), headers={"Origin": ORIGIN}
        )
    assert streamed_big.status_code == 413


async def test_sign_ins_are_in_the_trail_and_nothing_secret_is_logged(app, state, caplog):
    caplog.set_level(logging.DEBUG)
    async with client_for(app) as client:
        await sign_in(client, password="Wrong-Password-1")
        await sign_in(client)
        cookie = client.cookies[sessions.COOKIE]
        csrf = client.headers["X-CSRF-Token"]
    async with state.db.read() as session:
        events = list(await session.scalars(select(Event)))
    assert {"login", "login_failed"} <= {e.action for e in events}
    everything = caplog.text + str([e.detail for e in events])
    for secret in (PASSWORD, "Wrong-Password-1", cookie, csrf):
        assert secret not in everything


async def test_plain_http_lan_public_url_enables_non_secure_session_cookie(config, monkeypatch):
    from vahak.app import create_app
    from vahak.config import Config

    monkeypatch.setenv("VAHAK_DATA_DIR", str(config.data_dir))
    monkeypatch.setenv("VAHAK_PUBLIC_URL", "http://192.168.1.50:8000")
    lan_cfg = Config.from_env()
    assert lan_cfg.allow_insecure_cookies is True

    monkeypatch.setenv("VAHAK_PUBLIC_URL", "http://localhost:8000")
    assert Config.from_env().allow_insecure_cookies is False

    app = create_app(lan_cfg)
    try:
        async with client_for(app) as client:
            res = await client.post(
                "/api/auth/login",
                headers={"Origin": "http://192.168.1.50:8000"},
                json={"email": ADMIN_EMAIL, "password": PASSWORD},
            )
            assert res.status_code == 200, res.text
            cookie = res.headers["set-cookie"]
            assert cookie.startswith("vahak_session=")
            assert "secure" not in cookie.lower()
            assert sessions.PLAIN_COOKIE in client.cookies
            client.headers.update(
                {"Origin": "http://192.168.1.50:8000", "X-CSRF-Token": res.json()["csrf_token"]}
            )
            assert (await client.get("/api/me")).status_code == 200
            assert (await client.post("/api/auth/logout")).status_code == 204
    finally:
        await app.state.vahak.db.dispose()
