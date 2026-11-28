"""The one way to query a tenant table: org_id is a required argument."""

from typing import TypeVar
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from vahak.api.errors import not_found

M = TypeVar("M")


def owned(model: type[M], org_id: UUID) -> Select[tuple[M]]:
    return select(model).where(model.org_id == org_id)


async def get_owned(session: AsyncSession, model: type[M], org_id: UUID, object_id: UUID) -> M:
    row = await session.scalar(owned(model, org_id).where(model.id == object_id))
    if row is None:
        raise not_found()
    return row
