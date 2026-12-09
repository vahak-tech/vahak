"""Pydantic models and pricing constraints for offline signed commercial licenses."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vahak_protocol.common import UtcDatetime

Edition = Literal["community", "pro", "team", "enterprise"]
PaidEdition = Literal["pro", "team", "enterprise"]
LicenseState = Literal["unlicensed", "active", "grace", "expired"]


class LicenseClaims(BaseModel):
    """Canonical claims embedded inside a signed `vhk_lic_...` license token."""

    model_config = ConfigDict(extra="forbid")

    v: Literal[1] = 1
    license_id: UUID
    edition: PaidEdition
    holder: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=3, max_length=320)
    seats: int | None = None
    lifetime: bool = False
    issued_at: UtcDatetime
    expires_at: UtcDatetime | None = None
    grace_days: int = Field(default=14, ge=0, le=90)

    @model_validator(mode="after")
    def _enforce_pricing_rules(self) -> LicenseClaims:
        if self.edition == "pro":
            if self.seats != 1:
                raise ValueError("Pro licenses must have seats == 1.")
            if self.lifetime:
                if self.expires_at is not None:
                    raise ValueError("Pro lifetime licenses must not have expires_at.")
            elif self.expires_at is None or self.expires_at <= self.issued_at:
                raise ValueError("Annual Pro licenses require expires_at > issued_at.")
        elif self.edition == "team":
            if self.seats is None or self.seats < 2:
                raise ValueError("Team licenses require seats >= 2.")
            if self.lifetime:
                raise ValueError("Team licenses are annual-only (lifetime must be false).")
            if self.expires_at is None or self.expires_at <= self.issued_at:
                raise ValueError("Team licenses require expires_at > issued_at.")
        elif self.edition == "enterprise":
            if self.seats is not None and self.seats < 1:
                raise ValueError("Enterprise licenses require seats >= 1 or null for unlimited.")
            if self.lifetime:
                raise ValueError("Enterprise licenses must have lifetime == false.")
            if self.expires_at is None or self.expires_at <= self.issued_at:
                raise ValueError("Enterprise licenses require expires_at > issued_at.")
        return self


class FeatureFlags(BaseModel):
    """Capability switches derived from the active license edition."""

    scheduled_jobs: bool = False
    alerts_webhooks: bool = False
    mcp_server: bool = False
    pro_recipes: bool = False
    rbac_roles: bool = False
    bundle_approvals: bool = False
    audit_exports: bool = False
    org_api_keys: bool = False
    multi_workspace: bool = False
    sso_oidc: bool = False


class Entitlements(BaseModel):
    """Effective runtime entitlements exposed to API guards, CLI, and dashboard."""

    edition: Edition = "community"
    status: LicenseState = "unlicensed"
    license_id: UUID | None = None
    holder: str | None = None
    email: str | None = None
    seats: int | None = 1
    max_users: int | None = 1
    lifetime: bool = False
    issued_at: datetime | None = None
    expires_at: datetime | None = None
    grace_until: datetime | None = None
    days_remaining: int | None = None
    features: FeatureFlags = Field(default_factory=FeatureFlags)
