"""Entitlement matrix and 14-day soft grace period resolution."""

from __future__ import annotations

from datetime import datetime, timedelta

from vahak.commercial.keys import LicenseError, verify_license
from vahak.commercial.models import Entitlements, FeatureFlags, LicenseClaims
from vahak.ids import utcnow

_PRO_FEATURES = FeatureFlags(
    scheduled_jobs=True, alerts_webhooks=True, mcp_server=True, pro_recipes=True
)
_TEAM_FEATURES = FeatureFlags(
    scheduled_jobs=True,
    alerts_webhooks=True,
    mcp_server=True,
    pro_recipes=True,
    rbac_roles=True,
    bundle_approvals=True,
    audit_exports=True,
    org_api_keys=True,
    multi_workspace=True,
)
_ENTERPRISE_FEATURES = FeatureFlags(
    scheduled_jobs=True,
    alerts_webhooks=True,
    mcp_server=True,
    pro_recipes=True,
    rbac_roles=True,
    bundle_approvals=True,
    audit_exports=True,
    org_api_keys=True,
    multi_workspace=True,
    sso_oidc=True,
)

FEATURES_BY_EDITION: dict[str, FeatureFlags] = {
    "community": FeatureFlags(),
    "pro": _PRO_FEATURES,
    "team": _TEAM_FEATURES,
    "enterprise": _ENTERPRISE_FEATURES,
}


def community_entitlements() -> Entitlements:
    return Entitlements(
        edition="community",
        status="unlicensed",
        seats=1,
        max_users=1,
        lifetime=False,
        features=FEATURES_BY_EDITION["community"],
    )


def _entitlements_for_claims(claims: LicenseClaims, now: datetime) -> Entitlements:
    if claims.lifetime or (claims.expires_at is not None and now <= claims.expires_at):
        days_left = (
            max(0, (claims.expires_at - now).days) if claims.expires_at is not None else None
        )
        return Entitlements(
            edition=claims.edition,
            status="active",
            license_id=claims.license_id,
            holder=claims.holder,
            email=claims.email,
            seats=claims.seats,
            max_users=claims.seats,
            lifetime=claims.lifetime,
            issued_at=claims.issued_at,
            expires_at=claims.expires_at,
            grace_until=(
                claims.expires_at + timedelta(days=claims.grace_days)
                if claims.expires_at is not None
                else None
            ),
            days_remaining=days_left,
            features=FEATURES_BY_EDITION[claims.edition],
        )

    assert claims.expires_at is not None
    grace_until = claims.expires_at + timedelta(days=claims.grace_days)
    if now <= grace_until:
        return Entitlements(
            edition=claims.edition,
            status="grace",
            license_id=claims.license_id,
            holder=claims.holder,
            email=claims.email,
            seats=claims.seats,
            max_users=claims.seats,
            lifetime=False,
            issued_at=claims.issued_at,
            expires_at=claims.expires_at,
            grace_until=grace_until,
            days_remaining=max(0, (grace_until - now).days),
            features=FEATURES_BY_EDITION[claims.edition],
        )

    # Expired past grace: soft fallback to Community capabilities without breaking core jobs.
    return Entitlements(
        edition=claims.edition,
        status="expired",
        license_id=claims.license_id,
        holder=claims.holder,
        email=claims.email,
        seats=claims.seats,
        max_users=1,
        lifetime=False,
        issued_at=claims.issued_at,
        expires_at=claims.expires_at,
        grace_until=grace_until,
        days_remaining=0,
        features=FEATURES_BY_EDITION["community"],
    )


def resolve_entitlements(
    token: str | None,
    *,
    public_key_b64: str | None = None,
    now: datetime | None = None,
) -> Entitlements:
    if not token or not token.strip():
        return community_entitlements()
    try:
        claims = verify_license(token, public_key_b64)
    except LicenseError:
        return community_entitlements()
    return _entitlements_for_claims(claims, now or utcnow())
