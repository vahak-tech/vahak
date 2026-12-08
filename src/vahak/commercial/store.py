"""Persistence helpers storing the active signed license token in instance_settings."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from vahak.commercial.entitlements import community_entitlements, resolve_entitlements
from vahak.commercial.keys import verify_license
from vahak.commercial.models import Entitlements
from vahak.config import Config
from vahak.services import settings, trail


async def _default_org_id(session: AsyncSession) -> UUID | None:
    raw = await settings.get(session, settings.DEFAULT_ORG_ID)
    return UUID(raw) if raw else None


async def current_token(session: AsyncSession) -> str | None:
    raw = await settings.get(session, settings.COMMERCIAL_LICENSE)
    return raw if isinstance(raw, str) and raw.strip() else None


async def current_entitlements(
    session: AsyncSession, config: Config, *, now: datetime | None = None
) -> Entitlements:
    token = await current_token(session)
    return resolve_entitlements(token, public_key_b64=config.license_public_key, now=now)


async def install_license(
    session: AsyncSession,
    config: Config,
    token: str,
    *,
    org_id: UUID | None = None,
    user_id: UUID | None = None,
    now: datetime | None = None,
) -> Entitlements:
    clean = token.strip()
    claims = verify_license(clean, config.license_public_key)
    await settings.put(session, settings.COMMERCIAL_LICENSE, clean)
    target_org = org_id or await _default_org_id(session)
    if target_org is not None:
        trail.record(
            session,
            target_org,
            "license_installed",
            actor_type="user" if user_id else "cli",
            actor_id=user_id,
            edition=claims.edition,
            license_id=str(claims.license_id),
            seats=claims.seats,
            lifetime=claims.lifetime,
        )
    return resolve_entitlements(clean, public_key_b64=config.license_public_key, now=now)


async def remove_license(
    session: AsyncSession,
    *,
    org_id: UUID | None = None,
    user_id: UUID | None = None,
) -> Entitlements:
    await settings.put(session, settings.COMMERCIAL_LICENSE, None)
    target_org = org_id or await _default_org_id(session)
    if target_org is not None:
        trail.record(
            session,
            target_org,
            "license_removed",
            actor_type="user" if user_id else "cli",
            actor_id=user_id,
        )
    return community_entitlements()
