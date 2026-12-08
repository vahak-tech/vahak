"""Tests for offline signed commercial licenses, entitlements, grace period, API, and CLI."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import APIRouter, Depends
from pydantic import ValidationError
from server_helpers import ADMIN_EMAIL, PASSWORD, client_for, sign_in
from sqlalchemy import select
from typer.testing import CliRunner

from vahak import commercial, setup
from vahak.app import create_app
from vahak.cli import app as cli_app
from vahak.commercial.entitlements import resolve_entitlements
from vahak.commercial.keys import LicenseError, sign_license, verify_license
from vahak.commercial.models import LicenseClaims
from vahak.config import Config
from vahak.models import Event, Org, User


def _vendor_keypair() -> tuple[Ed25519PrivateKey, str]:
    priv = Ed25519PrivateKey.generate()
    pub_raw = priv.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return priv, base64.b64encode(pub_raw).decode("ascii")


def _claims(
    edition: str = "pro",
    *,
    seats: int | None = 1,
    lifetime: bool = False,
    issued_at: datetime | None = None,
    expires_at: datetime | None = None,
    grace_days: int = 14,
) -> LicenseClaims:
    now = issued_at or datetime.now(timezone.utc)
    if not lifetime and expires_at is None:
        expires_at = now + timedelta(days=365)
    return LicenseClaims(
        license_id=uuid4(),
        edition=edition,  # type: ignore[arg-type]
        holder="Acme AI Labs",
        email="ops@acme.test",
        seats=seats,
        lifetime=lifetime,
        issued_at=now,
        expires_at=expires_at,
        grace_days=grace_days,
    )


def test_crypto_and_strict_pricing_validation():
    priv, pub = _vendor_keypair()
    other_priv, _ = _vendor_keypair()

    # Valid pro annual, pro lifetime, team (2 and 25 seats), enterprise.
    pro_annual = sign_license(priv, _claims("pro", seats=1, lifetime=False))
    assert verify_license(pro_annual, pub).edition == "pro"

    pro_life = sign_license(priv, _claims("pro", seats=1, lifetime=True, expires_at=None))
    assert verify_license(pro_life, pub).lifetime is True

    team_2 = sign_license(priv, _claims("team", seats=2, lifetime=False))
    assert verify_license(team_2, pub).seats == 2

    team_25 = sign_license(priv, _claims("team", seats=25, lifetime=False))
    assert verify_license(team_25, pub).seats == 25

    ent_unlim = sign_license(priv, _claims("enterprise", seats=None, lifetime=False))
    assert verify_license(ent_unlim, pub).seats is None

    # Wrong key, tampered payload, tampered sig, malformed token.
    with pytest.raises(LicenseError):
        verify_license(sign_license(other_priv, _claims("pro")), pub)
    payload_part, sig_part = pro_annual.split(".", 1)
    tampered_payload = payload_part[:-2] + ("AA" if not payload_part.endswith("AA") else "BB")
    with pytest.raises(LicenseError):
        verify_license(f"{tampered_payload}.{sig_part}", pub)
    tampered_sig = sig_part[:-2] + ("AA" if not sig_part.endswith("AA") else "BB")
    with pytest.raises(LicenseError):
        verify_license(f"{payload_part}.{tampered_sig}", pub)
    with pytest.raises(LicenseError):
        verify_license("not_a_vahak_token", pub)
    with pytest.raises(LicenseError):
        verify_license("vhk_lic_onlyonepart", pub)

    # Strict tier constraints.
    with pytest.raises(ValidationError):
        _claims("team", seats=1)
    with pytest.raises(ValidationError):
        _claims("team", seats=3, lifetime=True, expires_at=None)
    with pytest.raises(ValidationError):
        _claims("pro", seats=2)
    with pytest.raises(ValidationError):
        _claims(
            "pro",
            seats=1,
            lifetime=True,
            expires_at=datetime.now(timezone.utc) + timedelta(days=30),
        )
    with pytest.raises(ValidationError):
        _claims("community")  # type: ignore[arg-type]


def test_config_never_reads_vendor_key_from_env(monkeypatch, tmp_path):
    _, pub = _vendor_keypair()
    monkeypatch.setenv("VAHAK_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("VAHAK_LICENSE_PUBLIC_KEY", pub)
    cfg = Config.from_env()
    assert cfg.license_public_key is None


def test_lifecycle_grace_period_and_expired_fallback():
    priv, pub = _vendor_keypair()
    base = datetime(2026, 12, 1, 0, 0, 0, tzinfo=timezone.utc)
    exp = base + timedelta(days=30)
    token = sign_license(
        priv, _claims("team", seats=4, issued_at=base, expires_at=exp, grace_days=14)
    )

    unlicensed = resolve_entitlements(None, public_key_b64=pub, now=base)
    assert unlicensed.edition == "community"
    assert unlicensed.status == "unlicensed"
    assert unlicensed.max_users == 1
    assert unlicensed.features.alerts_webhooks is False
    assert unlicensed.features.rbac_roles is False

    active = resolve_entitlements(token, public_key_b64=pub, now=base + timedelta(days=10))
    assert active.status == "active"
    assert active.edition == "team"
    assert active.max_users == 4
    assert active.features.alerts_webhooks is True
    assert active.features.rbac_roles is True
    assert active.features.sso_oidc is False

    grace = resolve_entitlements(token, public_key_b64=pub, now=exp + timedelta(days=5))
    assert grace.status == "grace"
    assert grace.days_remaining == 9
    assert grace.max_users == 4
    assert grace.features.rbac_roles is True

    expired = resolve_entitlements(token, public_key_b64=pub, now=exp + timedelta(days=15))
    assert expired.status == "expired"
    assert expired.edition == "team"
    assert expired.max_users == 1
    assert expired.features.alerts_webhooks is False
    assert expired.features.rbac_roles is False


async def test_license_api_me_feature_guard_seat_caps_and_community_core(tmp_path, make_vahan):
    priv, pub = _vendor_keypair()
    cfg = Config(
        data_dir=tmp_path / "licdata",
        public_url="https://vahak.test",
        license_public_key=pub,
    )
    setup.migrate(cfg)
    await setup.create_instance(cfg, ADMIN_EMAIL, PASSWORD)
    app = create_app(cfg)

    # Mount small test routes before the catch-all static SPA mount to verify require_feature.
    guard_router = APIRouter()

    @guard_router.get("/api/_test_pro_feature")
    async def _pro_route(ent=Depends(commercial.require_feature("alerts_webhooks"))):
        return {"edition": ent.edition}

    @guard_router.get("/api/_test_team_feature")
    async def _team_route(ent=Depends(commercial.require_feature("rbac_roles"))):
        return {"edition": ent.edition}

    app.router.routes[0:0] = guard_router.routes

    state = app.state.vahak
    try:
        # Demo read-only account ALWAYS succeeds even in Community (0 seats consumed).
        await setup.add_user(cfg, "demo@example.test", PASSWORD, read_only=True)
        # Adding a 2nd full operator fails in Community (max_users == 1).
        with pytest.raises(setup.SetupError, match="Seat limit reached"):
            await setup.add_user(cfg, "second@example.test", PASSWORD, read_only=False)

        async with client_for(app, "198.51.100.1") as admin_client:
            assert (await sign_in(admin_client)).status_code == 200

            me = (await admin_client.get("/api/me")).json()
            assert me["entitlements"]["edition"] == "community"
            assert me["entitlements"]["status"] == "unlicensed"

            # Unlicensed blocks paid feature guards with 403 license_required.
            denied = await admin_client.get("/api/_test_pro_feature")
            assert denied.status_code == 403
            assert denied.json()["error"]["code"] == "license_required"

            # Core Community features stay 100% open without a license.
            src = await admin_client.post(
                "/api/sources", json={"name": "FreeSrc", "base_url": "https://free.example.com"}
            )
            assert src.status_code == 201

            # Bad license rejected 400.
            bad = await admin_client.put("/api/license", json={"license_key": "vhk_lic_bad.bad"})
            assert bad.status_code == 400

            # Install Pro lifetime license.
            pro_key = sign_license(priv, _claims("pro", seats=1, lifetime=True, expires_at=None))
            put_res = await admin_client.put("/api/license", json={"license_key": pro_key})
            assert put_res.status_code == 200
            assert put_res.json()["license"]["edition"] == "pro"
            assert put_res.json()["license"]["lifetime"] is True

            assert (await admin_client.get("/api/_test_pro_feature")).status_code == 200
            assert (await admin_client.get("/api/_test_team_feature")).status_code == 403

            # Upgrade to Team (2 seats) unlocks Team features and a 2nd non-read-only user.
            team_key = sign_license(priv, _claims("team", seats=2, lifetime=False))
            assert (
                await admin_client.put("/api/license", json={"license_key": team_key})
            ).status_code == 200
            assert (await admin_client.get("/api/_test_team_feature")).status_code == 200
            await setup.add_user(cfg, "second@example.test", PASSWORD, read_only=False)
            # 3rd full operator exceeds 2 seats.
            with pytest.raises(setup.SetupError, match="Seat limit reached"):
                await setup.add_user(cfg, "third@example.test", PASSWORD, read_only=False)

            # Demo read-only user cannot mutate /api/license.
            async with client_for(app, "198.51.100.2") as demo_client:
                assert (await sign_in(demo_client, email="demo@example.test")).status_code == 200
                assert (await demo_client.get("/api/license")).status_code == 200
                ro_put = await demo_client.put("/api/license", json={"license_key": pro_key})
                assert ro_put.status_code == 403
                assert ro_put.json()["error"]["code"] == "read_only"
                ro_del = await demo_client.delete("/api/license")
                assert ro_del.status_code == 403

            # Delete reverts to Community.
            deleted = await admin_client.delete("/api/license")
            assert deleted.status_code == 200
            assert deleted.json()["installed"] is False
            assert deleted.json()["license"]["edition"] == "community"
            assert (await admin_client.get("/api/_test_pro_feature")).status_code == 403

            async with state.db.read() as session:
                actions = list(await session.scalars(select(Event.action)))
                assert "license_installed" in actions
                assert "license_removed" in actions
    finally:
        state.hub.close_all()
        await state.db.dispose()
    _ = make_vahan, Org, User


def test_cli_license_install_status_and_remove(monkeypatch, tmp_path):
    priv, pub = _vendor_keypair()
    cfg = Config(data_dir=tmp_path / "clidata", license_public_key=pub)
    setup.migrate(cfg)
    setup.run(setup.create_instance(cfg, ADMIN_EMAIL, PASSWORD))
    monkeypatch.setattr(Config, "from_env", classmethod(lambda cls: cfg))

    runner = CliRunner()
    st0 = runner.invoke(cli_app, ["license", "status"])
    assert st0.exit_code == 0, st0.output
    assert "community (unlicensed)" in st0.output

    token = sign_license(priv, _claims("pro", seats=1, lifetime=True, expires_at=None))
    key_file = tmp_path / "vahak.lic"
    key_file.write_text(token, encoding="utf-8")

    inst = runner.invoke(cli_app, ["license", "install", str(key_file)])
    assert inst.exit_code == 0, inst.output
    assert "Installed pro license" in inst.output

    st1 = runner.invoke(cli_app, ["license", "status"])
    assert st1.exit_code == 0, st1.output
    assert "pro (active)" in st1.output
    assert "alerts_webhooks" in st1.output

    rem = runner.invoke(cli_app, ["license", "remove"])
    assert rem.exit_code == 0, rem.output
    assert "community (unlicensed)" in rem.output
