from uuid import UUID

from sqlalchemy import select

from vahak.models import Device
from vahak.services.hub import Message


async def job_available(state, org_id: UUID) -> None:
    """Only a hint to ask for an attempt now. The Vahan still has to ask."""
    async with state.db.read() as session:
        ids = await session.scalars(
            select(Device.id).where(Device.org_id == org_id, Device.status == "paired")
        )
        for device_id in ids:
            state.hub.send_device(device_id, Message("job_available", "{}"))
