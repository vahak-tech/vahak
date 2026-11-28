"""The events table: the activity and security trail. Never holds a secret."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from vahak.models import Event


def record(
    session: AsyncSession,
    org_id: UUID,
    action: str,
    *,
    actor_type: str = "system",
    actor_id: UUID | None = None,
    object_type: str | None = None,
    object_id: UUID | None = None,
    **detail,
) -> None:
    session.add(
        Event(
            org_id=org_id,
            action=action,
            actor_type=actor_type,
            actor_id=actor_id,
            object_type=object_type,
            object_id=object_id,
            detail=detail,
        )
    )
