"""Persisted commands with an ack lifecycle and a 10-minute life."""

from datetime import timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from vahak.ids import utcnow
from vahak.models import DeviceCommand
from vahak.services.access import owned
from vahak.services.hub import Hub, Message
from vahak_protocol.events import Command

TTL = timedelta(minutes=10)


def create(
    session: AsyncSession,
    org_id: UUID,
    device_id: UUID,
    command_type: str,
    payload: dict,
    user_id: UUID | None = None,
) -> DeviceCommand:
    now = utcnow()
    row = DeviceCommand(
        org_id=org_id,
        device_id=device_id,
        type=command_type,
        payload=payload,
        created_by_user_id=user_id,
        created_at=now,
        expires_at=now + TTL,
    )
    session.add(row)
    return row


def message(row: DeviceCommand) -> Message:
    envelope = Command(
        id=row.id,
        type=row.type,
        issued_at=row.created_at,
        expires_at=row.expires_at,
        payload=row.payload,
    )
    return Message("command", envelope.model_dump_json(), command_id=row.id)


def push(hub: Hub, rows: list[DeviceCommand]) -> None:
    """Call after the commit. An offline device gets them when it reconnects."""
    for row in rows:
        hub.send_device(row.device_id, message(row))


async def outstanding(session: AsyncSession, org_id: UUID, device_id: UUID) -> list[DeviceCommand]:
    query = (
        owned(DeviceCommand, org_id)
        .where(
            DeviceCommand.device_id == device_id,
            DeviceCommand.status.in_(("pending", "delivered")),
            DeviceCommand.expires_at > utcnow(),
        )
        .order_by(DeviceCommand.created_at, DeviceCommand.id)
    )
    return list(await session.scalars(query))
