"""FastAPI capability dependencies and user seat-limit enforcement."""

from __future__ import annotations

from uuid import UUID

from fastapi import Depends, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vahak.api import deps
from vahak.api.deps import Admin, app_state
from vahak.api.errors import ApiError
from vahak.commercial.models import Entitlements
from vahak.commercial.store import current_entitlements
from vahak.config import Config
from vahak.models import User


class SeatLimitError(RuntimeError):
    """Raised when adding a non-read-only user would exceed licensed seats."""


def require_feature(feature: str):
    """Dependency enforcing a paid capability flag derived from the active license."""

    async def _guard(request: Request, _who: Admin = Depends(deps.admin)) -> Entitlements:
        state = app_state(request)
        async with state.db.read() as session:
            ent = await current_entitlements(session, state.config)
        if not getattr(ent.features, feature, False):
            raise ApiError(
                "license_required",
                f"Feature '{feature}' requires an active Vahak Pro, Team, or Enterprise license.",
                status=403,
                details={
                    "feature": feature,
                    "edition": ent.edition,
                    "status": ent.status,
                },
            )
        return ent

    return _guard


async def ensure_seat_available(
    session: AsyncSession, config: Config, org_id: UUID, *, read_only: bool
) -> None:
    """Enforce licensed user seat cap; read-only demo accounts do not consume a seat."""
    if read_only:
        return
    ent = await current_entitlements(session, config)
    if ent.max_users is None:
        return
    active_users = (
        await session.scalar(
            select(func.count())
            .select_from(User)
            .where(User.org_id == org_id, User.read_only.is_(False), User.disabled_at.is_(None))
        )
        or 0
    )
    if active_users >= ent.max_users:
        raise SeatLimitError(
            f"Seat limit reached ({active_users}/{ent.max_users} user(s) on {ent.edition}). "
            "Install a Team license with more seats to add another operator."
        )
